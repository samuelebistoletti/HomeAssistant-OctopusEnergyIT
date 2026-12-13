"""Event entities of the Octopus Energy Italy integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import OctopusCoordinatorEntity, get_account_data, resolve_account_numbers

EVENT_NEW_BILL = "new_bill"

_EVENT_ATTRIBUTES = (
    "number",
    "commodity",
    "issued_date",
    "period_start",
    "period_end",
    "amount",
    "amount_remaining",
    "due_date",
    "consumption",
    "unit",
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create the new-bill event entity of each account that has bills."""
    coordinator = entry.runtime_data.coordinator
    account_numbers = resolve_account_numbers(
        entry, coordinator, entry.runtime_data.account_number
    )
    async_add_entities(
        OctopusNewBillEvent(account_number, coordinator)
        for account_number in account_numbers
        if (get_account_data(coordinator, account_number) or {}).get("bills")
    )


def _all_bills(account_data: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Return the bills of every supply of an account, oldest first."""
    bills = [
        bill
        for supply in ((account_data or {}).get("bills") or {}).values()
        for bill in supply.get("bills") or []
    ]
    return sorted(bills, key=lambda bill: (bill["issued_date"] or "", bill["number"]))


class OctopusNewBillEvent(OctopusCoordinatorEntity, EventEntity):
    """Fires ``new_bill`` when Octopus issues a bill, for automations.

    The first time, the bills already issued are taken as known. After a
    restart, the bills issued after the last event (restored with the entity
    state) fire, so a bill issued while Home Assistant was off is not missed.
    """

    _attr_translation_key = "new_bill"
    _attr_event_types = [EVENT_NEW_BILL]
    _attr_icon = "mdi:receipt-text-plus"

    def __init__(self, account_number, coordinator) -> None:
        super().__init__(account_number, coordinator)
        self._attr_unique_id = f"octopus_{account_number}_new_bill"
        self._known: set[str] | None = None
        self._last_issued: str | None = None

    async def async_added_to_hass(self) -> None:
        """Restore the issue date of the last notified bill, then catch up."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            self._last_issued = last.attributes.get("issued_date")
        self._check_new_bills()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._check_new_bills()
        super()._handle_coordinator_update()

    @callback
    def _check_new_bills(self) -> None:
        bills = _all_bills(get_account_data(self.coordinator, self._account_number))
        if not bills:
            return  # bills not read yet: keep waiting for a baseline
        if self._known is None:
            last = self._last_issued
            self._known = {
                bill["id"]
                for bill in bills
                if last is None or (bill["issued_date"] or "") <= last
            }
        for bill in bills:
            if bill["id"] in self._known:
                continue
            self._known.add(bill["id"])
            self._trigger_event(
                EVENT_NEW_BILL, {key: bill.get(key) for key in _EVENT_ATTRIBUTES}
            )
            if self.hass is not None:
                self.async_write_ha_state()
