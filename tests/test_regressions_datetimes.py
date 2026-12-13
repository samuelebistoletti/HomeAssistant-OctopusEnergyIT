"""Regression tests for timestamps Home Assistant cannot parse.

``dt_util.parse_datetime`` returns None for a string it cannot parse and
``dt_util.as_utc(None)`` raises AttributeError. The test stubs used to accept
None, so these paths were never exercised as Home Assistant behaves.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.util import dt as dt_util
import pytest

from custom_components.octopus_energy_it.data_processor import (
    ELECTRICITY,
    GAS,
    process_api_data,
)
from custom_components.octopus_energy_it.octopus_energy_it import _parse_day

from .test_daily_consumption import POD, _api, _node, _page
from .test_data_processor import (
    ACCOUNT,
    _agreement,
    _electricity_point,
    _gas_point,
    _minimal_account_data,
)

_NOW = datetime(2026, 3, 18, 12, 0, tzinfo=UTC)


def test_dt_stubs_behave_like_home_assistant():
    """The stubs raise where Home Assistant raises."""
    assert dt_util.parse_datetime("not-a-date") is None
    with pytest.raises(TypeError):
        dt_util.parse_datetime(None)
    with pytest.raises(AttributeError):
        dt_util.as_utc(None)
    # A naive datetime is local time (Europe/Rome in the tests), not UTC.
    assert dt_util.as_utc(datetime(2026, 1, 1, 12)) == datetime(
        2026, 1, 1, 11, tzinfo=UTC
    )


@pytest.mark.parametrize(
    ("commodity", "key"), [(ELECTRICITY, "products"), (GAS, "gas_products")]
)
def test_unparseable_contract_end_does_not_break_the_account(commodity, key):
    """Bug: a product whose validTo is not a timestamp raised AttributeError.

    The error left ``process_api_data`` and the whole account had no data.
    """
    agreement = _agreement("FLEX", _NOW - timedelta(days=5))
    agreement["validTo"] = "not-a-date"
    points = {
        ELECTRICITY: {"electricity_supply_points": [_electricity_point(agreement)]},
        GAS: {"gas_supply_points": [_gas_point(agreement)]},
    }
    result = process_api_data(_minimal_account_data(**points[commodity]), ACCOUNT, _NOW)
    assert result["account_number"] == ACCOUNT
    assert [product["validTo"] for product in result[key]] == ["not-a-date"]
    assert result[f"current_{commodity}_product"]["code"] == "FLEX"
    assert result[f"{commodity}_contract_days_until_expiry"] is None


def test_unparseable_day_sorts_first():
    """Bug: ``_parse_day`` raised AttributeError on a start it could not parse."""
    assert _parse_day("not-a-date") == datetime.min.replace(tzinfo=UTC)
    assert _parse_day("") == datetime.min.replace(tzinfo=UTC)
    assert _parse_day("2026-11-01T00:00:00+01:00") == datetime(
        2026, 10, 31, 23, tzinfo=UTC
    )


async def test_daily_consumption_survives_an_unparseable_day():
    """Bug: one day with a bad ``startAt`` lost the whole daily history."""
    api = _api()
    bad = dict(_node(2, 1, 1, 1), startAt="not-a-date")
    with patch.object(
        api,
        "_execute_graphql",
        new=AsyncMock(return_value=_page([bad, _node(1, 1, 1, 1)])),
    ):
        days = await api.fetch_electricity_daily("prop-1", POD)
    assert [d["start"][:10] for d in days] == ["not-a-date", "2026-11-01"]
