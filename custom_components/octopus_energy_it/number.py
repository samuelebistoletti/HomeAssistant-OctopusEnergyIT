"""Number entities per Octopus Energy Italy."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_MIN_DISPATCH_MINUTES,
    CONF_SMART_CHARGING_DISCOUNT,
    DEFAULT_MIN_DISPATCH_MINUTES,
    DEFAULT_SMART_CHARGING_DISCOUNT,
    DOMAIN,
)
from .entity import (
    CAPABILITY_PREFERENCES,
    OctopusCoordinatorEntity,
    OctopusDeviceScheduleMixin,
    device_supports,
    device_time_window,
    first_device_schedule,
    get_account_data,
    resolve_account_numbers,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Configure number entities."""
    coordinator = entry.runtime_data.coordinator
    api = entry.runtime_data.api

    account_numbers = resolve_account_numbers(
        entry, coordinator, entry.runtime_data.account_number
    )

    entities: list[NumberEntity] = []
    discount_added = False

    for account_number in account_numbers:
        account_data = get_account_data(coordinator, account_number)
        if not account_data:
            continue

        devices = account_data.get("devices") or []
        if not isinstance(devices, list):
            continue

        if not discount_added and any(
            isinstance(device, dict)
            and device.get("deviceType") in ("ELECTRIC_VEHICLES", "CHARGE_POINTS")
            for device in devices
        ):
            # One per login: the discount is a setting of the config entry.
            entities.append(
                OctopusSmartChargingDiscountNumber(account_number, coordinator, entry)
            )
            entities.append(
                OctopusMinDispatchDurationNumber(account_number, coordinator, entry)
            )
            discount_added = True

        for device in devices:
            if not isinstance(device, dict):
                continue
            device_id = device.get("id")
            schedule = first_device_schedule(device)
            if not device_id or not schedule:
                continue
            if device_supports(device, CAPABILITY_PREFERENCES) is False:
                continue

            entities.append(
                OctopusDeviceChargeTargetNumber(
                    account_number=account_number,
                    device_id=device_id,
                    coordinator=coordinator,
                    api=api,
                )
            )

    if entities:
        async_add_entities(entities)


class OctopusDeviceChargeTargetNumber(
    OctopusDeviceScheduleMixin, OctopusCoordinatorEntity, NumberEntity
):
    """Numero per modificare la percentuale di carica SmartFlex."""

    _attr_native_unit_of_measurement = "%"
    _attr_mode = NumberMode.SLIDER
    _attr_entity_registry_enabled_default = True
    _attr_translation_key = "ev_charge_target_number"
    _attr_icon = "mdi:target"

    def __init__(self, account_number: str, device_id: str, coordinator, api) -> None:
        super().__init__(account_number, coordinator)
        self._device_id = device_id
        self._api = api

        self._attr_unique_id = f"octopus_{account_number}_{device_id}_charge_target"

    def _parse_float(self, value: Any, default: float) -> float:
        try:
            if value is None:
                return default
            return float(str(value))
        except (TypeError, ValueError):
            return default

    @property
    def translation_placeholders(self) -> dict[str, str]:
        placeholders = super().translation_placeholders
        device = self._current_device()
        placeholders["device"] = (device or {}).get("name") or self._device_id
        return placeholders

    # NumberEntity API ----------------------------------------------------
    @property
    def native_value(self) -> float | None:
        return self._current_target_percentage()

    @property
    def native_min_value(self) -> float:
        setting = self._schedule_setting()
        if setting:
            return self._parse_float(setting.get("min"), 10)
        return 10

    @property
    def native_max_value(self) -> float:
        setting = self._schedule_setting()
        if setting:
            return self._parse_float(setting.get("max"), 100)
        return 100

    @property
    def native_step(self) -> float:
        setting = self._schedule_setting()
        if setting:
            step = self._parse_float(setting.get("step"), 1)
            return step if step > 0 else 1
        return 1

    async def async_set_native_value(self, value: float) -> None:
        target_time = self._current_target_time()
        if not target_time:
            setting = self._schedule_setting()
            target_time = (
                str(setting.get("timeFrom", "06:00"))[:5] if setting else "06:00"
            )

        step = self.native_step or 1
        target_percentage = int(round(value / step) * step)

        min_value = int(self.native_min_value)
        max_value = int(self.native_max_value)
        if min_value > max_value:
            min_value, max_value = max_value, min_value
        target_percentage = max(min_value, min(max_value, target_percentage))

        success = await self._api.set_device_preferences(
            self._device_id,
            target_percentage,
            target_time,
            time_window=device_time_window(self._current_device()),
        )
        if not success:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="charge_target_update_failed",
            )

        self._update_local_schedule(
            target_percentage=target_percentage, target_time=f"{target_time}:00"
        )
        await self.coordinator.async_request_refresh()


class OctopusSmartChargingDiscountNumber(OctopusCoordinatorEntity, NumberEntity):
    """Intelligent Octopus discount used for the estimated saving statistics.

    The API does not expose it, so the user aligns it with the Octopus rules
    or bill. The value lives in the config entry options; changing it only
    affects the saving booked from then on.
    """

    _attr_translation_key = "smart_charging_discount"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = "%"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:sale"

    def __init__(self, account_number: str, coordinator, entry: ConfigEntry) -> None:
        super().__init__(account_number, coordinator)
        self._entry = entry
        self._attr_unique_id = f"octopus_{account_number}_smart_charging_discount"

    @property
    def native_value(self) -> float:
        return float(
            self._entry.options.get(
                CONF_SMART_CHARGING_DISCOUNT, DEFAULT_SMART_CHARGING_DISCOUNT
            )
        )

    async def async_set_native_value(self, value: float) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry,
            options={**self._entry.options, CONF_SMART_CHARGING_DISCOUNT: int(value)},
        )
        self.async_write_ha_state()


class OctopusMinDispatchDurationNumber(OctopusCoordinatorEntity, NumberEntity):
    """Shortest planned dispatch the dispatch sensors take into account.

    Shorter dispatches are left out of the dispatching binary sensor and the
    dispatch sensors (they are still kept in the dispatch history). The value
    lives in the config entry options and applies from the next update.
    """

    _attr_translation_key = "min_dispatch_duration"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = "min"
    _attr_native_min_value = 0
    _attr_native_max_value = 120
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:timer-sand"

    def __init__(self, account_number: str, coordinator, entry: ConfigEntry) -> None:
        super().__init__(account_number, coordinator)
        self._entry = entry
        self._attr_unique_id = f"octopus_{account_number}_min_dispatch_duration"

    @property
    def native_value(self) -> float:
        return float(
            self._entry.options.get(
                CONF_MIN_DISPATCH_MINUTES, DEFAULT_MIN_DISPATCH_MINUTES
            )
        )

    async def async_set_native_value(self, value: float) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry,
            options={**self._entry.options, CONF_MIN_DISPATCH_MINUTES: int(value)},
        )
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
