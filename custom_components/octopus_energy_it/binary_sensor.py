"""Binary sensors for the Octopus Energy Italy integration."""

import logging

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import OctopusCoordinatorEntity, resolve_account_numbers
from .util import mask, mask_all

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up Octopus Energy Italy binary sensors from a config entry."""
    coordinator = entry.runtime_data.coordinator
    account_number = entry.runtime_data.account_number

    account_numbers = resolve_account_numbers(entry, coordinator, account_number)
    _LOGGER.debug("Creating binary sensors for accounts: %s", mask_all(account_numbers))

    entities = []

    # Create binary sensors for each account with devices
    for acc_num in account_numbers:
        if (
            coordinator.data
            and acc_num in coordinator.data
            and coordinator.data[acc_num].get("devices")
        ):
            entities.append(
                OctopusIntelligentDispatchingBinarySensor(acc_num, coordinator)
            )
            _LOGGER.debug(
                "Added intelligent dispatching binary sensor for account %s",
                mask(acc_num),
            )
            _LOGGER.debug(
                "Available keys in coordinator for %s: %s",
                mask(acc_num),
                list(coordinator.data[acc_num].keys()),
            )
            if "planned_dispatches" in coordinator.data[acc_num]:
                _LOGGER.debug(
                    "Found %d planned dispatches in coordinator data",
                    len(coordinator.data[acc_num]["planned_dispatches"]),
                )
        else:
            _LOGGER.info(
                "No devices data for account %s, skipping intelligent dispatch sensor",
                mask(acc_num),
            )

    if entities:
        async_add_entities(entities)
    else:
        _LOGGER.info("No binary sensors to add for any account")


class OctopusIntelligentDispatchingBinarySensor(
    OctopusCoordinatorEntity, BinarySensorEntity
):
    """Binary sensor for Octopus EV Charge Intelligent Dispatching."""

    _attr_translation_key = "ev_intelligent_dispatching"
    _attr_icon = "mdi:clock-check"

    def __init__(self, account_number, coordinator) -> None:
        """Initialize the binary sensor for intelligent dispatching."""
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_intelligent_dispatching"

    @property
    def is_on(self) -> bool:
        """Return True while a planned dispatch is in progress.

        The processor works the plan out at every coordinator update
        (``current_start``), so the state is at most one poll old.
        """
        account_data = self.account
        return bool(account_data) and account_data.get("current_start") is not None

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return (
            self.coordinator is not None
            and self.coordinator.last_update_success
            and isinstance(self.coordinator.data, dict)
            and self._account_number in self.coordinator.data
        )
