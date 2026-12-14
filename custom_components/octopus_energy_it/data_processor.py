"""Turn the raw data of one account into the account data the entities read.

Pure: no network, no clock. The API client gathers one raw bundle per account
(``OctopusEnergyIT.fetch_account_bundle``) and ``process_api_data`` shapes it,
with the current time passed in.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
import logging
from typing import Any

from .bills import process_bills
from .util import mask, parse_utc, to_float, web_url

_LOGGER = logging.getLogger(__name__)

ELECTRICITY = "electricity"
GAS = "gas"
# commodity -> (supply points of a property, identifier of a supply point)
_SUPPLY_FIELDS = {
    ELECTRICITY: ("electricitySupplyPoints", "pod"),
    GAS: ("gasSupplyPoints", "pdr"),
}


def _read_at(measurement: dict[str, Any]) -> datetime | None:
    return parse_utc(measurement.get("readAt"))


def electricity_register_series(
    measurements: list[dict[str, Any]] | None, pod: str
) -> list[dict[str, Any]]:
    """Return the readings of the most recent register on *pod*, oldest first."""
    usable = [
        m
        for m in measurements or []
        if m.get("value") is not None
        and _read_at(m) is not None
        and m.get("supplyPointId") in (None, pod)
    ]
    if not usable:
        return []
    usable.sort(key=lambda m: _read_at(m) or datetime.min.replace(tzinfo=UTC))
    register = usable[-1].get("registerId")
    return [m for m in usable if m.get("registerId") == register]


def build_electricity_reading(
    measurements: list[dict[str, Any]] | None, pod: str, account_number: str
) -> dict[str, Any] | None:
    """Return the latest cumulative reading and its delta from the previous one.

    The delta is only computed between two readings of the same register on
    the same supply point (POD). Subtracting readings of different registers
    (for example per time band) or of another supply point produced large
    negative "consumption" values (issue #26).
    """
    series = electricity_register_series(measurements, pod)
    if not series:
        return None
    latest = series[-1]
    older = [m for m in series[:-1] if _read_at(m) < _read_at(latest)]
    previous = older[-1] if older else None

    entry: dict[str, Any] = {
        "value": None,
        "start": previous.get("readAt") if previous else None,
        "end": latest.get("readAt"),
        "unit": latest.get("unit") or "kWh",
        "source": latest.get("source"),
        "register_id": latest.get("registerId"),
        "reading_quality": latest.get("readingQuality"),
        "start_register_value": previous.get("value") if previous else None,
        "end_register_value": latest.get("value"),
    }
    if previous is not None:
        delta = latest["value"] - previous["value"]
        if delta < 0:
            _LOGGER.warning(
                "Negative electricity delta (%.2f kWh) for account %s on register "
                "%s: start=%.2f end=%.2f; discarded",
                delta,
                mask(account_number),
                latest.get("registerId"),
                previous["value"],
                latest["value"],
            )
        else:
            entry["value"] = delta
    return entry


def device_battery_size_kwh(device: dict[str, Any]) -> float | None:
    """Return a SmartFlex vehicle's battery capacity in kWh, if known.

    Reads ``vehicleBatterySize`` (current API) and falls back to the
    deprecated ``vehicleVariant.batterySize`` shape.
    """
    raw = device.get("vehicleBatterySize")
    if raw is None:
        raw = (device.get("vehicleVariant") or {}).get("batterySize")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def device_model(device: dict[str, Any]) -> str | None:
    """Return a SmartFlex vehicle's "make model" description, if known."""
    variant = device.get("vehicleVariant") or {}
    make = device.get("make")
    model = device.get("model") or variant.get("model")
    label = " ".join(part for part in (make, model) if part)
    return label or None


def product_valid_at(
    products: Iterable[dict[str, Any]] | None, moment: datetime
) -> dict[str, Any] | None:
    """Return the product whose validity covers *moment*, the latest one first.

    ``validFrom`` is inclusive and ``validTo`` exclusive: at the instant a
    product ends, the one that starts there is valid. A product without a
    readable ``validFrom`` is never valid; without a readable ``validTo`` it
    has no end.
    """
    current = None
    current_from = None
    for product in products or []:
        valid_from = parse_utc(product.get("validFrom"))
        if valid_from is None or valid_from > moment:
            continue
        valid_to = parse_utc(product.get("validTo"))
        if valid_to is not None and valid_to <= moment:
            continue
        if current_from is None or valid_from > current_from:
            current, current_from = product, valid_from
    return current


def dispatch_plan(dispatches: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Return what the planned *dispatches* mean at *now*, as account data keys.

    - ``current_start``/``current_end``: the dispatch in progress, if any;
    - ``next_start``/``next_end``: the first dispatch still to start;
    - ``dispatch_window``: the dispatch in progress, else the next one, with
      its ``start``, ``end``, ``energy_kwh`` and ``type`` (None without any);
    - ``dispatch_slots``: every dispatch in time order with ``is_active``.

    Dispatches are ordered as instants: ISO strings with different UTC
    offsets do not sort. One whose times cannot be read is never active and
    comes last.
    """
    timed = []
    untimed = []
    for dispatch in dispatches:
        start = parse_utc(dispatch.get("start"))
        end = parse_utc(dispatch.get("end"))
        if start is None or end is None:
            if dispatch.get("start") and dispatch.get("end"):
                _LOGGER.warning(
                    "Cannot read the times of a planned dispatch: %s - %s",
                    dispatch.get("start"),
                    dispatch.get("end"),
                )
            untimed.append(dispatch)
        else:
            timed.append((start, end, dispatch))
    timed.sort(key=lambda item: item[:2])

    current = None
    upcoming = None
    slots = []
    for item in timed:
        start, end, dispatch = item
        active = start <= now <= end
        if active:
            current = item
        elif now < start and upcoming is None:
            upcoming = item
        slots.append(_dispatch_slot(dispatch, is_active=active))
    slots.extend(_dispatch_slot(dispatch, is_active=False) for dispatch in untimed)

    window = current or upcoming
    return {
        "current_start": current[0] if current else None,
        "current_end": current[1] if current else None,
        "next_start": upcoming[0] if upcoming else None,
        "next_end": upcoming[1] if upcoming else None,
        "dispatch_window": {
            "start": window[0],
            "end": window[1],
            "energy_kwh": window[2].get("deltaKwh"),
            "type": window[2].get("type"),
        }
        if window
        else None,
        "dispatch_slots": slots,
    }


def _dispatch_slot(dispatch: dict[str, Any], *, is_active: bool) -> dict[str, Any]:
    return {
        "start": dispatch.get("start"),
        "end": dispatch.get("end"),
        "energy_kwh": dispatch.get("deltaKwh"),
        "type": dispatch.get("type"),
        "is_active": is_active,
    }


def first_supply_point(
    account: dict[str, Any] | None, commodity: str
) -> tuple[str | None, dict[str, Any] | None]:
    """Return ``(property id, supply point)`` of the account's first *commodity* supply.

    ``(None, None)`` when the account has none. The integration handles one
    supply per commodity and account.
    """
    key, _ = _SUPPLY_FIELDS[commodity]
    for property_data in (account or {}).get("properties") or []:
        supply_points = property_data.get(key) or []
        if supply_points:
            return property_data.get("id"), supply_points[0]
    return None, None


def supply_point_id(supply_point: dict[str, Any] | None, commodity: str) -> str | None:
    """Return the POD (electricity) or PDR (gas) of a supply point."""
    return (supply_point or {}).get(_SUPPLY_FIELDS[commodity][1])


def product_entries(account: dict[str, Any], commodity: str) -> list[dict[str, Any]]:
    """Return one entry per agreement of every *commodity* supply point.

    A supply point without agreements gives the product it carries itself.
    """
    key, _ = _SUPPLY_FIELDS[commodity]
    entries = []
    seen = set()
    for property_data in account.get("properties") or []:
        for supply_point in property_data.get(key) or []:
            for agreement in supply_point.get("agreements") or [None]:
                entry = _product_entry(supply_point, agreement, commodity)
                if entry is None:
                    continue
                identity = (
                    entry["code"],
                    entry["validFrom"],
                    entry["validTo"],
                    entry["agreementId"],
                    supply_point.get("id"),
                )
                if identity not in seen:
                    seen.add(identity)
                    entries.append(entry)
    return entries


def _product_entry(
    supply_point: dict[str, Any], agreement: dict[str, Any] | None, commodity: str
) -> dict[str, Any] | None:
    """Describe the product of an agreement, or of the supply point without one."""
    source = agreement or supply_point
    product = source.get("product") or {}
    if not product:
        return None
    agreement = agreement or {}
    params = product.get("params") or {}
    prices = product.get("prices") or {}

    def pick(key: str) -> Any:
        return prices.get(key) if prices.get(key) is not None else params.get(key)

    entry = {
        "code": product.get("code"),
        "description": product.get("description"),
        "name": product.get("fullName") or product.get("displayName"),
        "displayName": product.get("displayName"),
        "validFrom": agreement.get("validFrom"),
        "validTo": agreement.get("validTo"),
        "agreementId": agreement.get("id"),
        "termsAndConditionsUrl": web_url(
            product.get("termsAndConditionsUrl"), schemes=("http", "https")
        ),
        "params": params,
    }
    base = to_float(pick("consumptionCharge"))
    standing = to_float(pick("annualStandingCharge"))
    if commodity == GAS:
        entry["pricing"] = {
            "base": base,
            "units": params.get("consumptionChargeUnits"),
            "annualStandingCharge": standing,
        }
        return entry

    f2 = to_float(pick("consumptionChargeF2"))
    f3 = to_float(pick("consumptionChargeF3"))
    product_type = params.get("productType") or prices.get("productType") or ""
    normalised_type = product_type.lower() if isinstance(product_type, str) else ""
    entry["productType"] = product_type
    entry["isTimeOfUse"] = (
        f2 is not None
        or f3 is not None
        or normalised_type in {"time_of_use", "timeofuse", "tou"}
    )
    entry["pricing"] = {
        "base": base,
        "f2": f2,
        "f3": f3,
        "units": pick("consumptionChargeUnits"),
        "annualStandingCharge": standing,
        "annualStandingChargeUnits": pick("annualStandingChargeUnits"),
    }
    return entry


def planned_dispatches(
    by_device: dict[str, list[dict[str, Any]]] | None,
) -> list[dict[str, Any]]:
    """Return the planned dispatches of every device as one list.

    *by_device* maps a device id to the ``flexPlannedDispatches`` Kraken
    returned for it.
    """
    return [
        {
            "start": dispatch.get("start"),
            "end": dispatch.get("end"),
            # Kraken sends a decimal as text, e.g. "-29.43".
            "deltaKwh": to_float(dispatch.get("energyAddedKwh")),
            "type": dispatch.get("type", "UNKNOWN"),
            "meta": {"deviceId": device_id},
        }
        for device_id, dispatches in (by_device or {}).items()
        for dispatch in dispatches or []
    ]


def dispatch_duration(dispatch: dict[str, Any]) -> timedelta | None:
    """Return how long a planned dispatch lasts, None if its times are invalid."""
    start, end = parse_utc(dispatch.get("start")), parse_utc(dispatch.get("end"))
    if start is None or end is None:
        return None
    return end - start


def filter_short_dispatches(
    dispatches: Iterable[dict[str, Any]], minimum: timedelta
) -> list[dict[str, Any]]:
    """Drop dispatches shorter than *minimum* (kept: invalid times, minimum 0)."""
    if minimum <= timedelta(0):
        return list(dispatches)
    kept = []
    for dispatch in dispatches:
        duration = dispatch_duration(dispatch)
        if duration is None or duration >= minimum:
            kept.append(dispatch)
    return kept


def _empty_account(account_number: str) -> dict[str, Any]:
    """Return the account data of an account nothing is known about."""
    data: dict[str, Any] = {
        "account_number": account_number,
        "account": {},
        "electricity_balance": 0,
        "planned_dispatches": [],
        "devices": [],
        "products": [],
        "has_electricity_tariff": False,
        "gas_products": [],
        "vehicle_battery_size_in_kwh": None,
        "current_start": None,
        "current_end": None,
        "next_start": None,
        "next_end": None,
        "dispatch_window": None,
        "dispatch_slots": [],
        "electricity_pod": None,
        "electricity_supply_point_id": None,
        "gas_pdr": None,
        "electricity_contract_start": None,
        "electricity_contract_end": None,
        "electricity_contract_days_until_expiry": None,
        "electricity_consumption_charge": None,
        "electricity_consumption_charge_f2": None,
        "electricity_consumption_charge_f3": None,
        "electricity_last_reading": None,
        "electricity_readings": [],
        "gas_readings": [],
        "gas_last_reading": None,
    }
    for commodity in (ELECTRICITY, GAS):
        data.update(_supply_data(None, None, commodity))
        data.update(
            {
                f"{commodity}_terms_url": None,
                f"{commodity}_annual_standing_charge": None,
                f"{commodity}_annual_standing_charge_units": None,
                f"{commodity}_consumption_units": None,
                f"current_{commodity}_product": None,
            }
        )
    return data


def _balances(ledgers: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Return the balance in EUR of each ledger, by supply."""
    balances: dict[str, Any] = {
        "electricity_balance": 0,
        "gas_balance": 0,
        "heat_balance": 0,
    }
    other_ledgers: dict[str, float] = {}
    for ledger in ledgers or []:
        if not isinstance(ledger, dict):
            continue
        ledger_type = ledger.get("ledgerType")
        if not isinstance(ledger_type, str) or not ledger_type:
            continue  # a ledger without a type cannot be named: no sensor
        minor_units = (ledger.get("balanceDetails") or {}).get("amountAsMinorUnits")
        balance = int(minor_units or 0) / 100
        normalised_type = ledger_type.upper()
        for supply in ("electricity", "gas", "heat"):
            if normalised_type.endswith(f"{supply.upper()}_LEDGER"):
                balances[f"{supply}_balance"] = balance
                break
        else:
            other_ledgers[ledger_type] = balance
    balances["other_ledgers"] = other_ledgers
    return balances


def _supply_data(
    property_id: str | None, supply_point: dict[str, Any] | None, commodity: str
) -> dict[str, Any]:
    """Return the account data keys that describe the *commodity* supply point."""
    point = supply_point or {}
    return {
        f"{commodity}_property_id": property_id,
        f"{commodity}_supply_point": supply_point,
        f"{commodity}_supply_status": point.get("status"),
        f"{commodity}_enrolment_status": point.get("enrolmentStatus"),
        f"{commodity}_enrolment_start": point.get("enrolmentStartDate"),
        f"{commodity}_supply_start": point.get("supplyStartDate"),
        f"{commodity}_is_smart_meter": point.get("isSmartMeter"),
        f"{commodity}_cancellation_reason": point.get("cancellationReason"),
        f"{commodity}_agreements": [
            {
                "id": agreement.get("id"),
                "valid_from": agreement.get("validFrom"),
                "valid_to": agreement.get("validTo"),
                "is_active": agreement.get("isActive"),
                "product_code": (agreement.get("product") or {}).get("code"),
                "product_name": (agreement.get("product") or {}).get("displayName")
                or (agreement.get("product") or {}).get("fullName"),
            }
            for agreement in point.get("agreements") or []
            if isinstance(agreement, dict)
        ],
    }


def _current_product_data(
    products: list[dict[str, Any]], commodity: str, now: datetime
) -> dict[str, Any]:
    """Return the account data keys taken from the *commodity* product valid at *now*."""
    current = product_valid_at(products, now)
    data: dict[str, Any] = {f"current_{commodity}_product": current}
    if current is None:
        return data
    pricing = current.get("pricing") or {}
    contract_end = current.get("validTo")
    end = parse_utc(contract_end)
    data.update(
        {
            f"{commodity}_contract_start": current.get("validFrom"),
            f"{commodity}_contract_end": contract_end,
            f"{commodity}_contract_days_until_expiry": max(0, (end - now).days)
            if end is not None
            else None,
            f"{commodity}_terms_url": current.get("termsAndConditionsUrl"),
            f"{commodity}_annual_standing_charge": pricing.get("annualStandingCharge"),
            f"{commodity}_annual_standing_charge_units": pricing.get(
                "annualStandingChargeUnits"
            ),
            f"{commodity}_consumption_units": pricing.get("units"),
        }
    )
    if commodity == GAS:
        # A gas product without a price has always given 0, not "unknown".
        base = pricing.get("base")
        data["gas_price"] = base if base is not None else 0.0
    else:
        data["electricity_consumption_charge"] = pricing.get("base")
        data["electricity_consumption_charge_f2"] = pricing.get("f2")
        data["electricity_consumption_charge_f3"] = pricing.get("f3")
    return data


def process_api_data(
    bundle: dict[str, Any],
    account_number: str,
    now: datetime,
    *,
    min_dispatch_duration: timedelta = timedelta(0),
) -> dict[str, Any]:
    """Return the account data built from the raw *bundle* of one account.

    *bundle* is what ``OctopusEnergyIT.fetch_account_bundle`` returns:

    - ``account``: the account payload, agreements as plain lists;
    - ``devices``: the smart devices, with their charging sessions;
    - ``dispatches``: device id -> planned dispatches as Kraken returns them;
    - ``bills``, ``electricity_measurements``, ``electricity_daily``,
      ``gas_readings``: as the client's fetch methods return them;
    - ``fetched_at``: when each kind of data was last read.

    Planned dispatches shorter than *min_dispatch_duration* are left out. An
    account without a readable ``account`` payload gives the empty account
    data.
    """
    result = _empty_account(account_number)
    account = bundle.get("account")
    if not account or not isinstance(account, dict):
        _LOGGER.warning(
            "Account data is missing or invalid: %s", type(account).__name__
        )
        return result

    result["account"] = account
    result.update(_balances(account.get("ledgers")))
    result["bills"] = process_bills(bundle.get("bills"))

    electricity_property_id, electricity = first_supply_point(account, ELECTRICITY)
    gas_property_id, gas = first_supply_point(account, GAS)
    pod = supply_point_id(electricity, ELECTRICITY)
    pdr = supply_point_id(gas, GAS)
    result.update(_supply_data(electricity_property_id, electricity, ELECTRICITY))
    result.update(_supply_data(gas_property_id, gas, GAS))
    result["electricity_pod"] = pod
    result["electricity_supply_point_id"] = (electricity or {}).get("id")
    result["gas_pdr"] = pdr

    if electricity_property_id and pod:
        measurements = bundle.get("electricity_measurements") or []
        result["electricity_readings"] = electricity_register_series(measurements, pod)
        latest = build_electricity_reading(measurements, pod, account_number)
        if latest is not None:
            result["electricity_last_reading"] = latest
        result["electricity_daily"] = bundle.get("electricity_daily") or []

    gas_readings = bundle.get("gas_readings") if pdr else None
    if gas_readings:
        # Kraken returns them newest first.
        result["gas_last_reading"] = gas_readings[0]
        result["gas_readings"] = list(reversed(gas_readings))

    devices = bundle.get("devices") or []
    result["devices"] = devices
    result["vehicle_battery_size_in_kwh"] = next(
        (
            size
            for size in (device_battery_size_kwh(device) for device in devices)
            if size is not None
        ),
        None,
    )

    planned = filter_short_dispatches(
        planned_dispatches(bundle.get("dispatches")), min_dispatch_duration
    )
    result["planned_dispatches"] = planned
    result.update(dispatch_plan(planned, now))

    result["last_updated"] = bundle.get("fetched_at") or {}

    products = product_entries(account, ELECTRICITY)
    if not products:
        _LOGGER.info(
            "No electricity products for account %s "
            "(expected during onboarding or supplier transition)",
            mask(account_number),
        )
    result["products"] = products
    result["has_electricity_tariff"] = bool(products)
    result.update(_current_product_data(products, ELECTRICITY, now))

    gas_products = product_entries(account, GAS)
    result["gas_products"] = gas_products
    # Set here, not in ``_empty_account``: an account without a readable
    # payload has never had these keys.
    result.update(
        {
            "gas_price": None,
            "gas_contract_start": None,
            "gas_contract_end": None,
            "gas_contract_days_until_expiry": None,
        }
    )
    result.update(_current_product_data(gas_products, GAS, now))

    return result
