"""Data update coordinators and runtime data for Octopus Energy Italy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.dt import utcnow

from .const import (
    CONF_MIN_DISPATCH_MINUTES,
    CONF_SMART_CHARGING_DISCOUNT,
    DEFAULT_MIN_DISPATCH_MINUTES,
    DEFAULT_SMART_CHARGING_DISCOUNT,
    DOMAIN,
    UPDATE_INTERVAL,
)
from .data_processor import planned_dispatches, process_api_data
from .dispatch_history import DispatchHistory
from .octopus_energy_it import OctopusEnergyIT
from .statistics import StatisticsImporter
from .tariff_scraper import fetch_public_tariffs
from .util import mask, plain_text

_LOGGER = logging.getLogger(__name__)

PUBLIC_PRODUCTS_UPDATE_INTERVAL = timedelta(hours=1)
PUBLIC_PRODUCTS_RETRY_DELAY = 5 * 60  # seconds — used with async_call_later
PUBLIC_DEVICE_IDENTIFIER = "octopus_public_tariffs"
# A smart device's lost connection must last this long before a repair is raised.
LOST_CONNECTION_GRACE = timedelta(hours=1)


@dataclass
class OctopusEnergyITRuntimeData:
    """Objects shared by all platforms of one config entry."""

    api: OctopusEnergyIT
    coordinator: OctopusEnergyITDataUpdateCoordinator
    account_number: str | None
    account_numbers: list[str]
    public_products_coordinator: DataUpdateCoordinator
    public_device_id: str = PUBLIC_DEVICE_IDENTIFIER
    owns_public_products: bool = False


type OctopusEnergyITConfigEntry = ConfigEntry[OctopusEnergyITRuntimeData]


# Devices remembered as having lost their connection.
MAX_LOST_DEVICES = 100


def update_electricity_tariff_issue(
    hass: HomeAssistant, account_number: str, has_tariff: bool
) -> None:
    """Create or clear the repair issue for an account with no active tariff."""
    issue_id = f"no_electricity_tariff_{account_number}"
    if has_tariff:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
    else:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="no_electricity_tariff",
            translation_placeholders={"account_number": plain_text(account_number)},
        )


def _device_link_issue_key(
    device: dict[str, Any],
    lost_since: dict[str, datetime],
    now: datetime,
) -> str | None:
    """Return the repair translation key for a device, or None if its link is fine.

    The link state is ``status.currentState``. ``reAuthenticationState.isEligible``
    only says whether the device *supports* re-authentication, so it picks the
    advice (re-link in the app, or remove and re-add) and never raises a repair
    by itself. A lost connection can be temporary and fix itself, so it raises
    a repair only once it has lasted ``LOST_CONNECTION_GRACE``.
    """
    device_id = device["id"]
    state = (device.get("status") or {}).get("currentState")
    if state != "LOST_CONNECTION":
        lost_since.pop(device_id, None)
    if state in ("PENDING_RETIREMENT", "RETIRED"):
        return "device_retired"
    if state == "LOST_CONNECTION":
        since = lost_since.setdefault(device_id, now)
        if now - since < LOST_CONNECTION_GRACE:
            return None
    elif state != "AUTHENTICATION_FAILED":
        return None
    if (device.get("reAuthenticationState") or {}).get("isEligible"):
        return "device_reauthentication_required"
    return "device_readd_required"


def update_device_reauth_issues(
    hass: HomeAssistant,
    devices: list[dict[str, Any]] | None,
    lost_since: dict[str, datetime],
    now: datetime,
) -> set[str]:
    """Raise or clear the repair for each smart device whose link is broken.

    *lost_since* maps a device ID to when its connection was first seen lost;
    the caller keeps it between updates. The repair is informational: a link
    can only be renewed in the Octopus app. Returns the IDs of the repairs
    that are raised now.
    """
    raised: set[str] = set()
    for device in devices or []:
        device_id = device.get("id")
        if not device_id:
            continue
        issue_id = f"device_reauthentication_{device_id}"
        if key := _device_link_issue_key(device, lost_since, now):
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders={
                    "device": plain_text(device.get("name")) or plain_text(device_id)
                },
            )
            raised.add(issue_id)
        else:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    # A device that leaves while its connection is lost stays in the map.
    while len(lost_since) > MAX_LOST_DEVICES:
        del lost_since[min(lost_since, key=lost_since.__getitem__)]
    return raised


class OctopusEnergyITDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetch and process the data of every account of one Octopus login."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: OctopusEnergyIT,
        account_numbers: list[str],
        public_products_coordinator: DataUpdateCoordinator,
    ) -> None:
        """Initialise the coordinator for *account_numbers*."""
        primary = account_numbers[0] if account_numbers else None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            # Home Assistant prints the name in its own log lines.
            name=f"{DOMAIN}_{mask(primary)}",
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )
        self.api = api
        self.account_numbers = account_numbers
        self.public_products_coordinator = public_products_coordinator
        self.statistics = StatisticsImporter(hass)
        self.dispatch_history = DispatchHistory(hass, entry.entry_id)
        # When each smart device was first seen with a lost connection.
        self._lost_connection_since: dict[str, datetime] = {}
        # account_number -> IDs of the device repairs raised for it.
        self._device_issues: dict[str, set[str]] = {}

    @property
    def smart_charging_discount(self) -> float:
        """Return the Intelligent Octopus discount in % from the entry options."""
        options = self.config_entry.options if self.config_entry else {}
        return float(
            options.get(CONF_SMART_CHARGING_DISCOUNT, DEFAULT_SMART_CHARGING_DISCOUNT)
        )

    @property
    def min_dispatch_duration(self) -> timedelta:
        """Return the shortest planned dispatch the sensors take into account."""
        options = self.config_entry.options if self.config_entry else {}
        return timedelta(
            minutes=float(
                options.get(CONF_MIN_DISPATCH_MINUTES, DEFAULT_MIN_DISPATCH_MINUTES)
            )
        )

    @callback
    def async_clear_repairs(self) -> None:
        """Delete every repair this coordinator raised (on unload)."""
        for account_number in self.account_numbers:
            ir.async_delete_issue(
                self.hass, DOMAIN, f"no_electricity_tariff_{account_number}"
            )
        for issue_ids in self._device_issues.values():
            for issue_id in issue_ids:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._device_issues.clear()

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data for all accounts; failing accounts are skipped."""
        if self.public_products_coordinator.data is None:
            await self.public_products_coordinator.async_request_refresh()

        all_accounts_data: dict[str, Any] = {}
        for account_number in self.account_numbers:
            try:
                bundle = await self.api.fetch_account_bundle(account_number)
                if not bundle:
                    _LOGGER.warning(
                        "Failed to fetch data for account %s", mask(account_number)
                    )
                    continue
                now = utcnow()
                # The history keeps every dispatch; the sensors only those
                # at least as long as the configured minimum.
                self.dispatch_history.record(
                    planned_dispatches(bundle.get("dispatches")), now
                )
                processed = process_api_data(
                    bundle,
                    account_number,
                    now,
                    min_dispatch_duration=self.min_dispatch_duration,
                )
            except Exception:
                _LOGGER.exception(
                    "Error fetching data for account %s", mask(account_number)
                )
                continue

            all_accounts_data[account_number] = processed
            update_electricity_tariff_issue(
                self.hass,
                account_number,
                processed.get("has_electricity_tariff", False),
            )
            raised = update_device_reauth_issues(
                self.hass,
                processed.get("devices"),
                self._lost_connection_since,
                now,
            )
            # A device that left the account takes its repair with it.
            for issue_id in self._device_issues.get(account_number, set()) - raised:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            self._device_issues[account_number] = raised
            try:
                await self.statistics.async_import_account(
                    account_number,
                    processed,
                    smart_charging_discount=self.smart_charging_discount / 100,
                )
            except Exception:
                # Statistics are a best-effort extra: never fail the update.
                _LOGGER.exception(
                    "Failed to import statistics for account %s", mask(account_number)
                )

        if self.api.auth_failed:
            # The stored password was rejected: start the reauth flow.
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            )
        if not all_accounts_data:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="update_failed"
            )
        return all_accounts_data


def build_public_products_updater(
    hass: HomeAssistant, session: aiohttp.ClientSession, domain_data: dict[str, Any]
):
    """Return the update method of the public-tariffs coordinator.

    On a scraping failure it serves the cached tariffs (if any) and schedules a
    one-shot retry with ``hass.async_call_later``; changing the coordinator's
    ``update_interval`` at runtime would have no effect on the next poll.
    """

    def _cancel_retry() -> None:
        unsub = domain_data.pop("public_products_retry_unsub", None)
        if unsub is not None:
            unsub()

    def _schedule_retry() -> None:
        _cancel_retry()

        @callback
        def _do_retry(_now) -> None:
            domain_data.pop("public_products_retry_unsub", None)
            shared = domain_data.get("public_products_coordinator")
            if shared is not None:
                hass.async_create_task(shared.async_request_refresh())

        domain_data["public_products_retry_unsub"] = hass.async_call_later(
            PUBLIC_PRODUCTS_RETRY_DELAY, _do_retry
        )
        _LOGGER.debug(
            "Scheduled public tariffs retry in %ds", PUBLIC_PRODUCTS_RETRY_DELAY
        )

    async def _async_update_public_products() -> dict[str, Any]:
        products = await fetch_public_tariffs(session)
        if products is None:
            _schedule_retry()
            cached = domain_data.get("public_products_cache")
            if cached:
                _LOGGER.warning(
                    "Public tariffs unavailable - using cached data, retrying in %ds",
                    PUBLIC_PRODUCTS_RETRY_DELAY,
                )
                return cached
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="public_tariffs_unavailable"
            )
        _cancel_retry()
        domain_data["public_products_cache"] = products
        return products

    return _async_update_public_products


async def async_get_public_products_coordinator(
    hass: HomeAssistant, session: aiohttp.ClientSession
) -> DataUpdateCoordinator:
    """Return the public-tariffs coordinator shared by all config entries."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    coordinator = domain_data.get("public_products_coordinator")
    if coordinator is not None:
        if coordinator.data is None:
            await coordinator.async_request_refresh()
        return coordinator

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=f"{DOMAIN}_public_products",
        update_method=build_public_products_updater(hass, session, domain_data),
        update_interval=PUBLIC_PRODUCTS_UPDATE_INTERVAL,
    )
    await coordinator.async_refresh()
    domain_data["public_products_coordinator"] = coordinator
    return coordinator


def async_release_public_products(hass: HomeAssistant) -> None:
    """Drop the shared public-tariffs state once no entry is loaded."""
    domain_data = hass.data.get(DOMAIN, {})
    unsub = domain_data.pop("public_products_retry_unsub", None)
    if unsub is not None:
        unsub()
    domain_data.pop("public_products_coordinator", None)
    domain_data.pop("public_products_cache", None)
    domain_data.pop("public_owner", None)
