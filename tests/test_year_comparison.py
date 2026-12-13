"""Year-over-year comparison of the billed months (issue #44)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.octopus_energy_it import statistics as stats_mod
from custom_components.octopus_energy_it.bills import (
    LAST_12_MONTHS,
    YEAR_TO_DATE,
    period_comparison,
    previous_year_months,
)
from custom_components.octopus_energy_it.sensor import OctopusBilledPeriodSensor
from custom_components.octopus_energy_it.statistics import StatisticsImporter

TODAY = date(2026, 12, 13)
ACCOUNT = "A-1B2C3D4E"


def _row(month, cost, consumption, energy=None):
    return {
        "month": month,
        "cost": cost,
        "consumption": consumption,
        "unit": "kWh",
        "energy_cost": energy if energy is not None else cost * 0.8,
    }


# Contract started in March 2025; every month of 2025 and 2026 billed until
# November 2026, except May 2026 (not billed yet).
MONTHLY = [_row(f"2025-{m:02d}-01", 100.0, 400.0) for m in range(3, 13)] + [
    _row(f"2026-{m:02d}-01", 120.0, 400.0) for m in range(1, 12) if m != 5
]


class TestPeriodComparison:
    def test_year_to_date_compares_months_billed_in_both_years(self):
        result = period_comparison(MONTHLY, YEAR_TO_DATE, TODAY)
        assert result["months"] == 10  # Jan-Nov 2026 without May
        assert result["cost"] == 1200.0
        assert result["period_start"] == "2026-01-01"
        assert result["period_end"] == "2026-11-01"
        # Only Mar-Nov 2026 (May excluded) have a 2025 counterpart.
        assert result["compared_months"] == 8
        assert result["compared_cost"] == 960.0
        assert result["compared_consumption"] == 3200.0
        assert result["compared_unit_price"] == pytest.approx(0.24)
        assert result["previous_cost"] == 800.0
        assert result["cost_change_pct"] == 20.0
        assert result["consumption_change_pct"] == 0.0
        assert result["unit_price"] == pytest.approx(0.24)
        assert result["previous_unit_price"] == pytest.approx(0.2)
        assert result["unit"] == "kWh"

    def test_last_12_months_ends_with_the_latest_billed_month(self):
        result = period_comparison(MONTHLY, LAST_12_MONTHS, TODAY)
        assert result["period_start"] == "2025-12-01"
        assert result["period_end"] == "2026-11-01"
        assert result["months"] == 11  # Dec 2025 + Jan-Nov 2026 minus May
        assert result["compared_months"] == 8  # Mar-Nov 2026 minus May

    def test_nothing_billed_this_year(self):
        assert period_comparison(MONTHLY, YEAR_TO_DATE, date(2027, 1, 10)) is None
        assert period_comparison([], LAST_12_MONTHS, TODAY) is None

    def test_no_previous_year(self):
        result = period_comparison(MONTHLY[:3], LAST_12_MONTHS, TODAY)
        assert result["compared_months"] == 0
        assert result["previous_cost"] is None
        assert result["compared_cost"] is None
        assert result["cost_change_pct"] is None

    def test_previous_year_months_stop_at_the_current_month(self):
        shifted = previous_year_months(MONTHLY, TODAY)
        months = [row["month"] for row in shifted]
        assert months[0] == "2026-03-01"
        assert months[-1] == "2026-12-01"  # December 2025 shown in December 2026
        assert all(m <= "2026-12-01" for m in months)


def _coordinator(monthly):
    coordinator = MagicMock()
    coordinator.data = {ACCOUNT: {"bills": {"electricity": {"monthly": monthly}}}}
    coordinator.last_update_success = True
    return coordinator


class TestBilledPeriodSensor:
    def test_year_to_date_sensor(self):
        with patch(
            "custom_components.octopus_energy_it.sensor.dt_util.now",
            return_value=SimpleNamespace(date=lambda: TODAY),
        ):
            sensor = OctopusBilledPeriodSensor(
                ACCOUNT, _coordinator(MONTHLY), "electricity", YEAR_TO_DATE
            )
            assert sensor.native_value == 1200.0
            attributes = sensor.extra_state_attributes
        assert attributes["cost_change_pct"] == 20.0
        assert "cost" not in attributes
        assert sensor._attr_translation_key == "electricity_cost_year_to_date"
        assert (
            sensor._attr_unique_id == f"octopus_{ACCOUNT}_electricity_cost_year_to_date"
        )

    def test_year_to_date_is_zero_before_the_first_bill_of_the_year(self):
        with patch(
            "custom_components.octopus_energy_it.sensor.dt_util.now",
            return_value=SimpleNamespace(date=lambda: date(2027, 1, 5)),
        ):
            ytd = OctopusBilledPeriodSensor(
                ACCOUNT, _coordinator(MONTHLY), "electricity", YEAR_TO_DATE
            )
            assert ytd.native_value == 0.0
            assert ytd.extra_state_attributes == {}
            last12 = OctopusBilledPeriodSensor(
                ACCOUNT, _coordinator([]), "electricity", LAST_12_MONTHS
            )
            assert last12.native_value is None


async def test_previous_year_statistics():
    state = SimpleNamespace(added=[])
    instance = MagicMock()
    instance.async_add_executor_job = AsyncMock(return_value={})
    hass = SimpleNamespace(config=SimpleNamespace(currency="EUR"))
    with (
        patch.object(stats_mod, "get_instance", return_value=instance),
        patch.object(
            stats_mod,
            "async_add_external_statistics",
            side_effect=lambda _h, meta, rows: state.added.append((meta, rows)),
        ),
        patch.object(
            stats_mod.dt_util,
            "now",
            return_value=SimpleNamespace(date=lambda: TODAY),
        ),
    ):
        StatisticsImporter(hass).async_import_bills(
            "A-1", {"electricity": {"monthly": MONTHLY}}
        )
    written = {meta["statistic_id"]: rows for meta, rows in state.added}
    previous = written["octopus_energy_it:a_1_electricity_billed_cost_previous_year"]
    assert len(previous) == 10  # Mar-Dec 2025 moved to Mar-Dec 2026
    assert previous[-1]["state"] == 100.0
    assert (
        "octopus_energy_it:a_1_electricity_billed_consumption_previous_year" in written
    )
