"""Tests for the API-budget measures: reading cache and dispatch fallback."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from custom_components.octopus_energy_it import octopus_energy_it as client_mod
from custom_components.octopus_energy_it.cache import TimedCache
from custom_components.octopus_energy_it.octopus_energy_it import OctopusEnergyIT

READINGS = [{"readAt": "2026-11-05T00:00:00+01:00", "value": 10.0}]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _api():
    api = OctopusEnergyIT("a@example.com", "pw")
    api._token_manager.set_token("tok", expiry=4102444800)
    return api


async def test_electricity_readings_are_cached():
    api = _api()
    fetch = AsyncMock(return_value=READINGS)
    with patch.object(api, "_fetch_electricity_measurements", new=fetch):
        assert await api.fetch_electricity_measurements("p", "pod", last=10) == READINGS
        assert await api.fetch_electricity_measurements("p", "pod", last=10) == READINGS
        fetch.assert_awaited_once()

        # A different window is a different request.
        await api.fetch_electricity_measurements("p", "pod", last=2)
        assert fetch.await_count == 2


async def test_cache_expires():
    api = _api()
    fetch = AsyncMock(return_value=READINGS)
    with patch.object(api, "_fetch_electricity_measurements", new=fetch):
        await api.fetch_electricity_measurements("p", "pod", last=10)
        api._readings_cache.expire(("electricity", "p", "pod", None, None, None, 10))
        await api.fetch_electricity_measurements("p", "pod", last=10)
    assert fetch.await_count == 2


async def test_a_supply_without_readings_is_not_asked_at_every_poll():
    """#74: an empty answer was never cached, so it was asked every 30 seconds."""
    api = _api()
    fetch = AsyncMock(return_value=[])
    with patch.object(api, "_fetch_gas_meter_readings", new=fetch):
        assert await api.fetch_gas_meter_readings("A-1", "pdr", first=5) == []
        assert await api.fetch_gas_meter_readings("A-1", "pdr", first=5) == []
        fetch.assert_awaited_once()

        api._readings_cache.expire(("gas", "A-1", "pdr", None, None, 5, None))
        fetch.return_value = READINGS
        assert await api.fetch_gas_meter_readings("A-1", "pdr", first=5) == READINGS


async def test_failed_readings_are_asked_again_after_a_pause():
    """#74: while Kraken answered with errors, every poll repeated the request."""
    api = _api()
    clock = _Clock()
    api._readings_cache = TimedCache(client_mod.READINGS_REFRESH, clock=clock)
    execute = AsyncMock(return_value={"errors": [{"message": "boom"}]})
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_electricity_measurements("p", "pod", last=10) == []
        assert await api.fetch_gas_meter_readings("A-1", "pdr", first=5) == []
        assert await api.fetch_electricity_measurements("p", "pod", last=10) == []
        assert await api.fetch_gas_meter_readings("A-1", "pdr", first=5) == []
        assert execute.await_count == 2

        clock.now += client_mod.RETRY_AFTER_FAILURE
        await api.fetch_electricity_measurements("p", "pod", last=10)
        assert execute.await_count == 3


async def test_failed_readings_keep_the_ones_already_read():
    """A failed refresh gave an empty list although older readings were known."""
    api = _api()
    key = ("electricity", "p", "pod", None, None, None, 10)
    api._readings_cache.store(key, READINGS)
    api._readings_cache.expire(key)
    execute = AsyncMock(return_value={"errors": [{"message": "boom"}]})
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_electricity_measurements("p", "pod", last=10) == READINGS
        assert await api.fetch_electricity_measurements("p", "pod", last=10) == READINGS
    execute.assert_awaited_once()


async def test_a_null_field_without_errors_is_a_failure_not_an_empty_supply():
    """An answer with a null field replaced the known readings for 30 minutes."""
    api = _api()
    for key in (
        ("electricity", "p", "pod", None, None, None, 10),
        ("gas", "A-1", "pdr", None, None, 5, None),
    ):
        api._readings_cache.store(key, READINGS)
        api._readings_cache.expire(key)
    execute = AsyncMock(
        side_effect=[
            {"data": {"property": None}},
            {"data": {"gasMeterReadings": None}},
        ]
    )
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_electricity_measurements("p", "pod", last=10) == READINGS
        assert await api.fetch_gas_meter_readings("A-1", "pdr", first=5) == READINGS


async def test_an_accepted_gas_reading_makes_the_readings_due():
    """The refresh after a self-reading must not get the cached readings."""
    api = _api()
    key = ("gas", "A-1", "pdr", None, None, 5, None)
    api._readings_cache.store(key, [])
    answer = {"data": {"submitGasSelfReading": {"submitted": True}}}
    with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=answer)):
        await api.submit_gas_self_reading("pdr", 120)
    assert api._readings_cache.due(key)


async def test_a_partly_read_first_daily_history_gives_no_days():
    """Part of a history made the statistics skip the rest, then flipped to empty."""
    api = _api()
    page = {
        "data": {
            "property": {
                "measurements": {
                    "edges": [
                        {
                            "node": {
                                "startAt": "2026-11-02T00:00:00+01:00",
                                "value": "1",
                                "metaData": {"statistics": []},
                            }
                        }
                    ],
                    "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                }
            }
        }
    }
    execute = AsyncMock(side_effect=[page, {"errors": [{"message": "boom"}]}])
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_electricity_daily("prop-1", "pod") == []
        assert await api.fetch_electricity_daily("prop-1", "pod") == []
    assert execute.await_count == 2


async def test_failed_first_bills_are_asked_again_after_a_pause():
    """#74: ``keep_for`` did nothing for bills that were never read."""
    api = _api()
    clock = _Clock()
    api._bills = TimedCache(client_mod.BILLS_REFRESH, clock=clock)
    execute = AsyncMock(return_value={"errors": [{"message": "boom"}]})
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_bills("A-1") is None
        assert await api.fetch_bills("A-1") is None
        execute.assert_awaited_once()

        clock.now += client_mod.RETRY_AFTER_FAILURE
        await api.fetch_bills("A-1")
        assert execute.await_count == 2


async def test_failed_first_charging_sessions_are_asked_again_after_a_pause():
    """#74: a device whose sessions could not be read was asked at every poll."""
    api = _api()
    clock = _Clock()
    api._charging_sessions = TimedCache(
        client_mod.CHARGING_SESSION_REFRESH, clock=clock
    )
    execute = AsyncMock(return_value={"errors": [{"message": "boom"}]})
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_charging_sessions("A-1", "dev-1") == []
        assert await api.fetch_charging_sessions("A-1", "dev-1") == []
        execute.assert_awaited_once()

        clock.now += client_mod.RETRY_AFTER_FAILURE
        await api.fetch_charging_sessions("A-1", "dev-1")
        assert execute.await_count == 2
    # The history is still to read: the failure must not count as a backfill.
    assert "dev-1" not in api._sessions_backfilled


async def test_failed_daily_history_is_asked_again_after_a_pause():
    """#74: a failed first history (up to 10 pages) was read again every poll."""
    api = _api()
    clock = _Clock()
    api._daily = TimedCache(client_mod.READINGS_REFRESH, clock=clock)
    execute = AsyncMock(return_value={"errors": [{"message": "boom"}]})
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_electricity_daily("prop-1", "pod") == []
        assert await api.fetch_electricity_daily("prop-1", "pod") == []
        execute.assert_awaited_once()

        clock.now += client_mod.RETRY_AFTER_FAILURE
        await api.fetch_electricity_daily("prop-1", "pod")
        assert execute.await_count == 2
    # Still the whole history, not only the recent days.
    assert execute.await_args_list[1].kwargs["variables"]["startOn"] is None


async def test_answer_without_data_keeps_the_last_dispatch_plan():
    api = _api()
    plan = [{"start": "2026-11-06T18:30:00+00:00", "end": "2026-11-07T03:00:00+00:00"}]
    execute = AsyncMock(
        side_effect=[{"data": {"flexPlannedDispatches": plan}}, {"data": None}]
    )
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_flex_planned_dispatches("dev") == plan
        assert await api.fetch_flex_planned_dispatches("dev") == plan
    assert api._last_dispatches["dev"] == plan


async def test_rate_limited_dispatches_keep_the_last_plan():
    api = _api()
    plan = [{"start": "2026-11-06T18:30:00+00:00", "end": "2026-11-07T03:00:00+00:00"}]
    rate_limited = {
        "errors": [
            {"message": "Too many requests.", "extensions": {"errorCode": "KT-CT-1199"}}
        ]
    }
    execute = AsyncMock(
        side_effect=[{"data": {"flexPlannedDispatches": plan}}, rate_limited]
    )
    with patch.object(api, "_execute_graphql", new=execute):
        assert await api.fetch_flex_planned_dispatches("dev") == plan
        assert await api.fetch_flex_planned_dispatches("dev") == plan


async def test_dispatch_error_without_history_returns_none():
    api = _api()
    with patch.object(
        api,
        "_execute_graphql",
        new=AsyncMock(return_value={"errors": [{"message": "x"}]}),
    ):
        assert await api.fetch_flex_planned_dispatches("dev") is None


def test_unused_completed_dispatches_are_not_requested():
    assert "completedDispatches" not in client_mod.COMPREHENSIVE_QUERY


# ---------------------------------------------------------------------------
# Two-speed polling
# ---------------------------------------------------------------------------

ACCOUNT = {"id": "1", "ledgers": [], "properties": []}
DEVICE = {
    "id": "dev",
    "deviceType": "ELECTRIC_VEHICLES",
    "status": {"currentState": "SMART_CONTROL_CAPABLE"},
}


def _full(account=ACCOUNT, devices=(DEVICE,)):
    return {"data": {"account": dict(account), "devices": list(devices)}}


def _devices(devices=(DEVICE,)):
    return {"data": {"devices": list(devices)}}


async def _fetch(api, responses):
    execute = AsyncMock(side_effect=responses)
    with (
        patch.object(api, "_execute_graphql", new=execute),
        patch.object(
            api, "fetch_flex_planned_dispatches", new=AsyncMock(return_value=[])
        ),
        patch.object(api, "_attach_charging_sessions", new=AsyncMock()),
    ):
        result = await api.fetch_all_data("A-1")
    return result, execute


async def test_first_poll_runs_the_full_query_then_devices_only():
    api = _api()
    first, execute = await _fetch(api, [_full()])
    assert execute.await_args.args[0] == client_mod.COMPREHENSIVE_QUERY

    second, execute = await _fetch(api, [_devices()])
    assert execute.await_args.args[0] == client_mod.DEVICES_QUERY
    assert second["account"] == first["account"]
    assert second["devices"] == [DEVICE]


async def test_full_query_again_after_account_refresh_interval():
    api = _api()
    await _fetch(api, [_full()])
    api._account_cache.expire("A-1")

    _result, execute = await _fetch(api, [_full()])
    assert execute.await_args.args[0] == client_mod.COMPREHENSIVE_QUERY


async def test_failed_full_query_reuses_cached_account():
    api = _api()
    first, _ = await _fetch(api, [_full()])
    api._account_cache.expire("A-1")

    result, _ = await _fetch(api, [{"data": {"account": None, "devices": [DEVICE]}}])
    assert result["account"] == first["account"]


@pytest.mark.parametrize(
    "failure",
    [None, {"data": None, "errors": [{"message": "boom"}]}, RuntimeError("x")],
    ids=["no answer", "errors without data", "exception"],
)
async def test_failed_query_keeps_the_last_known_account_for_a_while(failure):
    """#55: one failed poll made every entity unavailable for that cycle."""
    api = _api()
    first, _ = await _fetch(api, [_full()])
    plan = [{"start": "2026-11-06T18:30:00+00:00"}]
    api._last_dispatches[DEVICE["id"]] = plan

    result, _ = await _fetch(api, [failure])

    assert result["account"] == first["account"]
    assert result["devices"] == [DEVICE]
    assert result["dispatches"] == {DEVICE["id"]: plan}


async def test_failed_query_is_a_failure_after_the_grace_time():
    """An outage must show: the last known data is not served for ever."""
    api = _api()
    await _fetch(api, [_full()])
    api._account_answered_at["A-1"] -= client_mod.ACCOUNT_OUTAGE_GRACE + 1

    result, _ = await _fetch(api, [None])

    assert result is None


async def test_an_answer_that_cannot_be_read_does_not_renew_the_grace_time():
    api = _api()
    await _fetch(api, [_full()])
    api._account_answered_at["A-1"] -= client_mod.ACCOUNT_OUTAGE_GRACE - 1

    kept, _ = await _fetch(api, [{"data": ["not", "an", "object"]}])
    assert kept is not None
    api._account_answered_at["A-1"] -= 2

    result, _ = await _fetch(api, [{"data": ["not", "an", "object"]}])
    assert result is None


async def test_failed_query_is_a_failure_without_known_data_or_credentials():
    api = _api()
    result, _ = await _fetch(api, [None])
    assert result is None

    await _fetch(api, [_full()])
    api.auth_failed = True
    result, _ = await _fetch(api, [None])
    assert result is None


def test_devices_query_is_the_devices_block_of_the_full_query():
    assert client_mod.DEVICES_QUERY.strip().startswith("query DevicesQuery(")
    assert "account(accountNumber" not in client_mod.DEVICES_QUERY
    assert "devices(accountNumber: $accountNumber)" in client_mod.DEVICES_QUERY


async def test_dispatches_are_throttled_per_device():
    api = _api()
    execute = AsyncMock(return_value={"data": {"flexPlannedDispatches": []}})
    with patch.object(api, "_execute_graphql", new=execute):
        await api.fetch_flex_planned_dispatches("dev", min_interval=30)
        await api.fetch_flex_planned_dispatches("dev", min_interval=30)
        assert execute.await_count == 1

        api._dispatches_requested_at["dev"] -= 31
        await api.fetch_flex_planned_dispatches("dev", min_interval=30)
        assert execute.await_count == 2


def test_dispatch_budget_stays_below_kraken_limit():
    # min_interval = 60 * devices / 4 s keeps the total at <= 4 requests a minute.
    for devices in range(1, 6):
        interval = 60 * devices / client_mod.DISPATCH_REQUESTS_PER_MINUTE
        assert devices * 60 / interval < 5  # Kraken limit: 5 requests a minute
