"""Event entities of the Octopus Energy Italy integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import OctopusCoordinatorEntity, get_account_data, resolve_account_numbers

EVENT_NEW_BILL = "new_bill"
# Section of the entry memory: account number -> ids of the bills announced.
_BILLS = "bills"
# Bills remembered per account; a home gets one or two a month.
MAX_KNOWN = 2000
MAX_ID = 64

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

    The first time, the bills already issued are taken as known. The bills
    announced are remembered across restarts, so each bill fires once: also
    one issued while Home Assistant was off, or published after a newer one.
    An entity that has no such memory yet (it was added before the memory
    existed) starts from the issue date of its last event.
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
        bills = _all_bills(self.account)
        if not bills:
            return  # bills not read yet: keep waiting for a baseline
        memory = self.coordinator.memory
        if self._known is None:
            remembered = memory.section(_BILLS).get(self._account_number)
            last = self._last_issued
            self._known = (
                {str(bill_id)[:MAX_ID] for bill_id in remembered[:MAX_KNOWN]}
                if isinstance(remembered, list)
                else {
                    bill["id"]
                    for bill in bills
                    if last is None or (bill["issued_date"] or "") <= last
                }
            )
        for bill in bills:
            # An id that long is not one, and every id is kept on disk.
            if bill["id"] in self._known or len(bill["id"]) > MAX_ID:
                continue
            self._known.add(bill["id"])
            self._trigger_event(
                EVENT_NEW_BILL, {key: bill.get(key) for key in _EVENT_ATTRIBUTES}
            )
            if self.hass is not None:
                self.async_write_ha_state()
        if len(self._known) > MAX_KNOWN:
            self._known = {bill["id"] for bill in bills[-MAX_KNOWN:]}
        memory.remember(_BILLS, self._account_number, sorted(self._known))
