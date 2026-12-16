"""What a config entry has to remember across restarts.

Small facts that Home Assistant keeps nowhere else, in one ``Store`` per
entry: the meter register behind each statistic made from readings, the cost
statistics written from the daily consumption, and the bills already
announced by the new-bill event. Each owner has a section, a dict of its own
keys.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN

STORAGE_VERSION = 1
SAVE_DELAY = 30  # seconds
# Keys kept in one section. An account has a handful: when a section is
# full nothing new is remembered, as before this memory existed.
MAX_KEYS = 200


class EntryMemory:
    """Sections of remembered values, saved a little after each change."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Bind the memory to the storage file of one config entry."""
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.memory"
        )
        self._sections: dict[str, dict[str, Any]] = {}
        self._unsaved = False

    async def async_load(self) -> None:
        """Read the stored sections."""
        stored = await self._store.async_load()
        self._sections = {
            name: dict(list(values.items())[:MAX_KEYS])
            for name, values in (stored if isinstance(stored, dict) else {}).items()
            if isinstance(values, dict)
        }

    def section(self, name: str) -> Mapping[str, Any]:
        """Return what one owner remembers (read only)."""
        return MappingProxyType(self._sections.get(name, {}))

    def remember(self, section: str, key: str, value: Any) -> None:
        """Keep *value*, which must be JSON, under *key* of *section*."""
        values = self._sections.setdefault(section, {})
        if key in values:
            if values[key] == value:
                return
        elif len(values) >= MAX_KEYS:
            return
        values[key] = value
        self._unsaved = True
        self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    def _data_to_save(self) -> dict[str, Any]:
        self._unsaved = False
        return self._sections

    async def async_save(self) -> None:
        """Write what is not saved yet, now (the entry is unloaded).

        A save left waiting would otherwise write the file again after
        ``async_remove`` deleted it.
        """
        if self._unsaved:
            await self._store.async_save(self._data_to_save())

    async def async_remove(self) -> None:
        """Delete the storage file (the config entry was removed)."""
        await self._store.async_remove()
