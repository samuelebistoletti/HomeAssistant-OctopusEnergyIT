"""Daily electricity consumption per time band (issue #41)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from custom_components.octopus_energy_it import octopus_energy_it as client_mod
from custom_components.octopus_energy_it.octopus_energy_it import OctopusEnergyIT

POD = "IT001E00000000"


def _api() -> OctopusEnergyIT:
    api = OctopusEnergyIT("a@example.com", "pw")
    api._token_manager.set_token("tok", expiry=4102444800)
    return api


def _node(day, f1, f2, f3):
    return {
        "value": str(f1 + f2 + f3),
        "startAt": f"2026-11-{day:02d}T00:00:00+01:00",
        "endAt": f"2026-11-{day + 1:02d}T00:00:00+01:00",
        "metaData": {
            "statistics": [
                {"label": "F3", "value": str(f3)},
                {"label": "F1", "value": str(f1)},
                {"label": "F2", "value": "0E-18" if f2 == 0 else str(f2)},
            ]
        },
    }


def _page(nodes, cursor=None):
    return {
        "data": {
            "property": {
                "measurements": {
                    "pageInfo": {
                        "hasNextPage": cursor is not None,
                        "endCursor": cursor,
                    },
                    "edges": [{"node": node} for node in nodes],
                }
            }
        }
    }


class TestFetchElectricityDaily:
    async def test_reads_the_whole_history_then_caches(self):
        api = _api()
        execute = AsyncMock(
            side_effect=[_page([_node(2, 1, 0, 2)], "c1"), _page([_node(1, 3, 1, 1)])]
        )
        with patch.object(api, "_execute_graphql", new=execute):
            days = await api.fetch_electricity_daily("prop-1", POD)
            assert await api.fetch_electricity_daily("prop-1", POD) == days
        assert execute.await_count == 2
        first = execute.await_args_list[0].kwargs["variables"]
        assert first["startOn"] is None
        assert first["first"] == client_mod.DAILY_PAGE
        assert execute.await_args_list[1].kwargs["variables"]["after"] == "c1"
        # Sorted by day, bands parsed, zero written as 0E-18 read as 0.
        assert [d["start"][:10] for d in days] == ["2026-11-01", "2026-11-02"]
        assert days[1]["bands"] == {"F1": 1.0, "F2": 0.0, "F3": 2.0}
        assert days[0]["total"] == 5.0

    async def test_later_refreshes_read_recent_days_and_merge(self):
        api = _api()
        corrected = _node(2, 1, 1, 2)
        execute = AsyncMock(
            side_effect=[
                _page([_node(1, 3, 1, 1), _node(2, 1, 0, 2)]),
                _page([corrected, _node(3, 2, 2, 2)]),
            ]
        )
        with patch.object(api, "_execute_graphql", new=execute):
            await api.fetch_electricity_daily("prop-1", POD)
            api._daily.expire(POD)
            days = await api.fetch_electricity_daily("prop-1", POD)
        assert execute.await_args_list[1].kwargs["variables"]["startOn"] is not None
        assert [d["bands"]["F2"] for d in days] == [1.0, 1.0, 2.0]

    async def test_failed_history_is_retried(self):
        api = _api()
        execute = AsyncMock(
            side_effect=[{"errors": [{"message": "boom"}]}, _page([_node(1, 1, 1, 1)])]
        )
        with patch.object(api, "_execute_graphql", new=execute):
            assert await api.fetch_electricity_daily("prop-1", POD) == []
            api._daily.expire(POD)  # the pause after a failure is over
            days = await api.fetch_electricity_daily("prop-1", POD)
        assert len(days) == 1
        assert execute.await_args_list[1].kwargs["variables"]["startOn"] is None

    async def test_an_empty_history_is_read_whole_again(self):
        """Else only the last 14 days were read, and the rest was left out."""
        api = _api()
        execute = AsyncMock(side_effect=[_page([]), _page([_node(1, 1, 1, 1)])])
        with patch.object(api, "_execute_graphql", new=execute):
            assert await api.fetch_electricity_daily("prop-1", POD) == []
            assert await api.fetch_electricity_daily("prop-1", POD) == []
            assert execute.await_count == 1  # not asked at every poll
            api._daily.expire(POD)
            assert len(await api.fetch_electricity_daily("prop-1", POD)) == 1
        assert execute.await_args_list[1].kwargs["variables"]["startOn"] is None

    async def test_malformed_day_is_skipped(self):
        api = _api()
        bad = {"value": "x", "startAt": "2026-11-05T00:00:00+01:00"}
        with patch.object(
            api,
            "_execute_graphql",
            new=AsyncMock(return_value=_page([bad, _node(1, 1, 1, 1)])),
        ):
            days = await api.fetch_electricity_daily("prop-1", POD)
        assert [d["start"][:10] for d in days] == ["2026-11-01"]
