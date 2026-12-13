"""Dispatch history, its service and the minimum dispatch duration (issue #43).

The filter itself is ``data_processor.filter_short_dispatches``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
import pytest

from custom_components.octopus_energy_it import services as services_mod
from custom_components.octopus_energy_it.data_processor import filter_short_dispatches
from custom_components.octopus_energy_it.dispatch_history import (
    RETENTION,
    DispatchHistory,
)
from custom_components.octopus_energy_it.number import OctopusMinDispatchDurationNumber

DEVICE = "00000000-aaaa-bbbb-cccc-000000000001"
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _dispatch(start, minutes, device=DEVICE, kwh=2.5, kind="SMART"):
    end = start + timedelta(minutes=minutes)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "deltaKwh": kwh,
        "type": kind,
        "meta": {"deviceId": device},
    }


def _history():
    return DispatchHistory(MagicMock(), "entry-1")


class TestFilterShortDispatches:
    def test_zero_keeps_everything(self):
        plan = [_dispatch(NOW, 5), _dispatch(NOW, 60)]
        assert filter_short_dispatches(plan, timedelta(0)) == plan

    def test_drops_shorter_keeps_equal_and_invalid(self):
        short, exact, long_ = (
            _dispatch(NOW, 5),
            _dispatch(NOW, 15),
            _dispatch(NOW, 90),
        )
        invalid = {"start": None, "end": None}
        kept = filter_short_dispatches(
            [short, exact, long_, invalid], timedelta(minutes=15)
        )
        assert kept == [exact, long_, invalid]


class TestDispatchHistory:
    def test_records_and_saves_new_dispatches(self):
        history = _history()
        assert history.record([_dispatch(NOW, 30)], NOW) is True
        (saved,) = history._store.saved["dispatches"]
        assert saved["device_id"] == DEVICE
        assert saved["energy_kwh"] == 2.5
        assert saved["first_seen"] == saved["last_seen"] == NOW.isoformat()

    def test_same_plan_updates_last_seen_without_saving(self):
        history = _history()
        history.record([_dispatch(NOW, 30)], NOW)
        history._store.saved = None
        later = NOW + timedelta(seconds=30)
        assert history.record([_dispatch(NOW, 30)], later) is False
        assert history._store.saved is None
        (item,) = history.query(DEVICE, NOW, NOW)
        assert item["last_seen"] == later.isoformat()
        assert item["first_seen"] == NOW.isoformat()

    def test_changed_end_follows_the_latest_plan(self):
        history = _history()
        history.record([_dispatch(NOW, 30)], NOW)
        history.record([_dispatch(NOW, 90, kwh=6.0)], NOW + timedelta(minutes=1))
        (item,) = history.query(DEVICE, NOW, NOW)
        assert item["end"] == (NOW + timedelta(minutes=90)).isoformat()
        assert item["energy_kwh"] == 6.0

    def test_dispatch_leaving_the_plan_is_kept(self):
        history = _history()
        history.record([_dispatch(NOW, 30)], NOW)
        history.record([], NOW + timedelta(hours=2))
        assert len(history.query(DEVICE, NOW, NOW)) == 1

    def test_old_dispatches_are_pruned(self):
        history = _history()
        old = NOW - RETENTION - timedelta(hours=2)
        history.record([_dispatch(old, 30)], old)
        history.record([], NOW)
        assert history.query(DEVICE, old, NOW) == []

    def test_query_filters_device_and_range(self):
        history = _history()
        history.record(
            [
                _dispatch(NOW, 60),
                _dispatch(NOW + timedelta(hours=3), 60),
                _dispatch(NOW, 60, device="other"),
                {"start": NOW.isoformat(), "end": NOW.isoformat()},  # no device
            ],
            NOW,
        )
        at = NOW + timedelta(minutes=30)
        assert [d["start"] for d in history.query(DEVICE, at, at)] == [NOW.isoformat()]
        assert len(history.query(DEVICE, NOW, NOW + timedelta(hours=5))) == 2

    async def test_load_and_remove(self):
        history = _history()
        history._store.loaded = {
            "dispatches": [
                {"device_id": DEVICE, "start": NOW.isoformat(), "end": NOW.isoformat()},
                {"device_id": None, "start": None},
            ]
        }
        await history.async_load()
        assert len(history._dispatches) == 1
        await history.async_remove()
        assert history._store.removed is True


def _hass_with_device(history, sessions=()):
    device = {"id": DEVICE, "name": "Trydan", "chargingSessions": list(sessions)}
    coordinator = SimpleNamespace(
        data={"A-1": {"devices": [device]}}, dispatch_history=history
    )
    entry = SimpleNamespace(
        state=ConfigEntryState.LOADED,
        runtime_data=SimpleNamespace(coordinator=coordinator),
    )
    hass = MagicMock()
    hass.config_entries.async_entries = MagicMock(return_value=[entry])
    return hass


class TestGetDispatchHistoryService:
    async def test_moment_lookup_returns_dispatch_and_session(self):
        history = _history()
        history.record([_dispatch(NOW, 120)], NOW)
        session = {
            "start": NOW.isoformat(),
            "end": (NOW + timedelta(hours=2)).isoformat(),
            "type": "SMART",
            "energy_kwh": 7.1,
            "soc_change": 20,
            "soc_final": 80,
            "cost": None,
        }
        hass = _hass_with_device(history, [session])
        at = NOW + timedelta(hours=1)
        result = await services_mod._async_get_dispatch_history(
            SimpleNamespace(hass=hass, data={"device_id": DEVICE, "start": at})
        )
        assert result["device_name"] == "Trydan"
        assert result["start"] == result["end"] == at.isoformat()
        assert len(result["dispatches"]) == 1
        assert result["charging_sessions"] == [
            {
                "start": session["start"],
                "end": session["end"],
                "type": "SMART",
                "energy_kwh": 7.1,
                "soc_change": 20,
                "soc_final": 80,
            }
        ]

    async def test_default_range_is_the_last_day(self, monkeypatch):
        monkeypatch.setattr(services_mod.dt_util, "utcnow", lambda: NOW)
        history = _history()
        history.record(
            [
                _dispatch(NOW - timedelta(hours=3), 60),
                _dispatch(NOW - timedelta(days=3), 60),
            ],
            NOW,
        )
        result = await services_mod._async_get_dispatch_history(
            SimpleNamespace(hass=_hass_with_device(history), data={"device_id": DEVICE})
        )
        assert result["end"] == NOW.isoformat()
        assert result["start"] == (NOW - timedelta(hours=24)).isoformat()
        assert len(result["dispatches"]) == 1

    async def test_unknown_device(self):
        hass = _hass_with_device(_history())
        with pytest.raises(ServiceValidationError):
            await services_mod._async_get_dispatch_history(
                SimpleNamespace(hass=hass, data={"device_id": "nope"})
            )

    def test_schema(self):
        data = services_mod.GET_DISPATCH_HISTORY_SCHEMA(
            {"device_id": DEVICE, "start": "2026-12-13 03:00:00"}
        )
        assert isinstance(data["start"], datetime)


class TestMinDispatchDurationNumber:
    async def test_reads_and_writes_the_option(self):
        entry = SimpleNamespace(options={"smart_charging_discount": 30})
        coordinator = MagicMock()

        async def _refresh():
            coordinator.refreshed = True

        coordinator.async_request_refresh = _refresh
        number = OctopusMinDispatchDurationNumber("A-1", coordinator, entry)
        assert number.native_value == 0
        number.hass = MagicMock()
        number.async_write_ha_state = MagicMock()
        await number.async_set_native_value(15)
        number.hass.config_entries.async_update_entry.assert_called_once_with(
            entry, options={"smart_charging_discount": 30, "min_dispatch_minutes": 15}
        )
        assert coordinator.refreshed is True
        assert number._attr_unique_id == "octopus_A-1_min_dispatch_duration"
