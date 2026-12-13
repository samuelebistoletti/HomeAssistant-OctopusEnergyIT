"""Local history of the Intelligent Octopus planned dispatches.

Kraken only returns the dispatches still planned: once a dispatch ends, or is
cancelled, it disappears. The coordinator hands every polled plan to
``DispatchHistory.record``, which keeps each dispatch per device for
``RETENTION`` in a ``Store``, so it can be looked up later ("why was the car
charging at 03:00?").
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

STORAGE_VERSION = 1
RETENTION = timedelta(days=7)
# Writes are batched: the plan is polled every 30 seconds.
SAVE_DELAY = 60  # seconds


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    parsed = dt_util.parse_datetime(value)
    return dt_util.as_utc(parsed) if parsed else None


def dispatch_duration(dispatch: dict[str, Any]) -> timedelta | None:
    """Return how long a planned dispatch lasts, None if its times are invalid."""
    start, end = _parse(dispatch.get("start")), _parse(dispatch.get("end"))
    if start is None or end is None:
        return None
    return end - start


def filter_short_dispatches(
    dispatches: Iterable[dict[str, Any]], minimum: timedelta
) -> list[dict[str, Any]]:
    """Drop dispatches shorter than *minimum* (kept: invalid times, minimum 0)."""
    if minimum <= timedelta(0):
        return list(dispatches)
    kept = []
    for dispatch in dispatches:
        duration = dispatch_duration(dispatch)
        if duration is None or duration >= minimum:
            kept.append(dispatch)
    return kept


class DispatchHistory:
    """Dispatches seen per device, kept for ``RETENTION``."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Bind the history to the storage file of one config entry."""
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.dispatches"
        )
        # "<device id>|<start>" -> stored dispatch
        self._dispatches: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        """Read the stored history."""
        stored = await self._store.async_load() or {}
        self._dispatches = {
            f"{item['device_id']}|{item['start']}": item
            for item in stored.get("dispatches") or []
            if item.get("device_id") and item.get("start")
        }

    async def async_remove(self) -> None:
        """Delete the storage file (the config entry was removed)."""
        await self._store.async_remove()

    def _data(self) -> dict[str, Any]:
        return {"dispatches": list(self._dispatches.values())}

    def record(self, planned: Iterable[dict[str, Any]], now: datetime) -> bool:
        """Merge a polled plan into the history; return True if it changed.

        A dispatch is identified by device and start. Its end, energy and
        type follow the latest plan; ``first_seen``/``last_seen`` say when it
        was planned and when it was last in the plan (a dispatch that leaves
        the plan before its end was cancelled or cut short).
        """
        changed = False
        seen = now.isoformat()
        for dispatch in planned:
            device_id = (dispatch.get("meta") or {}).get("deviceId")
            start, end = _parse(dispatch.get("start")), _parse(dispatch.get("end"))
            if not device_id or start is None or end is None:
                continue
            key = f"{device_id}|{start.isoformat()}"
            entry = self._dispatches.get(key)
            update = {
                "device_id": device_id,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "type": dispatch.get("type"),
                "energy_kwh": dispatch.get("deltaKwh"),
            }
            if entry is None:
                self._dispatches[key] = {
                    **update,
                    "first_seen": seen,
                    "last_seen": seen,
                }
                changed = True
                continue
            if any(entry.get(k) != v for k, v in update.items()):
                entry.update(update)
                changed = True
            entry["last_seen"] = seen
        cutoff = now - RETENTION
        for key in [
            key
            for key, item in self._dispatches.items()
            if (_parse(item.get("end")) or now) < cutoff
        ]:
            del self._dispatches[key]
            changed = True
        # last_seen moves at every poll: save it with the next real change,
        # or at shutdown, rather than every 30 seconds.
        if changed:
            self._store.async_delay_save(self._data, SAVE_DELAY)
        return changed

    def query(
        self, device_id: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """Return the dispatches of *device_id* overlapping [start, end], oldest first."""
        found = []
        for item in self._dispatches.values():
            if item["device_id"] != device_id:
                continue
            item_start, item_end = _parse(item["start"]), _parse(item["end"])
            if item_start is None or item_end is None:
                continue
            if item_start <= end and item_end >= start:
                found.append(dict(item))
        return sorted(found, key=lambda item: item["start"])
