"""Shared helpers for Octopus Energy Italy entities."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.dt import utcnow

from .const import DEFAULT_TIME_WINDOW, DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Shared data-access helpers (used by number.py, select.py, …)
# ---------------------------------------------------------------------------


def get_account_data(coordinator, account_number: str) -> dict[str, Any] | None:
    """Return the account dict for *account_number* from coordinator data."""
    data = getattr(coordinator, "data", None)
    if isinstance(data, dict):
        account_data = data.get(account_number)
        if isinstance(account_data, dict):
            return account_data
    return None


def find_device(
    coordinator, account_number: str, device_id: str
) -> dict[str, Any] | None:
    """Return the device *device_id* of *account_number*, None if it is not there."""
    account = get_account_data(coordinator, account_number)
    devices = (account or {}).get("devices")
    if not isinstance(devices, list):
        return None
    for device in devices:
        if isinstance(device, dict) and device.get("id") == device_id:
            return device
    return None


def first_device_schedule(device: dict[str, Any]) -> dict[str, Any] | None:
    """Return the first schedule entry from device preferences, or None."""
    preferences = device.get("preferences") or {}
    if not isinstance(preferences, dict):
        return None
    schedules = preferences.get("schedules") or []
    if not isinstance(schedules, list):
        return None
    for entry in schedules:
        if isinstance(entry, dict):
            return entry
    return None


def device_schedule_setting(device: dict[str, Any]) -> dict[str, Any] | None:
    """Return the first scheduleSettings entry from preferenceSetting, or None."""
    pref_setting = device.get("preferenceSetting") or {}
    if not isinstance(pref_setting, dict):
        return None
    settings = pref_setting.get("scheduleSettings") or []
    if not isinstance(settings, list):
        return None
    for entry in settings:
        if isinstance(entry, dict):
            return entry
    return None


CAPABILITY_BOOST = "FlexTriggerBoostChargeCapability"
CAPABILITY_SUSPEND = "FlexSuspendDeviceCapability"
CAPABILITY_PREFERENCES = "FlexUpdatePreferencesCapability"

# Device states in which Kraken accepts a boost charge (if not suspended). Each
# one implies the device has completed onboarding.
BOOSTABLE_STATES = {"SMART_CONTROL_CAPABLE", "SMART_CONTROL_IN_PROGRESS", "BOOSTING"}


def boost_flags(device: dict[str, Any]) -> tuple[bool, bool]:
    """Return ``(boost_active, boost_available)`` from a device's status."""
    status = device.get("status") or {}
    state = (status.get("currentState") or "").upper()
    active = "BOOST" in state
    available = not status.get("isSuspended", False) and state in BOOSTABLE_STATES
    return active, available


def device_supports(device: dict[str, Any], capability: str) -> bool | None:
    """Return whether the device lists *capability*; None if capabilities are unknown."""
    capabilities = device.get("capabilities")
    if not isinstance(capabilities, list):
        return None
    return any(
        isinstance(item, dict) and item.get("__typename") == capability
        for item in capabilities
    )


def device_time_window(device: dict[str, Any] | None) -> tuple[str, str]:
    """Return the (from, to) HH:MM window allowed for the ready-by time."""
    setting = device_schedule_setting(device or {}) or {}
    time_from, time_to = setting.get("timeFrom"), setting.get("timeTo")
    if not time_from or not time_to:
        return DEFAULT_TIME_WINDOW
    return str(time_from)[:5], str(time_to)[:5]


def resolve_account_numbers(
    entry: ConfigEntry,
    coordinator,
    primary_account_number: str | None = None,
) -> list[str]:
    """Return the list of account numbers for this config entry.

    Falls back progressively:
    1. ``entry.data["account_numbers"]``
    2. ``primary_account_number`` (single-account legacy path)
    3. All keys present in ``coordinator.data``
    """
    account_numbers: list[str] = list(entry.data.get("account_numbers") or [])
    if not account_numbers and primary_account_number:
        account_numbers = [primary_account_number]
    if not account_numbers and coordinator.data:
        account_numbers = list(coordinator.data.keys())
    return account_numbers


class OctopusEntityMixin:
    """Mixin that configures shared attributes for Octopus entities."""

    _attr_has_entity_name = True

    def __init__(self, account_number: str) -> None:
        self._account_number = account_number
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, account_number)},
            manufacturer="Octopus Energy Italy",
            model="Kraken",
            name=f"{account_number}",
        )

    @property
    def translation_placeholders(self) -> dict[str, str]:
        """Expose placeholders for translated strings."""
        return {"account": self._account_number}


class OctopusCoordinatorEntity(OctopusEntityMixin, CoordinatorEntity):
    """Base entity for coordinator-backed Octopus entities."""

    def __init__(self, account_number: str, coordinator) -> None:
        OctopusEntityMixin.__init__(self, account_number)
        CoordinatorEntity.__init__(self, coordinator)

    @property
    def account(self) -> dict[str, Any] | None:
        """Return the entity's account data, None while the coordinator has none."""
        return get_account_data(self.coordinator, self._account_number)


PENDING_STATE_TIMEOUT = timedelta(minutes=5)


class OctopusPendingStateMixin:
    """Optimistic on/off state for a switch whose command Kraken applies later.

    After a command the entity shows the requested state until the device
    data confirms it or ``PENDING_STATE_TIMEOUT`` passes; a refused command
    clears it at once. The switch only says what the device data reports
    (``_reported_state``) and sends its command after ``_set_pending``.
    """

    _device_id: str
    _pending_state: bool | None = None
    _pending_until: datetime | None = None

    def _reported_state(self) -> bool | None:
        """Return the state in the device data, None when the device is not there."""
        raise NotImplementedError

    @property
    def is_on(self) -> bool:
        """Return the requested state while it is pending, else the reported one."""
        pending = self._pending()
        if pending is not None:
            return pending
        return bool(self._reported_state())

    @callback
    def _handle_coordinator_update(self) -> None:
        """Stop showing the requested state once Kraken reports it."""
        reported = self._reported_state()
        if reported is not None:
            self._confirm_pending(reported)
        self.async_write_ha_state()

    def _set_pending(self, state: bool) -> None:
        """Show *state* from now on and write it."""
        self._pending_state = state
        self._pending_until = utcnow() + PENDING_STATE_TIMEOUT
        self.async_write_ha_state()

    def _clear_pending(self) -> None:
        self._pending_state = None
        self._pending_until = None

    def _pending(self) -> bool | None:
        """Return the requested state while it is waiting for confirmation."""
        if self._pending_state is None:
            return None
        if self._pending_until is not None and utcnow() > self._pending_until:
            _LOGGER.warning(
                "The change requested for device %s was not confirmed in time, "
                "showing the state Octopus reports",
                self._device_id,
            )
            self._clear_pending()
            return None
        return self._pending_state

    def _confirm_pending(self, actual: bool) -> None:
        """Stop waiting once the device data shows the requested state."""
        if self._pending_state is not None and actual == self._pending_state:
            self._clear_pending()


class OctopusDeviceScheduleMixin:
    """Mixin providing shared device-schedule helpers for number/select entities."""

    _device_id: str
    _account_number: str

    def _current_device(self) -> dict[str, Any] | None:
        return find_device(self.coordinator, self._account_number, self._device_id)

    def _current_schedule(self) -> dict[str, Any] | None:
        device = self._current_device()
        if not device:
            return None
        return first_device_schedule(device)

    def _schedule_setting(self) -> dict[str, Any] | None:
        device = self._current_device()
        if not device:
            return None
        return device_schedule_setting(device)

    def _current_target_percentage(self) -> int | None:
        schedule = self._current_schedule()
        if not schedule:
            return None
        value = schedule.get("max")
        if value is None:
            return None
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    def _current_target_time(self) -> str | None:
        schedule = self._current_schedule()
        if not schedule:
            return None
        time_value = schedule.get("time")
        if not time_value:
            return None
        return str(time_value)[:5]

    def _update_local_schedule(
        self, *, target_percentage: int | None = None, target_time: str | None = None
    ) -> None:
        device = self._current_device()
        if device is None:
            return
        schedule = first_device_schedule(device)
        if schedule is not None:
            if target_percentage is not None:
                schedule["max"] = target_percentage
            if target_time is not None:
                schedule["time"] = (
                    target_time if len(target_time) > 5 else f"{target_time}:00"
                )
        # The nested device dict was mutated in-place above, so all subscribers
        # already see the new values via the shared reference.  We wrap the top-level
        # dict in a new object solely to satisfy async_set_updated_data's expectation
        # of a "new" data object, which triggers the coordinator update signal.
        self.coordinator.async_set_updated_data(dict(self.coordinator.data))


class OctopusPublicProductsEntity(CoordinatorEntity):
    """Entity representing public products not tied to a specific account."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, *, device_identifier: str) -> None:
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_identifier)},
            manufacturer="Octopus Energy Italy",
            translation_key="public_tariffs",
        )
