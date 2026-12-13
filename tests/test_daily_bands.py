"""Tests for the daily F1/F2/F3 consumption and cost statistics (issue #41)."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.octopus_energy_it import (
    octopus_energy_it as client_mod,
    statistics as stats_mod,
)
from custom_components.octopus_energy_it.octopus_energy_it import (
    OctopusEnergyIT,
    parse_daily_measurement,
)
from custom_components.octopus_energy_it.statistics import (
    Cursor,
    StatisticsImporter,
    band_days,
    hourly_rows,
)

ROME = ZoneInfo("Europe/Rome")
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
ANSWER = json.loads(
    (Path(__file__).parent / "fixtures" / "daily_measurements.json").read_text(
        encoding="utf-8"
    )
)


def _midnight(month, day):
    return datetime(2026, month, day, tzinfo=ROME).astimezone(UTC)


def _days():
    return [
        parse_daily_measurement(edge["node"])
        for edge in ANSWER["data"]["property"]["measurements"]["edges"]
    ]


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_parse_daily_measurement():
    first = _days()[0]
    assert first == {
        "start": _midnight(12, 1).isoformat(),
        "end": _midnight(12, 2).isoformat(),
        "value": 9.876,
        "bands": {"F1": 3.21, "F2": 2.345, "F3": 4.321},
    }


def test_parse_skips_bad_values_and_needs_dates():
    node = {
        "startAt": "2026-12-01T00:00:00+01:00",
        "endAt": "2026-12-02T00:00:00+01:00",
        "metaData": {
            "statistics": [
                {"label": "f1", "value": "1.5"},
                {"label": "F2", "value": None},
                {"label": None, "value": "2"},
                {"label": "F3", "value": "n/a"},
            ]
        },
    }
    assert parse_daily_measurement(node)["bands"] == {"F1": 1.5}
    assert parse_daily_measurement({"startAt": None, "endAt": None}) is None


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------


def test_band_days_books_each_day_at_local_midnight():
    assert band_days(_days(), "F1", now=NOW) == {
        _midnight(12, 1): pytest.approx(3.21),
        _midnight(12, 2): pytest.approx(5.0),
    }


def test_band_days_skips_unfinished_days_and_clamps_negatives():
    days = _days()
    days[0]["bands"]["F2"] = -1.0
    still_running = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    assert band_days(days, "F2", now=still_running) == {_midnight(12, 1): 0.0}


def test_band_days_since_and_missing_band():
    assert band_days(_days(), "F3", since=_midnight(12, 2), now=NOW) == {
        _midnight(12, 2): pytest.approx(4.5)
    }
    assert band_days(_days(), "F4", now=NOW) == {}


def test_band_rows_continue_from_cursor():
    rows, cursor = hourly_rows(
        band_days(_days(), "F1", now=NOW), Cursor(_midnight(12, 1), 100.0)
    )
    assert rows == [{"start": _midnight(12, 2), "sum": 105.0}]
    assert cursor == Cursor(_midnight(12, 2), 105.0)


# ---------------------------------------------------------------------------
# Importer
# ---------------------------------------------------------------------------


@pytest.fixture
def recorder():
    state = SimpleNamespace(added={})
    instance = MagicMock()
    instance.async_add_executor_job = AsyncMock(return_value={})
    with (
        patch.object(stats_mod, "get_instance", return_value=instance),
        patch.object(
            stats_mod,
            "async_add_external_statistics",
            side_effect=lambda hass, meta, rows: state.added.__setitem__(
                meta["statistic_id"], (meta, rows)
            ),
        ),
        patch.object(stats_mod.dt_util, "utcnow", return_value=NOW),
    ):
        yield state


def _hass():
    return SimpleNamespace(config=SimpleNamespace(currency="EUR"))


def _account(time_of_use=True, f3=0.08, valid_from="2026-12-02T00:00:00+01:00"):
    return {
        "electricity_daily_bands": _days(),
        "electricity_consumption_charge": 0.12,
        "electricity_consumption_charge_f2": 0.10,
        "electricity_consumption_charge_f3": f3,
        "current_electricity_product": {
            "isTimeOfUse": time_of_use,
            "validFrom": valid_from,
        },
    }


async def test_time_of_use_imports_band_consumption_and_cost(recorder):
    await StatisticsImporter(_hass()).async_import_account("A-1", _account())

    prefix = "octopus_energy_it:a_1_electricity_"
    meta, rows = recorder.added[prefix + "consumption_f1"]
    assert meta["unit_of_measurement"] == "kWh"
    assert meta["unit_class"] == "energy"
    assert meta["name"] == "Octopus A-1 electricity consumption F1"
    assert [row["sum"] for row in rows] == [3.21, 8.21]
    assert rows[0]["start"] == _midnight(12, 1)

    # The cost starts with the current tariff (2 December), at the band price.
    meta, rows = recorder.added[prefix + "cost_f3"]
    assert meta["unit_of_measurement"] == "EUR"
    assert meta["unit_class"] is None
    assert rows == [{"start": _midnight(12, 2), "sum": pytest.approx(0.36)}]
    meta, rows = recorder.added[prefix + "cost_f1"]
    assert rows[0]["sum"] == pytest.approx(0.6)


async def test_two_band_tariff_prices_f3_at_f23(recorder):
    await StatisticsImporter(_hass()).async_import_account(
        "A-1", _account(f3=None, valid_from=None)
    )
    _meta, rows = recorder.added["octopus_energy_it:a_1_electricity_cost_f3"]
    assert [row["sum"] for row in rows] == pytest.approx([0.4321, 0.8821])


async def test_single_rate_imports_band_consumption_without_band_cost(recorder):
    await StatisticsImporter(_hass()).async_import_account(
        "A-1", _account(time_of_use=False)
    )
    assert sorted(recorder.added) == [
        f"octopus_energy_it:a_1_electricity_consumption_f{n}" for n in (1, 2, 3)
    ]


async def test_second_import_writes_nothing_new(recorder):
    importer = StatisticsImporter(_hass())
    await importer.async_import_account("A-1", _account())
    recorder.added.clear()
    await importer.async_import_account("A-1", _account())
    assert recorder.added == {}


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------


def _api():
    api = OctopusEnergyIT("a@example.com", "pw")
    api._token_manager.set_token("tok", expiry=4102444800)
    return api


def _page(nodes, has_previous, cursor="c"):
    return {
        "data": {
            "property": {
                "measurements": {
                    "pageInfo": {
                        "hasPreviousPage": has_previous,
                        "startCursor": cursor,
                    },
                    "edges": [{"node": node} for node in nodes],
                }
            }
        }
    }


def _node(day):
    return {
        "value": "1",
        "startAt": f"2026-11-{day:02d}T00:00:00+01:00",
        "endAt": f"2026-11-{day + 1:02d}T00:00:00+01:00",
        "metaData": {"statistics": [{"label": "F1", "value": "1"}]},
    }


async def test_first_fetch_backfills_history_in_pages_then_reads_recent_days():
    api = _api()
    execute = AsyncMock(
        side_effect=[
            _page([_node(3), _node(4)], True, "older"),
            _page([_node(1), _node(2)], False),
            _page([_node(4), _node(5)], True),
        ]
    )
    with patch.object(api, "_execute_graphql", new=execute):
        days = await api.fetch_electricity_daily_bands("prop-1", "POD1")
        assert [day["start"][:10] for day in days] == [
            "2026-10-31",
            "2026-11-01",
            "2026-11-02",
            "2026-11-03",
        ]
        first, second = (call.kwargs["variables"] for call in execute.await_args_list)
        assert first["last"] == client_mod.DAILY_MEASUREMENTS_PAGE
        assert first["before"] is None
        assert second["before"] == "older"

        assert await api.fetch_electricity_daily_bands("prop-1", "POD1") == days
        assert execute.await_count == 2  # cached

        api._daily_measurements[("prop-1", "POD1")] = (
            0.0,
            api._daily_measurements[("prop-1", "POD1")][1],
        )
        days = await api.fetch_electricity_daily_bands("prop-1", "POD1")
    recent = execute.await_args_list[2].kwargs["variables"]
    assert recent["last"] == client_mod.DAILY_MEASUREMENTS_RECENT
    assert len(days) == 5  # merged, no duplicates
    assert execute.await_count == 3


async def test_backfill_stops_at_page_cap():
    api = _api()
    execute = AsyncMock(return_value=_page([_node(1)], True))
    with patch.object(api, "_execute_graphql", new=execute):
        await api.fetch_electricity_daily_bands("prop-1", "POD1")
    assert execute.await_count == client_mod.DAILY_MEASUREMENTS_MAX_PAGES


async def test_error_is_cached_and_history_retried_later():
    api = _api()
    error = {"errors": [{"extensions": {"errorCode": "KT-CT-4710"}}], "data": None}
    execute = AsyncMock(return_value=error)
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_electricity_daily_bands("prop-1", "POD1") == []
        assert await api.fetch_electricity_daily_bands("prop-1", "POD1") == []
    assert execute.await_count == 1  # not asked again on every poll
    assert ("prop-1", "POD1") not in api._daily_backfilled
