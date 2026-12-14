"""Switch platform for Octopus Energy Italy."""

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.dt import utcnow

from .const import DOMAIN
from .entity import (
    CAPABILITY_BOOST,
    CAPABILITY_SUSPEND,
    OctopusCoordinatorEntity,
    OctopusPendingStateMixin,
    boost_flags,
    device_supports,
    find_device,
    resolve_account_numbers,
)
from .util import mask, mask_all, one_line

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Octopus switch from config entry."""
    _LOGGER.debug("Setting up switch platform at %s", utcnow().strftime("%H:%M:%S"))

    api = config_entry.runtime_data.api
    account_number = config_entry.runtime_data.account_number
    coordinator = config_entry.runtime_data.coordinator

    # Check for valid data in coordinator
    if not coordinator.data:
        _LOGGER.info("No data in coordinator, not creating switches")
        return

    account_numbers = resolve_account_numbers(config_entry, coordinator, account_number)

    _LOGGER.debug("Creating switches for accounts: %s", mask_all(account_numbers))

    switches = []

    for acc_num in account_numbers:
        if acc_num not in coordinator.data:
            _LOGGER.info(
                "No data for account %s in coordinator, skipping switches",
                mask(acc_num),
            )
            continue

        # Extract devices from the coordinator data structure
        account_data = coordinator.data.get(acc_num, {})
        devices = account_data.get("devices", [])

        if not devices:
            _LOGGER.info(
                "No devices found for account %s, not creating switches", mask(acc_num)
            )
            continue

        # Only create switches if we have valid devices
        for device in devices:
            if "id" not in device:
                _LOGGER.warning(
                    "Device without an id, with the fields %s", sorted(device)
                )
                continue
            if device_supports(device, CAPABILITY_SUSPEND) is False:
                continue
            switches.append(OctopusSwitch(api, device, coordinator, acc_num))

    # Only add entities if we have any
    if switches:
        async_add_entities(switches, update_before_add=True)
    else:
        _LOGGER.info("No valid devices to create switches for any account")

    # Setup boost charge switches for all accounts
    await _setup_boost_charge_switches(
        hass, config_entry, async_add_entities, api, account_numbers
    )


async def _setup_boost_charge_switches(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    client,
    account_numbers: list[str],
) -> None:
    """Set up boost charge switches for all accounts."""
    try:
        coordinator = entry.runtime_data.coordinator
        switches = []

        for acc_num in account_numbers:
            account_data = coordinator.data.get(acc_num, {}) if coordinator.data else {}
            devices = account_data.get("devices", [])

            for device in devices:
                device_id = device.get("id")
                device_type = device.get("deviceType")
                device_name = device.get("name", f"Device {device_id}")

                supports_boost = device_supports(device, CAPABILITY_BOOST)
                if supports_boost is None:  # capabilities unknown: by type
                    supports_boost = device_type in [
                        "ELECTRIC_VEHICLES",
                        "CHARGE_POINTS",
                    ]
                if supports_boost and device_id:
                    switches.append(
                        BoostChargeSwitch(
                            coordinator, client, device_id, device_name, acc_num
                        )
                    )

        if switches:
            async_add_entities(switches)
            _LOGGER.info("Set up %d boost charge switch(es)", len(switches))
        else:
            _LOGGER.info(
                "No electric vehicles or charge points found for boost charge switches"
            )

    except Exception as err:  # noqa: BLE001 - boost switches are optional
        _LOGGER.error("Failed to set up boost charge switches: %s", err)


def _smart_control_enabled(device: dict[str, Any]) -> bool:
    """Return True unless the device's smart control is suspended (or unknown)."""
    return not (device.get("status") or {}).get("isSuspended", True)


class OctopusSwitch(OctopusPendingStateMixin, OctopusCoordinatorEntity, SwitchEntity):
    """Switch that suspends or resumes the smart control of a device."""

    _attr_translation_key = "ev_charge_smart_control"
    _attr_icon = "mdi:car-electric"

    def __init__(self, api, device, coordinator, account_number) -> None:
        """Initialize the Octopus switch entity."""
        super().__init__(account_number, coordinator)
        self._api = api
        self._device_id = device["id"]
        self._device_name: str = device.get("name") or device["id"]
        self._attr_unique_id = (
            f"octopus_{self._account_number}_{self._device_id}_ev_charge_smart_control"
        )

    def _device(self) -> dict[str, Any] | None:
        return find_device(self.coordinator, self._account_number, self._device_id)

    def _reported_state(self) -> bool | None:
        """Return True while Octopus controls the charging."""
        device = self._device()
        return _smart_control_enabled(device) if device else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Let Octopus control the charging again."""
        await self._async_set_smart_control(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Suspend the smart control of the device."""
        await self._async_set_smart_control(False)

    async def _async_set_smart_control(self, enabled: bool) -> None:
        """Send the suspension change; show the new state until Kraken confirms.

        A refused or failed command rolls the state back and raises, so the
        user (or an automation) is told that nothing changed.
        """
        action = "UNSUSPEND" if enabled else "SUSPEND"
        self._set_pending(enabled)

        try:
            success = await self._api.change_device_suspension(self._device_id, action)
        except Exception:
            _LOGGER.exception("Error sending %s for device %s", action, self._device_id)
            success = False

        if not success:
            self._clear_pending()
            self.async_write_ha_state()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=(
                    "smart_control_enable_failed"
                    if enabled
                    else "smart_control_disable_failed"
                ),
            )
        await self.coordinator.async_request_refresh()

    @property
    def available(self) -> bool:
        """Return True while the last update worked and the device is there."""
        return bool(self.coordinator.last_update_success) and self._device() is not None

    @property
    def translation_placeholders(self) -> dict[str, str]:
        placeholders = super().translation_placeholders
        placeholders["device"] = one_line(self._device_name)
        return placeholders


class BoostChargeSwitch(
    OctopusPendingStateMixin, OctopusCoordinatorEntity, SwitchEntity
):
    """Switch to control boost charging for a specific device."""

    _attr_translation_key = "ev_boost_charge"
    _attr_icon = "mdi:lightning-bolt"

    def __init__(
        self,
        coordinator,
        client,
        device_id: str,
        device_name: str,
        account_number: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(account_number, coordinator)
        self._api = client
        self._device_id = device_id
        self._device_name = device_name
        self._attr_unique_id = f"{DOMAIN}_{account_number}_{device_id}_boost_charge"

    def _device(self) -> dict[str, Any] | None:
        return find_device(self.coordinator, self._account_number, self._device_id)

    def _reported_state(self) -> bool | None:
        """Return True while a boost charge is in progress."""
        device = self._device()
        return boost_flags(device)[0] if device else None

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        if not self.coordinator.last_update_success:
            return False
        device = self._device()
        if not device:
            return False
        return boost_flags(device)[1] or _smart_control_enabled(device)

    @property
    def translation_placeholders(self) -> dict[str, str]:
        placeholders = super().translation_placeholders
        placeholders["device"] = one_line(self._device_name)
        return placeholders

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on boost charging."""
        if not self._device():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="device_unavailable"
            )
        await self._async_update_boost("BOOST", "boost_charge_failed", pending=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off boost charging."""
        await self._async_update_boost("CANCEL", "boost_cancel_failed", pending=False)

    async def _async_update_boost(
        self, action: str, error_key: str, *, pending: bool
    ) -> None:
        """Send a boost *action*; on failure clear the pending state and raise."""
        self._set_pending(pending)
        try:
            result = await self._api.update_boost_charge(self._device_id, action)
        except Exception:
            _LOGGER.exception("Boost %s failed for device %s", action, self._device_id)
            result = None

        if result is None:
            self._clear_pending()
            self.async_write_ha_state()
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key=error_key
            )

        _LOGGER.info("Boost %s accepted for device %s", action, self._device_id)
        await self.coordinator.async_request_refresh()
