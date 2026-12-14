"""Service actions of the Octopus Energy Italy integration."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
import logging
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .bills import find_bill
from .const import DOMAIN
from .entity import device_time_window, find_device
from .octopus_energy_it import (
    OctopusEnergyITConnectionError,
    OctopusEnergyITError,
    OctopusEnergyITRequestError,
)

if TYPE_CHECKING:
    from .coordinator import OctopusEnergyITRuntimeData

_LOGGER = logging.getLogger(__name__)

SERVICE_SET_DEVICE_PREFERENCES = "set_device_preferences"
ATTR_DEVICE_ID = "device_id"
ATTR_TARGET_PERCENTAGE = "target_percentage"
ATTR_TARGET_TIME = "target_time"

SERVICE_BOOST_CHARGE = "boost_charge"
ATTR_END_TIME = "end_time"

BOOST_CHARGE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Optional(ATTR_TARGET_PERCENTAGE): vol.All(
            vol.Coerce(int), vol.Range(min=10, max=100)
        ),
        vol.Optional(ATTR_END_TIME): cv.datetime,
    }
)

SERVICE_SUBMIT_GAS_READING = "submit_gas_reading"
ATTR_ACCOUNT_NUMBER = "account_number"
ATTR_READING = "reading"
ATTR_READING_DATE = "reading_date"

# A gas meter shows at most 8 digits of cubic metres (as the action's form).
MAX_GAS_READING = 99_999_999

SUBMIT_GAS_READING_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_READING): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=MAX_GAS_READING)
        ),
        vol.Optional(ATTR_READING_DATE): cv.date,
        vol.Optional(ATTR_ACCOUNT_NUMBER): cv.string,
    }
)

# Kraken error codes of submitGasSelfReading mapped to translation keys.
_GAS_READING_ERRORS = {
    "KT-IT-6410": "gas_reading_invalid",
    "KT-IT-6411": "gas_reading_not_needed",
}

SERVICE_GET_BILL_PDF = "get_bill_pdf"
ATTR_COMMODITY = "commodity"
ATTR_BILL_NUMBER = "bill_number"

GET_BILL_PDF_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ACCOUNT_NUMBER): cv.string,
        vol.Optional(ATTR_COMMODITY): vol.In(["electricity", "gas"]),
        vol.Optional(ATTR_BILL_NUMBER): cv.string,
    }
)

SERVICE_GET_DISPATCH_HISTORY = "get_dispatch_history"
ATTR_START = "start"
ATTR_END = "end"
DISPATCH_HISTORY_DEFAULT_WINDOW = timedelta(hours=24)

GET_DISPATCH_HISTORY_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Optional(ATTR_START): cv.datetime,
        vol.Optional(ATTR_END): cv.datetime,
    }
)

SET_DEVICE_PREFERENCES_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_TARGET_PERCENTAGE): vol.Coerce(float),
        vol.Required(ATTR_TARGET_TIME): cv.string,
    }
)


def _loaded_runtimes(hass: HomeAssistant) -> Iterator[OctopusEnergyITRuntimeData]:
    """Yield the runtime data of every loaded entry of the integration."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            yield entry.runtime_data


def _find_device_owner(
    hass: HomeAssistant, device_id: str
) -> tuple[OctopusEnergyITRuntimeData, dict] | tuple[None, None]:
    """Return the runtime data and device dict of the entry owning *device_id*."""
    for runtime in _loaded_runtimes(hass):
        for account_number in runtime.coordinator.data or {}:
            device = find_device(runtime.coordinator, account_number, device_id)
            if device is not None:
                return runtime, device
    return None, None


async def _async_set_device_preferences(call: ServiceCall) -> None:
    """Set the SmartFlex charge target and ready-by time of a device."""
    hass = call.hass
    device_id: str = call.data[ATTR_DEVICE_ID]
    target_percentage: float = call.data[ATTR_TARGET_PERCENTAGE]
    target_time: str = call.data[ATTR_TARGET_TIME]

    runtime, device = _find_device_owner(hass, device_id)
    if runtime is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device_id": device_id},
        )

    window = device_time_window(device)
    try:
        formatted_time = runtime.api.format_time_to_hh_mm(target_time)
    except ValueError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_target_time",
            translation_placeholders={
                "time": str(target_time),
                "start": window[0],
                "end": window[1],
            },
        ) from err
    if not window[0] <= formatted_time <= window[1]:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_target_time",
            translation_placeholders={
                "time": formatted_time,
                "start": window[0],
                "end": window[1],
            },
        )

    if not await runtime.api.set_device_preferences(
        device_id, target_percentage, formatted_time, time_window=window
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="set_preferences_failed"
        )

    _LOGGER.debug("Set preferences of %s, ready by %s", device_id, formatted_time)
    await runtime.coordinator.async_request_refresh()


async def _async_boost_charge(call: ServiceCall) -> None:
    """Start a boost charge, optionally up to a target or until a time."""
    device_id: str = call.data[ATTR_DEVICE_ID]
    runtime, _device = _find_device_owner(call.hass, device_id)
    if runtime is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device_id": device_id},
        )
    end_time = call.data.get(ATTR_END_TIME)
    if end_time is not None:
        end_time = dt_util.as_utc(end_time)
        if end_time <= dt_util.utcnow():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="boost_end_in_past"
            )
    if not await runtime.api.update_boost_charge(
        device_id,
        "BOOST",
        target_percentage=call.data.get(ATTR_TARGET_PERCENTAGE),
        end_time=end_time,
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="boost_charge_failed"
        )
    await runtime.coordinator.async_request_refresh()


def _find_gas_account(
    hass: HomeAssistant, account_number: str | None
) -> tuple[OctopusEnergyITRuntimeData, dict] | tuple[None, None]:
    """Return the runtime data and account data of the gas supply to use."""
    matches = []
    for runtime in _loaded_runtimes(hass):
        for number, account in (runtime.coordinator.data or {}).items():
            if account.get("gas_pdr") and account_number in (None, number):
                matches.append((runtime, account))
    if len(matches) == 1:
        return matches[0]
    return None, None


async def _async_submit_gas_reading(call: ServiceCall) -> None:
    """Send a gas meter self-reading to Octopus."""
    reading: int = call.data[ATTR_READING]
    account_number = call.data.get(ATTR_ACCOUNT_NUMBER)
    runtime, account = _find_gas_account(call.hass, account_number)
    if runtime is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="gas_account_not_found"
            if account_number
            else "gas_account_ambiguous",
        )

    last = (account.get("gas_last_reading") or {}).get("value")
    if last is not None and reading < last:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="gas_reading_below_last",
            translation_placeholders={"reading": str(reading), "last": f"{last:g}"},
        )

    try:
        await runtime.api.submit_gas_self_reading(
            account["gas_pdr"], reading, call.data.get(ATTR_READING_DATE)
        )
    except OctopusEnergyITRequestError as err:
        key = _GAS_READING_ERRORS.get(err.code or "")
        if key:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=key
            ) from err
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="gas_reading_failed"
        ) from err
    except OctopusEnergyITConnectionError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="gas_reading_failed"
        ) from err

    await runtime.coordinator.async_request_refresh()


def _find_bill_owner(
    hass: HomeAssistant,
    account_number: str | None,
    commodity: str | None,
    bill_number: str | None,
) -> tuple[OctopusEnergyITRuntimeData, str, dict] | None:
    """Return the runtime data, account number and bill the call refers to.

    Without a bill number the latest bill is used, which needs a single
    account (or *account_number*).
    """
    matches = []
    for runtime in _loaded_runtimes(hass):
        for number, account in (runtime.coordinator.data or {}).items():
            if account_number not in (None, number):
                continue
            bill = find_bill(account.get("bills") or {}, bill_number, commodity)
            if bill is not None:
                matches.append((runtime, number, bill))
    return matches[0] if len(matches) == 1 else None


async def _async_get_bill_pdf(call: ServiceCall) -> ServiceResponse:
    """Return a temporary link to the PDF of a bill."""
    found = _find_bill_owner(
        call.hass,
        call.data.get(ATTR_ACCOUNT_NUMBER),
        call.data.get(ATTR_COMMODITY),
        call.data.get(ATTR_BILL_NUMBER),
    )
    if found is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="bill_not_found"
        )
    runtime, account_number, bill = found
    try:
        attachment = await runtime.api.fetch_bill_attachment(
            account_number, bill["id"], bill.get("bill_type")
        )
    except OctopusEnergyITError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="bill_pdf_failed"
        ) from err
    if not attachment:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="bill_pdf_missing",
            translation_placeholders={"bill": bill["number"]},
        )
    return {
        "account_number": account_number,
        "bill_number": bill["number"],
        "commodity": bill["commodity"],
        "issued_date": bill["issued_date"],
        "filename": attachment["filename"],
        "url": attachment["url"],
        "expires_at": attachment["expires_at"],
    }


@callback
def _overlaps(item: dict, start, end) -> bool:
    item_start = dt_util.parse_datetime(item.get("start") or "")
    item_end = dt_util.parse_datetime(item.get("end") or "")
    if item_start is None or item_end is None:
        return False
    return dt_util.as_utc(item_start) <= end and dt_util.as_utc(item_end) >= start


async def _async_get_dispatch_history(call: ServiceCall) -> ServiceResponse:
    """Return the dispatches and charging sessions of a device in a time range.

    Without a range: the last 24 hours. With only ``start``: what was going
    on at that moment.
    """
    device_id: str = call.data[ATTR_DEVICE_ID]
    runtime, device = _find_device_owner(call.hass, device_id)
    if runtime is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="device_not_found",
            translation_placeholders={"device_id": device_id},
        )
    now = dt_util.utcnow()
    start = call.data.get(ATTR_START)
    end = call.data.get(ATTR_END)
    if start is None and end is None:
        end = now
        start = now - DISPATCH_HISTORY_DEFAULT_WINDOW
    elif end is None:
        end = start
    elif start is None:
        start = end - DISPATCH_HISTORY_DEFAULT_WINDOW
    start, end = dt_util.as_utc(start), dt_util.as_utc(end)
    if start > end:
        start, end = end, start
    sessions = [
        {
            key: session.get(key)
            for key in ("start", "end", "type", "energy_kwh", "soc_change", "soc_final")
        }
        for session in device.get("chargingSessions") or []
        if _overlaps(session, start, end)
    ]
    return {
        "device_id": device_id,
        "device_name": device.get("name"),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "dispatches": runtime.coordinator.dispatch_history.query(device_id, start, end),
        "charging_sessions": sessions,
    }


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's service actions."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_DEVICE_PREFERENCES,
        _async_set_device_preferences,
        schema=SET_DEVICE_PREFERENCES_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_BOOST_CHARGE,
        _async_boost_charge,
        schema=BOOST_CHARGE_SCHEMA,
    )
    # These two act on the contract, not on a device the house shares: an
    # automation can call them, a user only as an administrator.
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_SUBMIT_GAS_READING,
        _async_submit_gas_reading,
        schema=SUBMIT_GAS_READING_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_DISPATCH_HISTORY,
        _async_get_dispatch_history,
        schema=GET_DISPATCH_HISTORY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_GET_BILL_PDF,
        _async_get_bill_pdf,
        schema=GET_BILL_PDF_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
