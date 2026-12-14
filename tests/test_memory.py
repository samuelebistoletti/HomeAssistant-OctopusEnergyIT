"""Tests for the entry memory (values kept across restarts)."""

from __future__ import annotations

import pytest

from custom_components.octopus_energy_it import memory as memory_mod
from custom_components.octopus_energy_it.memory import EntryMemory


async def _loaded(stored=None) -> EntryMemory:
    memory = EntryMemory(None, "entry-1")
    memory._store.loaded = stored
    await memory.async_load()
    return memory


async def test_what_is_remembered_is_saved_and_read_back():
    memory = await _loaded()
    assert memory._store.key == "octopus_energy_it.entry-1.memory"
    assert dict(memory.section("bills")) == {}

    memory.remember("bills", "A-1", ["1", "2"])
    memory.remember("registers", "stat", None)

    saved = memory._store.saved
    assert saved == {"bills": {"A-1": ["1", "2"]}, "registers": {"stat": None}}
    again = await _loaded(saved)
    assert again.section("bills")["A-1"] == ["1", "2"]
    assert "stat" in again.section("registers")


async def test_an_unchanged_value_is_not_saved_again():
    memory = await _loaded({"bills": {"A-1": ["1"]}})

    memory.remember("bills", "A-1", ["1"])

    assert memory._store.saved is None


async def test_a_section_is_read_only_and_bounded(monkeypatch):
    monkeypatch.setattr(memory_mod, "MAX_KEYS", 2)
    memory = await _loaded({"s": {"a": 1, "b": 2, "c": 3}})
    assert dict(memory.section("s")) == {"a": 1, "b": 2}

    memory.remember("s", "d", 4)  # full: not remembered
    memory.remember("s", "a", 9)  # a known key still changes

    assert dict(memory.section("s")) == {"a": 9, "b": 2}
    with pytest.raises(TypeError):
        memory.section("s")["x"] = 1


@pytest.mark.parametrize("stored", [None, [], "text", {"bills": ["not a dict"]}])
async def test_a_file_that_is_not_what_was_saved_is_ignored(stored):
    memory = await _loaded(stored)
    assert dict(memory.section("bills")) == {}


async def test_remove_deletes_the_file():
    memory = await _loaded()
    await memory.async_remove()
    assert memory._store.removed is True


async def test_unload_writes_what_is_not_saved_yet_once():
    memory = await _loaded()
    await memory.async_save()
    assert memory._store.saved is None

    memory.remember("bills", "A-1", ["1"])
    memory._store.saved = None  # the delayed save has not run yet
    memory._unsaved = True
    await memory.async_save()

    assert memory._store.saved == {"bills": {"A-1": ["1"]}}
    assert memory._unsaved is False
