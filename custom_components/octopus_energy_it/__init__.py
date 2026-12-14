"""Octopus Energy Italy integration for Home Assistant."""

from __future__ import annotations

import logging
import re

import aiohttp
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType

from .bill_pdf import OctopusBillPdfView
from .const import DOMAIN
from .coordinator import (
    PUBLIC_DEVICE_IDENTIFIER,
    OctopusEnergyITConfigEntry,
    OctopusEnergyITDataUpdateCoordinator,
    OctopusEnergyITRuntimeData,
    async_get_public_products_coordinator,
    async_release_public_products,
)
from .dashboard import async_register_dashboard
from .dispatch_history import DispatchHistory
from .memory import EntryMemory
from .octopus_energy_it import (
    OctopusEnergyIT,
    OctopusEnergyITAuthError,
    OctopusEnergyITConnectionError,
)
from .services import async_setup_services
from .util import mask_all

_LOGGER = logging.getLogger(__name__)

# Accounts of a login that are set up: each one is polled every 30 seconds,
# and the answer decides how many there are.
MAX_ACCOUNTS = 10
# What an account number looks like (A-1234ABCD): it becomes a device name,
# part of the unique IDs and of the stored entry.
_ACCOUNT_NUMBER = re.compile(r"[A-Za-z0-9-]{1,32}")

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.SELECT,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the service actions, the bill PDF view and the dashboard once."""
    async_setup_services(hass)
    hass.http.register_view(OctopusBillPdfView())
    await async_register_dashboard(hass)
    return True


async def _async_account_numbers(
    hass: HomeAssistant, entry: OctopusEnergyITConfigEntry, api: OctopusEnergyIT
) -> list[str]:
    """Return the account numbers of the login, asked at every setup.

    An account added to the login after the first setup (a second supply
    contract, a house move) is found at the next start or reload, and added
    to the numbers stored in the entry, which are never dropped. When the
    request fails those are used; without any, the setup is tried again
    later.
    """
    stored = list(entry.data.get("account_numbers") or [])
    if not stored and entry.data.get("account_number"):
        stored = [entry.data["account_number"]]

    try:
        accounts = await api.fetch_accounts_with_initial_data()
    except OctopusEnergyITConnectionError as err:
        if stored:
            _LOGGER.debug("Could not ask for the accounts, using the stored ones")
            return stored
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    found = [
        account["number"]
        for account in accounts or []
        if isinstance(account, dict)
        and isinstance(account.get("number"), str)
        and _ACCOUNT_NUMBER.fullmatch(account["number"])
    ]
    # The stored accounts stay, in their order (the first one names the
    # entry's devices): an answer that came in part, or in another order,
    # must not drop or move them. New ones are added after them.
    numbers = list(dict.fromkeys([*stored, *found]))
    if len(numbers) > MAX_ACCOUNTS:
        _LOGGER.warning(
            "The login has %d accounts: only the first %d are used",
            len(numbers),
            MAX_ACCOUNTS,
        )
        numbers = numbers[:MAX_ACCOUNTS]
    if not numbers:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="no_accounts"
        )
    if numbers != stored:
        _LOGGER.info("Found %d accounts: %s", len(numbers), mask_all(numbers))
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                "account_numbers": numbers,
                "account_number": numbers[0],
            },
        )
    return numbers


async def async_setup_entry(
    hass: HomeAssistant, entry: OctopusEnergyITConfigEntry
) -> bool:
    """Set up Octopus Energy Italy from a config entry."""
    # The API is token-based and needs no cookies. Home Assistant's shared
    # session keeps every cookie for the whole run, including the AWS load
    # balancer stickiness cookies Kraken sets (AWSALB, AWSALBTG) and renews on
    # each response, so the client stays pinned to one backend. In production
    # every request (login included) started failing with 403 and only a Home
    # Assistant restart, which empties the jar, brought it back. A dedicated
    # session without a cookie jar keeps connection reuse (issue #22) without
    # that state.
    api_session = async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())
    api = OctopusEnergyIT(entry.data["email"], entry.data["password"], api_session)

    # Log in once; the token (and refresh token) is reused afterwards.
    try:
        await api.authenticate()
    except OctopusEnergyITAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except OctopusEnergyITConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err

    account_numbers = await _async_account_numbers(hass, entry, api)
    # The public-tariffs coordinator outlives any single entry: it scrapes the
    # website with the shared session, which is never closed on unload.
    public_products_coordinator = await async_get_public_products_coordinator(
        hass, async_get_clientsession(hass)
    )

    coordinator = OctopusEnergyITDataUpdateCoordinator(
        hass, entry, api, account_numbers, public_products_coordinator
    )
    await coordinator.memory.async_load()
    await coordinator.dispatch_history.async_load()
    await coordinator.async_config_entry_first_refresh()

    # A single public-tariffs device exists per Home Assistant instance.
    public_owner = hass.data.setdefault(DOMAIN, {}).setdefault(
        "public_owner", entry.entry_id
    )
    entry.runtime_data = OctopusEnergyITRuntimeData(
        api=api,
        coordinator=coordinator,
        account_number=account_numbers[0],
        account_numbers=account_numbers,
        public_products_coordinator=public_products_coordinator,
        public_device_id=PUBLIC_DEVICE_IDENTIFIER,
        owns_public_products=public_owner == entry.entry_id,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: OctopusEnergyITConfigEntry
) -> bool:
    """Unload a config entry."""
    if not (
        unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    ):
        return False

    entry.runtime_data.coordinator.async_clear_repairs()
    # A save left waiting would write these files again after a removal,
    # and would be lost by a reload.
    await entry.runtime_data.coordinator.memory.async_save()
    await entry.runtime_data.coordinator.dispatch_history.async_save()

    remaining = [
        other.entry_id
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id and other.state is ConfigEntryState.LOADED
    ]
    domain_data = hass.data.get(DOMAIN, {})
    if not remaining:
        async_release_public_products(hass)
    elif domain_data.get("public_owner") == entry.entry_id:
        # The first entry set up from now on owns the public-tariffs device:
        # this entry if it is only reloading, else the one reloaded here.
        domain_data.pop("public_owner", None)
        hass.config_entries.async_schedule_reload(remaining[0])
    return unload_ok


async def async_remove_entry(
    hass: HomeAssistant, entry: OctopusEnergyITConfigEntry
) -> None:
    """Delete what was stored for a removed entry."""
    await DispatchHistory(hass, entry.entry_id).async_remove()
    await EntryMemory(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: OctopusEnergyITConfigEntry, device: DeviceEntry
) -> bool:
    """Allow deleting the device of an account that left the login.

    The stored accounts are never dropped at setup (an answer that came in
    part must not lose a real one), so a closed contract would stay for
    good. Its device can be deleted once the login no longer names it: the
    account leaves the entry, which is then reloaded. The login is asked
    now, and an answer without any account is not believed.
    """
    runtime = getattr(entry, "runtime_data", None)
    stored = list(entry.data.get("account_numbers") or [])
    accounts = {
        identifier[1]
        for identifier in device.identifiers
        if identifier[0] == DOMAIN and identifier[1] in stored
    }
    if runtime is None or not accounts:
        return False
    try:
        answer = await runtime.api.fetch_accounts_with_initial_data()
    except OctopusEnergyITConnectionError:
        return False
    named = {
        account.get("number") for account in answer or [] if isinstance(account, dict)
    }
    gone = accounts - named
    remaining = [number for number in stored if number not in gone]
    if not named or not gone or not remaining:
        # No answer to trust, an account the login still has, or the last
        # one (then the integration itself is what to remove).
        return False
    _LOGGER.info("Removing the accounts that left the login: %s", mask_all(gone))
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            "account_numbers": remaining,
            "account_number": remaining[0],
        },
    )
    hass.config_entries.async_schedule_reload(entry.entry_id)
    return True
