"""Octopus Energy Italy integration for Home Assistant."""

from __future__ import annotations

import logging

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
from .dispatch_history import DispatchHistory
from .octopus_energy_it import (
    OctopusEnergyIT,
    OctopusEnergyITAuthError,
    OctopusEnergyITConnectionError,
)
from .services import async_setup_services
from .util import mask_all

_LOGGER = logging.getLogger(__name__)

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
    """Register the service actions and the bill PDF view once."""
    async_setup_services(hass)
    hass.http.register_view(OctopusBillPdfView())
    return True


async def _async_account_numbers(
    hass: HomeAssistant, entry: OctopusEnergyITConfigEntry, api: OctopusEnergyIT
) -> list[str]:
    """Return the account numbers of the entry, discovering them if needed."""
    account_numbers = list(entry.data.get("account_numbers") or [])
    if not account_numbers and entry.data.get("account_number"):
        account_numbers = [entry.data["account_number"]]
    if account_numbers:
        return account_numbers

    try:
        accounts = await api.fetch_accounts_with_initial_data()
    except OctopusEnergyITConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    if not accounts:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="no_accounts"
        )
    account_numbers = [account["number"] for account in accounts]
    _LOGGER.info(
        "Found %d accounts: %s", len(account_numbers), mask_all(account_numbers)
    )
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            "account_numbers": account_numbers,
            "account_number": account_numbers[0],
        },
    )
    return account_numbers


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
    """Delete the stored dispatch history of a removed entry."""
    await DispatchHistory(hass, entry.entry_id).async_remove()
