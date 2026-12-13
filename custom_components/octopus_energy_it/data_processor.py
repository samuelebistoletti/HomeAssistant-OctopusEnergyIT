"""Process raw API responses into structured coordinator data."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
import logging
from typing import Any

from homeassistant.util.dt import utcnow

from .bills import process_bills
from .util import parse_utc

_LOGGER = logging.getLogger(__name__)


# How many recent POINT_IN_TIME readings to fetch: enough to find two readings
# of the same register when the API returns several registers per day.
ELECTRICITY_READINGS_WINDOW = 10
# Gas readings are sparse (often monthly); a few are enough to bridge gaps.
GAS_READINGS_WINDOW = 5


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
                account_number,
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


async def process_api_data(  # noqa: C901 - sequential extraction steps
    data: dict[str, Any],
    account_number: str,
    api: Any,
    available_products: dict[str, Any],
) -> dict[str, Any]:
    """Process raw API response into structured coordinator data."""
    if not data:
        return {}

    result_data: dict[str, Any] = {
        account_number: {
            "account_number": account_number,
            "account": {},
            "electricity_balance": 0,
            "planned_dispatches": [],
            "property_ids": [],
            "properties": [],
            "devices": [],
            "devices_raw": [],
            "products": [],
            "products_raw": [],
            "has_electricity_tariff": False,
            "gas_products": [],
            "vehicle_battery_size_in_kwh": None,
            "current_start": None,
            "current_end": None,
            "next_start": None,
            "next_end": None,
            "dispatch_window": None,
            "dispatch_slots": [],
            "ledgers": [],
            "electricity_pod": None,
            "electricity_supply_point_id": None,
            "electricity_property_id": None,
            "gas_pdr": None,
            "gas_property_id": None,
            "electricity_supply_status": None,
            "electricity_enrolment_status": None,
            "electricity_enrolment_start": None,
            "electricity_supply_start": None,
            "electricity_is_smart_meter": None,
            "electricity_cancellation_reason": None,
            "electricity_supply_point": None,
            "electricity_contract_start": None,
            "electricity_contract_end": None,
            "electricity_contract_days_until_expiry": None,
            "electricity_terms_url": None,
            "electricity_annual_standing_charge": None,
            "electricity_consumption_charge": None,
            "electricity_consumption_charge_f2": None,
            "electricity_consumption_charge_f3": None,
            "electricity_consumption_units": None,
            "electricity_annual_standing_charge_units": None,
            "gas_supply_status": None,
            "gas_enrolment_status": None,
            "gas_enrolment_start": None,
            "gas_supply_start": None,
            "gas_is_smart_meter": None,
            "gas_cancellation_reason": None,
            "gas_supply_point": None,
            "gas_terms_url": None,
            "gas_annual_standing_charge": None,
            "gas_annual_standing_charge_units": None,
            "gas_consumption_units": None,
            "current_electricity_product": None,
            "electricity_agreements": [],
            "current_gas_product": None,
            "gas_agreements": [],
            "electricity_last_reading": None,
            "electricity_readings": [],
            "gas_readings": [],
            "gas_last_reading": None,
            "available_products": available_products or {},
        }
    }

    account_data = data.get("account", {})

    _LOGGER.debug(
        "Processing API data - fields available: %s",
        list(data.keys()) if data else [],
    )

    if account_data and isinstance(account_data, dict):
        result_data[account_number]["account"] = account_data
        result_data[account_number]["properties"] = account_data.get("properties", [])
        _LOGGER.debug("Account data fields: %s", list(account_data.keys()))
    else:
        _LOGGER.warning("Account data is missing or invalid: %s", account_data)
        return result_data

    # Extract ALL ledger data
    ledgers = account_data.get("ledgers", [])
    result_data[account_number]["ledgers"] = ledgers

    electricity_balance_eur = 0
    gas_balance_eur = 0
    heat_balance_eur = 0
    other_ledgers: dict[str, float] = {}

    for ledger in ledgers:
        ledger_type = ledger.get("ledgerType")
        minor_units = (ledger.get("balanceDetails") or {}).get("amountAsMinorUnits")
        balance_eur = int(minor_units or 0) / 100
        normalized_type = (ledger_type or "").upper()

        if normalized_type.endswith("ELECTRICITY_LEDGER"):
            electricity_balance_eur = balance_eur
        elif normalized_type.endswith("GAS_LEDGER"):
            gas_balance_eur = balance_eur
        elif normalized_type.endswith("HEAT_LEDGER"):
            heat_balance_eur = balance_eur
        else:
            other_ledgers[ledger_type] = balance_eur
            _LOGGER.debug(
                "Found additional ledger type: %s with balance: %.2f EUR",
                ledger_type,
                balance_eur,
            )

    result_data[account_number]["electricity_balance"] = electricity_balance_eur
    result_data[account_number]["gas_balance"] = gas_balance_eur
    result_data[account_number]["heat_balance"] = heat_balance_eur
    result_data[account_number]["other_ledgers"] = other_ledgers

    # Bills, per supply (cached for hours by the API client).
    result_data[account_number]["bills"] = process_bills(
        await api.fetch_bills(account_number)
    )

    _LOGGER.debug(
        "Processed %d ledgers for account %s: elec=%.2f, gas=%.2f, heat=%.2f, other=%d",
        len(ledgers),
        account_number,
        electricity_balance_eur,
        gas_balance_eur,
        heat_balance_eur,
        len(other_ledgers),
    )

    # Extract supply point identifiers for electricity
    electricity_property_id = None
    first_electricity_supply_point = None
    for property_data in account_data.get("properties", []) or []:
        supply_points = property_data.get("electricitySupplyPoints") or []
        if supply_points:
            first_electricity_supply_point = supply_points[0]
            electricity_property_id = property_data.get("id")
            break

    electricity_pod = None
    electricity_supply_id = None
    if first_electricity_supply_point:
        electricity_pod = first_electricity_supply_point.get("pod")
        electricity_supply_id = first_electricity_supply_point.get("id")
        result_data[account_number]["electricity_supply_point"] = (
            first_electricity_supply_point
        )
        result_data[account_number]["electricity_supply_status"] = (
            first_electricity_supply_point.get("status")
        )
        result_data[account_number]["electricity_enrolment_status"] = (
            first_electricity_supply_point.get("enrolmentStatus")
        )
        result_data[account_number]["electricity_enrolment_start"] = (
            first_electricity_supply_point.get("enrolmentStartDate")
        )
        result_data[account_number]["electricity_supply_start"] = (
            first_electricity_supply_point.get("supplyStartDate")
        )
        result_data[account_number]["electricity_is_smart_meter"] = (
            first_electricity_supply_point.get("isSmartMeter")
        )
        result_data[account_number]["electricity_cancellation_reason"] = (
            first_electricity_supply_point.get("cancellationReason")
        )
        agreements = api.flatten_connection(
            first_electricity_supply_point.get("agreements")
        )
        simplified_agreements = []
        for agreement in agreements or []:
            if not isinstance(agreement, dict):
                continue
            product = agreement.get("product") or {}
            simplified_agreements.append(
                {
                    "id": agreement.get("id"),
                    "valid_from": agreement.get("validFrom"),
                    "valid_to": agreement.get("validTo"),
                    "is_active": agreement.get("isActive"),
                    "product_code": product.get("code"),
                    "product_name": product.get("displayName")
                    or product.get("fullName"),
                }
            )
        result_data[account_number]["electricity_agreements"] = simplified_agreements

    result_data[account_number]["electricity_pod"] = electricity_pod
    result_data[account_number]["electricity_supply_point_id"] = electricity_supply_id
    result_data[account_number]["electricity_property_id"] = electricity_property_id

    if electricity_property_id and electricity_pod:
        latest_measurements = await api.fetch_electricity_measurements(
            electricity_property_id,
            electricity_pod,
            last=ELECTRICITY_READINGS_WINDOW,
        )
        latest_entry = build_electricity_reading(
            latest_measurements, electricity_pod, account_number
        )
        result_data[account_number]["electricity_readings"] = (
            electricity_register_series(latest_measurements, electricity_pod)
        )
        if latest_entry is not None:
            result_data[account_number]["electricity_last_reading"] = latest_entry
        result_data[account_number][
            "electricity_daily"
        ] = await api.fetch_electricity_daily(electricity_property_id, electricity_pod)

    # Extract gas supply point
    gas_property_id = None
    first_gas_supply_point = None
    for property_data in account_data.get("properties", []) or []:
        supply_points = property_data.get("gasSupplyPoints") or []
        if supply_points:
            first_gas_supply_point = supply_points[0]
            gas_property_id = property_data.get("id")
            break

    gas_pdr = None
    if first_gas_supply_point:
        gas_pdr = first_gas_supply_point.get("pdr")
        result_data[account_number]["gas_supply_point"] = first_gas_supply_point
        result_data[account_number]["gas_supply_status"] = first_gas_supply_point.get(
            "status"
        )
        result_data[account_number]["gas_enrolment_status"] = (
            first_gas_supply_point.get("enrolmentStatus")
        )
        result_data[account_number]["gas_enrolment_start"] = first_gas_supply_point.get(
            "enrolmentStartDate"
        )
        result_data[account_number]["gas_supply_start"] = first_gas_supply_point.get(
            "supplyStartDate"
        )
        result_data[account_number]["gas_is_smart_meter"] = first_gas_supply_point.get(
            "isSmartMeter"
        )
        result_data[account_number]["gas_cancellation_reason"] = (
            first_gas_supply_point.get("cancellationReason")
        )
        agreements = api.flatten_connection(first_gas_supply_point.get("agreements"))
        simplified_agreements = []
        for agreement in agreements or []:
            if not isinstance(agreement, dict):
                continue
            product = agreement.get("product") or {}
            simplified_agreements.append(
                {
                    "id": agreement.get("id"),
                    "valid_from": agreement.get("validFrom"),
                    "valid_to": agreement.get("validTo"),
                    "is_active": agreement.get("isActive"),
                    "product_code": product.get("code"),
                    "product_name": product.get("displayName")
                    or product.get("fullName"),
                }
            )
        result_data[account_number]["gas_agreements"] = simplified_agreements

    result_data[account_number]["gas_pdr"] = gas_pdr
    result_data[account_number]["gas_property_id"] = gas_property_id

    if gas_pdr:
        latest_gas_readings = await api.fetch_gas_meter_readings(
            account_number,
            gas_pdr,
            first=GAS_READINGS_WINDOW,
        )
        if latest_gas_readings:
            result_data[account_number]["gas_last_reading"] = latest_gas_readings[0]
            result_data[account_number]["gas_readings"] = list(
                reversed(latest_gas_readings)
            )

    # Extract property IDs
    property_ids = [prop.get("id") for prop in account_data.get("properties", [])]
    result_data[account_number]["property_ids"] = property_ids

    # Handle device-related data
    devices = data.get("devices", [])
    result_data[account_number]["devices"] = devices
    result_data[account_number]["devices_raw"] = list(devices)

    # Extract vehicle battery size if available
    vehicle_battery_size = None
    for device in devices:
        vehicle_battery_size = device_battery_size_kwh(device)
        if vehicle_battery_size is not None:
            break
    result_data[account_number]["vehicle_battery_size_in_kwh"] = vehicle_battery_size

    # Handle dispatch data
    planned_dispatches = data.get("plannedDispatches") or []
    result_data[account_number]["planned_dispatches"] = planned_dispatches

    now = utcnow()
    result_data[account_number].update(dispatch_plan(planned_dispatches, now))

    # When each kind of data was last read successfully, for diagnostics.
    result_data[account_number]["last_updated"] = {
        "account": api.last_fetched("account", account_number),
        "readings": api.last_fetched("readings", electricity_pod, gas_pdr),
        "bills": api.last_fetched("bills", account_number),
        "charging_sessions": api.last_fetched("charging_sessions", account_number),
    }

    # Electricity products
    products = data.get("products") or []
    if products:
        _LOGGER.debug(
            "Found %d electricity products for account %s",
            len(products),
            account_number,
        )
    else:
        _LOGGER.info(
            "No electricity products for account %s "
            "(expected during onboarding or supplier transition)",
            account_number,
        )

    result_data[account_number]["products"] = products
    result_data[account_number]["products_raw"] = products
    result_data[account_number]["has_electricity_tariff"] = bool(products)

    current_electricity_product = product_valid_at(products, now)
    result_data[account_number]["current_electricity_product"] = (
        current_electricity_product
    )
    if current_electricity_product:
        result_data[account_number]["electricity_contract_start"] = (
            current_electricity_product.get("validFrom")
        )
        result_data[account_number]["electricity_contract_end"] = (
            current_electricity_product.get("validTo")
        )
        pricing = current_electricity_product.get("pricing") or {}
        result_data[account_number]["electricity_annual_standing_charge"] = pricing.get(
            "annualStandingCharge"
        )
        result_data[account_number]["electricity_annual_standing_charge_units"] = (
            pricing.get("annualStandingChargeUnits")
        )
        result_data[account_number]["electricity_consumption_charge"] = pricing.get(
            "base"
        )
        result_data[account_number]["electricity_consumption_charge_f2"] = pricing.get(
            "f2"
        )
        result_data[account_number]["electricity_consumption_charge_f3"] = pricing.get(
            "f3"
        )
        result_data[account_number]["electricity_consumption_units"] = pricing.get(
            "units"
        )
        result_data[account_number]["electricity_terms_url"] = (
            current_electricity_product.get("termsAndConditionsUrl")
        )

        valid_to = current_electricity_product.get("validTo")
        if valid_to:
            end_date = parse_utc(valid_to)
            if end_date is not None:
                days_diff = (end_date - utcnow()).days
                result_data[account_number][
                    "electricity_contract_days_until_expiry"
                ] = max(0, days_diff)

    # Gas products
    gas_products = data.get("gas_products") or []
    if gas_products:
        _LOGGER.debug(
            "Found %d gas products for account %s", len(gas_products), account_number
        )
    else:
        _LOGGER.debug("No gas products found for account %s", account_number)

    result_data[account_number]["gas_products"] = gas_products

    gas_price = None
    gas_contract_start = None
    gas_contract_end = None
    gas_contract_days_until_expiry = None

    current_gas_product = product_valid_at(gas_products, now)
    result_data[account_number]["current_gas_product"] = current_gas_product
    if current_gas_product:
        pricing = current_gas_product.get("pricing") or {}
        base_rate = pricing.get("base") if isinstance(pricing, dict) else None
        if base_rate is not None:
            gas_price = base_rate
        else:
            gross_rate_str = current_gas_product.get("grossRate")
            if gross_rate_str is not None:
                try:
                    gas_price = float(gross_rate_str) / 100.0
                except (ValueError, TypeError):
                    gas_price = None

        result_data[account_number]["gas_terms_url"] = current_gas_product.get(
            "termsAndConditionsUrl"
        )
        if isinstance(pricing, dict):
            result_data[account_number]["gas_annual_standing_charge"] = pricing.get(
                "annualStandingCharge"
            )
            result_data[account_number]["gas_annual_standing_charge_units"] = (
                pricing.get("annualStandingChargeUnits")
            )
            result_data[account_number]["gas_consumption_units"] = pricing.get("units")

        gas_contract_start = current_gas_product.get("validFrom")
        gas_contract_end = current_gas_product.get("validTo")

        if gas_contract_end:
            end_date = parse_utc(gas_contract_end)
            if end_date is not None:
                gas_contract_days_until_expiry = max(0, (end_date - utcnow()).days)

    result_data[account_number]["gas_price"] = gas_price
    result_data[account_number]["gas_contract_start"] = gas_contract_start
    result_data[account_number]["gas_contract_end"] = gas_contract_end
    result_data[account_number]["gas_contract_days_until_expiry"] = (
        gas_contract_days_until_expiry
    )

    return result_data
