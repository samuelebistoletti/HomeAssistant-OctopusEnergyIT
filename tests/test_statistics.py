"""Tests for the external statistics import (issues #19 and #21)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.octopus_energy_it import statistics as stats_mod
from custom_components.octopus_energy_it.memory import EntryMemory
from custom_components.octopus_energy_it.statistics import (
    Cursor,
    StatisticsImporter,
    band_prices,
    daily_band_amounts,
    daily_costs,
    hourly_rows,
    period_rows,
    readings_to_points,
    rewritten_rows,
    session_hours,
    statistic_id,
)

ROME = ZoneInfo("Europe/Rome")


def _local_midnight(year, month, day):
    return datetime(year, month, day, tzinfo=ROME).astimezone(UTC)


def _points(*values, start_day=1, month=11):
    """Daily midnight snapshots: values[i] read at local midnight of day start+i."""
    return [
        (_local_midnight(2026, month, start_day + i), value)
        for i, value in enumerate(values)
    ]


class TestStatisticId:
    def test_sanitises_account_number(self):
        assert (
            statistic_id("A-1234ABCD", "gas_consumption")
            == "octopus_energy_it:a_1234abcd_gas_consumption"
        )


class TestPeriodRows:
    def test_consumption_is_booked_on_the_day_it_was_used(self):
        rows, cursor = period_rows(_points(100.0, 110.0, 125.0), Cursor())

        assert [row["start"] for row in rows] == [
            _local_midnight(2026, 11, 1),
            _local_midnight(2026, 11, 2),
        ]
        assert [row["sum"] for row in rows] == [10.0, 25.0]
        assert [row["state"] for row in rows] == [110.0, 125.0]
        assert cursor == Cursor(
            _local_midnight(2026, 11, 2), 25.0, 125.0, _local_midnight(2026, 11, 3)
        )

    def test_continues_after_cursor_without_rewriting_old_days(self):
        cursor = Cursor(_local_midnight(2026, 11, 1), 500.0)
        rows, new_cursor = period_rows(_points(100.0, 110.0, 125.0), cursor)

        assert [row["start"] for row in rows] == [_local_midnight(2026, 11, 2)]
        assert rows[0]["sum"] == 515.0
        assert new_cursor.sum == 515.0

    def test_nothing_new_returns_same_cursor(self):
        cursor = Cursor(_local_midnight(2026, 11, 2), 25.0)
        rows, new_cursor = period_rows(_points(100.0, 110.0, 125.0), cursor)

        assert rows == []
        assert new_cursor == cursor

    def test_register_going_backwards_counts_as_zero(self):
        rows, _ = period_rows(_points(100.0, 5.0, 8.0), Cursor())

        assert [row["sum"] for row in rows] == [0.0, 3.0]

    def test_unsorted_input_is_sorted(self):
        points = _points(100.0, 110.0, 125.0)
        rows, _ = period_rows(list(reversed(points)), Cursor())

        assert [row["sum"] for row in rows] == [10.0, 25.0]

    def test_multiplier_converts_to_cost_and_state_is_the_total(self):
        rows, _ = period_rows(_points(100.0, 110.0), Cursor(), multiplier=0.25)

        assert rows[0]["sum"] == 2.5
        assert rows[0]["state"] == 2.5

    def test_two_readings_on_one_day_make_one_row(self):
        points = [
            (_local_midnight(2026, 11, 1), 100.0),
            (datetime(2026, 11, 1, 12, tzinfo=ROME).astimezone(UTC), 104.0),
            (_local_midnight(2026, 11, 2), 110.0),
        ]
        rows, _ = period_rows(points, Cursor())

        assert len(rows) == 1
        assert rows[0]["sum"] == 10.0

    def test_dst_change_keeps_local_midnight(self):
        # 25 Oct 2026: Italy leaves summer time; the day is 25 hours long.
        rows, _ = period_rows(_points(100.0, 110.0, start_day=25, month=10), Cursor())

        assert rows[0]["start"] == _local_midnight(2026, 10, 25)
        assert rows[0]["start"].astimezone(ROME).hour == 0


def _noon(day):
    return datetime(2026, 11, day, 12, tzinfo=ROME).astimezone(UTC)


class TestRegisterCursor:
    """#52: the series continue from the last reading used, not from a day."""

    def test_reading_pair_starting_on_the_cursor_day_is_not_lost(self):
        """Two readings on one day, seen in different polls, lost consumption.

        Poll 1 sees 00:00 and 12:00 of 1 Nov and books 4 kWh on 1 Nov. Poll 2
        also sees 00:00 of 2 Nov: the 12:00 -> 00:00 pair starts on 1 Nov,
        the cursor's day, and its 6 kWh were skipped for good.
        """
        first = [(_local_midnight(2026, 11, 1), 100.0), (_noon(1), 104.0)]
        _rows, cursor = period_rows(first, Cursor())
        assert cursor.sum == 4.0

        second = [*first, (_local_midnight(2026, 11, 2), 110.0)]
        rows, cursor = period_rows(second, cursor)

        # The last row of the series is written again with the whole day.
        assert rows == [
            {"start": _local_midnight(2026, 11, 1), "sum": 10.0, "state": 110.0}
        ]
        assert cursor.sum == pytest.approx(10.0)  # 110 - 100

    def test_the_same_pair_after_a_restart_is_found_by_the_register_value(self):
        cursor = Cursor(_local_midnight(2026, 11, 1), 4.0, 104.0)
        points = [
            (_local_midnight(2026, 11, 1), 100.0),
            (_noon(1), 104.0),
            (_local_midnight(2026, 11, 2), 110.0),
            (_local_midnight(2026, 11, 3), 115.0),
        ]

        rows, cursor = period_rows(points, cursor)

        assert [(row["start"], row["sum"]) for row in rows] == [
            (_local_midnight(2026, 11, 1), 10.0),
            (_local_midnight(2026, 11, 2), 15.0),
        ]
        assert cursor.value == 115.0

    def test_readings_already_used_are_not_booked_again(self):
        cursor = Cursor(_local_midnight(2026, 11, 2), 25.0, 125.0)

        rows, same = period_rows(_points(100.0, 110.0, 125.0), cursor)

        assert rows == []
        assert same == cursor

    def test_gap_after_a_restart_is_booked_on_the_day_after_the_last_row(self):
        """The window no longer holds the cursor's reading: 125 -> 160 was lost."""
        cursor = Cursor(_local_midnight(2026, 11, 2), 25.0, 125.0)

        rows, cursor = period_rows(_points(160.0, 170.0, start_day=6), cursor)

        assert [(row["start"], row["sum"], row["state"]) for row in rows] == [
            (_local_midnight(2026, 11, 3), 60.0, 160.0),
            (_local_midnight(2026, 11, 6), 70.0, 170.0),
        ]
        assert cursor == Cursor(
            _local_midnight(2026, 11, 6), 70.0, 170.0, _local_midnight(2026, 11, 7)
        )

    def test_gap_after_a_restart_with_the_next_reading_on_the_next_day(self):
        """Cursor row 1 Nov from the 12:00 reading; only 2 Nov 00:00 is left."""
        cursor = Cursor(_local_midnight(2026, 11, 1), 4.0, 104.0)

        rows, _cursor = period_rows(_points(110.0, 118.0, start_day=2), cursor)

        assert [(row["start"], row["sum"]) for row in rows] == [
            (_local_midnight(2026, 11, 2), 18.0)
        ]

    def test_a_single_new_reading_books_the_gap(self):
        cursor = Cursor(_local_midnight(2026, 11, 2), 25.0, 125.0)

        rows, cursor = period_rows(_points(160.0, start_day=6), cursor)

        assert [(row["start"], row["sum"]) for row in rows] == [
            (_local_midnight(2026, 11, 3), 60.0)
        ]
        assert cursor.value == 160.0

    def test_a_replaced_meter_books_nothing_for_the_gap(self):
        cursor = Cursor(_local_midnight(2026, 11, 2), 25.0, 9000.0)

        rows, cursor = period_rows(_points(3.0, 8.0, start_day=6), cursor)

        assert [row["sum"] for row in rows] == [25.0, 30.0]
        assert cursor.value == 8.0

    def test_a_cursor_without_a_register_value_continues_by_day(self):
        """A cost series after a restart: its state is the cost, not the register."""
        cursor = Cursor(_local_midnight(2026, 11, 2), 5.0)

        rows, cursor = period_rows(
            _points(160.0, 170.0, 190.0, start_day=2), cursor, multiplier=0.5
        )

        assert [(row["start"], row["sum"]) for row in rows] == [
            (_local_midnight(2026, 11, 3), 15.0)
        ]
        assert cursor.value == 190.0

    async def test_gap_between_polled_windows_is_not_lost(self, recorder):
        """Only the latest few readings are polled: after a pause 35 kWh were lost."""
        stat_id = "octopus_energy_it:a_1_electricity_consumption"
        importer = StatisticsImporter(_hass())
        await importer.async_import_account(
            "A-1", {"electricity_readings": _electricity(100.0, 110.0, 125.0)}
        )
        assert _last_sum(recorder, stat_id) == 25.0

        await importer.async_import_account(
            "A-1",
            {
                "electricity_readings": [
                    {"readAt": point.isoformat(), "value": value}
                    for point, value in _points(160.0, 170.0, start_day=6)
                ]
            },
        )

        assert _last_sum(recorder, stat_id) == pytest.approx(70.0)  # 170 - 100

    async def test_readings_of_another_register_do_not_book_the_difference(
        self, recorder
    ):
        """The series follows the register of the latest reading, which can change."""
        stat_id = "octopus_energy_it:a_1_electricity_consumption"
        importer = StatisticsImporter(_hass())

        def _readings(register, *values, start_day):
            return {
                "electricity_readings": [
                    {
                        "readAt": point.isoformat(),
                        "value": value,
                        "registerId": register,
                    }
                    for point, value in _points(*values, start_day=start_day)
                ]
            }

        await importer.async_import_account(
            "A-1", _readings("1", 100.0, 110.0, start_day=1)
        )
        await importer.async_import_account(
            "A-1", _readings("2", 9000.0, 9005.0, 9012.0, start_day=2)
        )

        assert _last_sum(recorder, stat_id) == pytest.approx(10.0 + 12.0)

    async def test_a_register_that_changed_while_home_assistant_was_off_is_seen(
        self, recorder
    ):
        """#75: the register id was only kept while running."""
        stat_id = "octopus_energy_it:a_1_electricity_consumption"
        memory = EntryMemory(None, "entry-1")

        def _readings(register, *values, start_day):
            return {
                "electricity_readings": [
                    {
                        "readAt": point.isoformat(),
                        "value": value,
                        "registerId": register,
                    }
                    for point, value in _points(*values, start_day=start_day)
                ]
            }

        await StatisticsImporter(_hass(), memory).async_import_account(
            "A-1", _readings("1", 100.0, 110.0, start_day=1)
        )
        assert memory.section("registers")[stat_id] == "1"
        # Restart: the cursor comes from the recorder, the register from disk.
        recorder.last = {
            stat_id: [
                {
                    "start": _local_midnight(2026, 11, 1).timestamp(),
                    "sum": 10.0,
                    "state": 110.0,
                }
            ]
        }
        restarted = StatisticsImporter(_hass(), memory)

        # 500 is a difference that MAX_DAILY would let through.
        await restarted.async_import_account(
            "A-1", _readings("2", 500.0, 505.0, start_day=3)
        )

        assert _last_sum(recorder, stat_id) == pytest.approx(10.0 + 5.0)
        assert memory.section("registers")[stat_id] == "2"

    async def test_a_series_older_than_the_memory_is_remembered_at_its_first_import(
        self, recorder
    ):
        """Else a change before the next row written was missed."""
        stat_id = "octopus_energy_it:a_1_electricity_consumption"
        memory = EntryMemory(None, "entry-1")
        last = {
            "start": _local_midnight(2026, 11, 1).timestamp(),
            "sum": 10.0,
            "state": 110.0,
        }
        recorder.last = {stat_id: [last]}

        def _readings(register, *values, start_day):
            return {
                "electricity_readings": [
                    {
                        "readAt": point.isoformat(),
                        "value": value,
                        "registerId": register,
                    }
                    for point, value in _points(*values, start_day=start_day)
                ]
            }

        # Nothing new: no row, but the register is known from now on.
        await StatisticsImporter(_hass(), memory).async_import_account(
            "A-1", _readings("1", 110.0, start_day=2)
        )
        assert recorder.added == []
        assert memory.section("registers")[stat_id] == "1"

        await StatisticsImporter(_hass(), memory).async_import_account(
            "A-1", _readings("2", 500.0, 505.0, start_day=3)
        )

        assert _last_sum(recorder, stat_id) == pytest.approx(10.0 + 5.0)

    async def test_the_cost_does_not_take_a_reading_of_the_register_before(
        self, recorder
    ):
        """The cost series had no register of its own to compare with."""
        start = _local_midnight(2026, 11, 1).timestamp()
        consumption = "octopus_energy_it:a_1_electricity_consumption"
        cost = "octopus_energy_it:a_1_electricity_cost"
        recorder.last = {
            consumption: [{"start": start, "sum": 10.0, "state": 110.0}],
            cost: [{"start": start, "sum": 5.0, "state": 5.0}],
        }
        memory = EntryMemory(None, "entry-1")
        memory.remember("registers", consumption, "1")

        await StatisticsImporter(_hass(), memory).async_import_account(
            "A-1",
            {
                "electricity_readings": [
                    {"readAt": point.isoformat(), "value": value, "registerId": "2"}
                    for point, value in _points(500.0, 505.0, start_day=3)
                ],
                "electricity_consumption_charge": 0.5,
                "current_electricity_product": {"isTimeOfUse": False},
            },
        )

        assert _last_sum(recorder, consumption) == pytest.approx(10.0 + 5.0)
        assert _last_sum(recorder, cost) == pytest.approx(5.0 + 2.5)

    async def test_the_same_register_after_a_restart_books_the_gap(self, recorder):
        stat_id = "octopus_energy_it:a_1_electricity_consumption"
        memory = EntryMemory(None, "entry-1")
        memory.remember("registers", stat_id, None)  # a meter without register ids
        recorder.last = {
            stat_id: [
                {
                    "start": _local_midnight(2026, 11, 1).timestamp(),
                    "sum": 10.0,
                    "state": 110.0,
                }
            ]
        }

        await StatisticsImporter(_hass(), memory).async_import_account(
            "A-1", {"electricity_readings": _electricity(130.0, 135.0)}
        )

        assert _last_sum(recorder, stat_id) == pytest.approx(10.0 + 25.0)

    def test_a_wrong_reading_is_not_the_base_of_a_huge_difference(self):
        """A reading of 0 for one poll, then the real register again."""
        cursor = Cursor(_local_midnight(2026, 11, 2), 25.0, 5000.0)
        rows, cursor = period_rows(_points(0.0, start_day=4), cursor, max_daily=2000.0)
        assert [row["sum"] for row in rows] == [25.0]

        rows, cursor = period_rows(
            _points(5010.0, start_day=5), cursor, max_daily=2000.0
        )

        assert [row["sum"] for row in rows] == [25.0]
        assert cursor.value == 5010.0

    def test_the_limit_grows_with_the_days_between_two_readings(self):
        cursor = Cursor(_local_midnight(2026, 11, 2), 25.0, 5000.0)

        rows, _cursor = period_rows(
            _points(5300.0, start_day=6), cursor, max_daily=100.0
        )

        assert [row["sum"] for row in rows] == [325.0]  # 3 days, up to 300

    def test_readings_in_the_future_or_not_finite_are_left_out(self):
        now = datetime.now(UTC)
        readings = [
            {"readAt": (now - timedelta(days=1)).isoformat(), "value": 10.0},
            {"readAt": (now + timedelta(days=3)).isoformat(), "value": 11.0},
            {"readAt": now.isoformat(), "value": float("nan")},
            {"readAt": now.isoformat(), "value": float("inf")},
            {"readAt": now.isoformat(), "value": "x"},
        ]

        assert [
            value for _at, value in readings_to_points(readings, date_key="readAt")
        ] == [10.0]

    async def test_a_register_change_is_remembered_when_no_row_is_written(
        self, recorder
    ):
        """The change was forgotten, and the next poll booked 9012 - 110."""
        stat_id = "octopus_energy_it:a_1_electricity_consumption"
        importer = StatisticsImporter(_hass())

        def _readings(register, *values):
            return {
                "electricity_readings": [
                    {
                        "readAt": point.isoformat(),
                        "value": value,
                        "registerId": register,
                    }
                    for point, value in _points(*values)
                ]
            }

        await importer.async_import_account("A-1", _readings("1", 100.0, 110.0))
        await importer.async_import_account("A-1", _readings("2", 9000.0, 9005.0))
        await importer.async_import_account(
            "A-1", _readings("2", 9000.0, 9005.0, 9012.0)
        )

        assert _last_sum(recorder, stat_id) == pytest.approx(10.0 + 7.0)

    def test_two_readings_of_one_moment_count_the_lower_one_first(self):
        day = _local_midnight(2026, 11, 2)
        points = [
            (_local_midnight(2026, 11, 1), 450.0),
            (day, 505.0),
            (day, 500.0),
            (_local_midnight(2026, 11, 3), 540.0),
        ]

        _rows, cursor = period_rows(points, Cursor())

        assert cursor.sum == 90.0

    def test_gap_while_running_is_booked_on_the_day_of_the_last_reading(self):
        """Gas: the row of September holds the reading of 1 October."""
        cursor = Cursor(
            _local_midnight(2026, 9, 1), 40.0, 1040.0, _local_midnight(2026, 10, 1)
        )

        rows, _cursor = period_rows([(_local_midnight(2026, 11, 1), 1100.0)], cursor)

        assert [(row["start"], row["sum"]) for row in rows] == [
            (_local_midnight(2026, 10, 1), 100.0)
        ]

    async def test_the_register_is_read_back_from_the_recorder(self, recorder):
        stat_id = "octopus_energy_it:a_1_gas_consumption"
        recorder.last = {
            stat_id: [
                {
                    "start": _local_midnight(2026, 9, 1).timestamp(),
                    "sum": 40.0,
                    "state": 1040.0,
                }
            ]
        }
        account = {"gas_readings": [{"readingDate": "2026-11-01", "value": 1100.0}]}

        await StatisticsImporter(_hass()).async_import_account("A-1", account)

        ((_meta, rows),) = recorder.added
        assert rows == [
            {"start": _local_midnight(2026, 9, 2), "sum": 100.0, "state": 1100.0}
        ]

    async def test_cost_from_readings_follows_the_consumption_register(self, recorder):
        """After a restart the cost series has no register of its own."""
        start = _local_midnight(2026, 11, 2).timestamp()
        recorder.last = {
            "octopus_energy_it:a_1_electricity_consumption": [
                {"start": start, "sum": 25.0, "state": 125.0}
            ],
            "octopus_energy_it:a_1_electricity_cost": [
                {"start": start, "sum": 5.0, "state": 5.0}
            ],
        }
        account = {
            "electricity_readings": [
                {"readAt": point.isoformat(), "value": value}
                for point, value in _points(160.0, 170.0, start_day=6)
            ],
            "electricity_consumption_charge": 0.2,
            "current_electricity_product": {"isTimeOfUse": False},
        }

        await StatisticsImporter(_hass()).async_import_account("A-1", account)

        assert _last_sum(
            recorder, "octopus_energy_it:a_1_electricity_cost"
        ) == pytest.approx(5.0 + 45 * 0.2)

    async def test_cost_on_another_day_than_the_consumption_continues_by_day(
        self, recorder
    ):
        recorder.last = {
            "octopus_energy_it:a_1_electricity_consumption": [
                {
                    "start": _local_midnight(2026, 11, 2).timestamp(),
                    "sum": 25.0,
                    "state": 125.0,
                }
            ],
            "octopus_energy_it:a_1_electricity_cost": [
                {
                    "start": _local_midnight(2026, 11, 1).timestamp(),
                    "sum": 2.0,
                    "state": 2.0,
                }
            ],
        }
        account = {
            "electricity_readings": [
                {"readAt": point.isoformat(), "value": value}
                for point, value in _points(160.0, 170.0, start_day=6)
            ],
            "electricity_consumption_charge": 0.2,
            "current_electricity_product": {"isTimeOfUse": False},
        }

        await StatisticsImporter(_hass()).async_import_account("A-1", account)

        assert _last_sum(
            recorder, "octopus_energy_it:a_1_electricity_cost"
        ) == pytest.approx(2.0 + 10 * 0.2)


class TestReadingsToPoints:
    def test_datetime_and_date_only_readings(self):
        points = readings_to_points(
            [
                {"readAt": "2026-11-01T23:00:00+00:00", "value": 10.0},
                {"readingDate": "2026-11-03", "value": 3},
            ],
            date_key="readAt",
        ) + readings_to_points(
            [{"readingDate": "2026-11-03", "value": 3}], date_key="readingDate"
        )

        assert points == [
            (datetime(2026, 11, 1, 23, tzinfo=UTC), 10.0),
            (_local_midnight(2026, 11, 3), 3.0),
        ]

    def test_invalid_entries_are_skipped(self):
        assert (
            readings_to_points(
                [{"readAt": None, "value": 1}, {"readAt": "x", "value": None}],
                date_key="readAt",
            )
            == []
        )


# ---------------------------------------------------------------------------
# StatisticsImporter
# ---------------------------------------------------------------------------


def _hass():
    return SimpleNamespace(config=SimpleNamespace(currency="EUR"))


def _electricity(*values):
    return [
        {"readAt": point.isoformat(), "value": value}
        for point, value in _points(*values)
    ]


@pytest.fixture
def recorder():
    """Patch the recorder API; ``last`` holds what get_last_statistics returns."""
    state = SimpleNamespace(last={}, added=[], during=None)
    instance = MagicMock()

    async def _executor(func, *args):
        # ``during`` answers statistics_during_period when a test sets it.
        if func is stats_mod.statistics_during_period and state.during is not None:
            return state.during
        return state.last

    instance.async_add_executor_job = AsyncMock(side_effect=_executor)
    with (
        patch.object(stats_mod, "get_instance", return_value=instance),
        patch.object(
            stats_mod,
            "async_add_external_statistics",
            side_effect=lambda hass, meta, rows: state.added.append((meta, rows)),
        ),
    ):
        yield state


def _last_sum(recorder, stat_id):
    """Return the sum of the newest row written to *stat_id* (None if none)."""
    rows = [
        row
        for meta, rows in recorder.added
        for row in rows
        if meta["statistic_id"] == stat_id
    ]
    return max(rows, key=lambda row: row["start"])["sum"] if rows else None


class TestStatisticsImporter:
    async def test_imports_electricity_and_cost_for_flat_tariff(self, recorder):
        account = {
            "electricity_readings": _electricity(100.0, 110.0),
            "electricity_consumption_charge": 0.2,
            "current_electricity_product": {"isTimeOfUse": False},
        }
        await StatisticsImporter(_hass()).async_import_account("A-1", account)

        (energy_meta, energy_rows), (cost_meta, cost_rows) = recorder.added
        assert (
            energy_meta["statistic_id"]
            == "octopus_energy_it:a_1_electricity_consumption"
        )
        assert energy_meta["unit_of_measurement"] == "kWh"
        assert energy_meta["unit_class"] == "energy"
        assert energy_meta["has_sum"] is True
        assert energy_rows[0]["sum"] == 10.0
        assert cost_meta["unit_of_measurement"] == "EUR"
        assert cost_meta["unit_class"] is None
        assert cost_rows[0]["sum"] == pytest.approx(2.0)

    async def test_no_cost_for_time_of_use_tariff(self, recorder):
        account = {
            "electricity_readings": _electricity(100.0, 110.0),
            "electricity_consumption_charge": 0.2,
            "current_electricity_product": {"isTimeOfUse": True},
        }
        await StatisticsImporter(_hass()).async_import_account("A-1", account)

        assert [meta["statistic_id"] for meta, _ in recorder.added] == [
            "octopus_energy_it:a_1_electricity_consumption"
        ]

    async def test_gas_statistics_in_cubic_metres(self, recorder):
        account = {
            "gas_readings": [
                {"readingDate": "2026-09-01", "value": 1000.0},
                {"readingDate": "2026-10-01", "value": 1040.5},
            ]
        }
        await StatisticsImporter(_hass()).async_import_account("A-1", account)

        ((meta, rows),) = recorder.added
        assert meta["unit_of_measurement"] == "m³"
        assert meta["unit_class"] == "volume"
        assert rows[0]["start"] == _local_midnight(2026, 9, 1)
        assert rows[0]["sum"] == 40.5

    async def test_resumes_from_recorder_and_caches_cursor(self, recorder):
        stat_id = "octopus_energy_it:a_1_electricity_consumption"
        recorder.last = {
            stat_id: [{"start": _local_midnight(2026, 11, 1).timestamp(), "sum": 900.0}]
        }
        importer = StatisticsImporter(_hass())
        account = {"electricity_readings": _electricity(100.0, 110.0, 125.0)}

        await importer.async_import_account("A-1", account)
        await importer.async_import_account("A-1", account)  # nothing new

        ((_meta, rows),) = recorder.added
        assert [row["sum"] for row in rows] == [915.0]
        # The recorder is queried once; later polls use the cached cursor.
        assert (
            stats_mod.get_instance.return_value.async_add_executor_job.await_count == 1
        )

    async def test_nothing_to_import_without_readings(self, recorder):
        await StatisticsImporter(_hass()).async_import_account("A-1", {})
        assert recorder.added == []


# ---------------------------------------------------------------------------
# Charging sessions (issue #36)
# ---------------------------------------------------------------------------

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def _utc(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def _session(start, end, kwh, kind="SMART"):
    return {
        "start": start.isoformat(),
        "end": end.isoformat() if end else None,
        "energy_kwh": kwh,
        "type": kind,
    }


class TestSessionHours:
    def test_energy_is_spread_over_the_hours_in_proportion(self):
        # 22:30-00:30: a quarter, a half and a quarter of the time.
        sessions = [_session(_utc(5, 22, 30), _utc(6, 0, 30), 8.0)]
        assert session_hours(sessions, "SMART", None, now=NOW) == {
            _utc(5, 22): pytest.approx(2.0),
            _utc(5, 23): pytest.approx(4.0),
            _utc(6, 0): pytest.approx(2.0),
        }

    def test_session_ending_on_the_hour_does_not_touch_the_next_hour(self):
        sessions = [_session(_utc(5, 1), _utc(5, 3), 4.0)]
        assert session_hours(sessions, "SMART", None, now=NOW) == {
            _utc(5, 1): pytest.approx(2.0),
            _utc(5, 2): pytest.approx(2.0),
        }

    def test_only_finished_sessions_of_the_type_count(self):
        sessions = [
            _session(_utc(5, 1), _utc(5, 2), 1.0, kind="BOOST"),
            _session(_utc(5, 3), None, 5.0),  # still charging
            _session(_utc(27, 11), _utc(27, 13), 5.0),  # ends after now
            {"start": None, "end": None, "energy_kwh": 1.0, "type": "SMART"},
            _session(_utc(5, 4), _utc(5, 5), None),
            _session(_utc(5, 6), _utc(5, 7), 2.0),
        ]
        assert session_hours(sessions, "SMART", None, now=NOW) == {
            _utc(5, 6): pytest.approx(2.0)
        }
        assert session_hours(sessions, "BOOST", None, now=NOW) == {
            _utc(5, 1): pytest.approx(1.0)
        }

    def test_sessions_already_stored_are_skipped(self):
        sessions = [
            _session(_utc(5, 1), _utc(5, 3), 4.0),  # last hour 02:00, stored
            _session(_utc(5, 4), _utc(5, 5), 3.0),
        ]
        assert session_hours(sessions, "SMART", _utc(5, 2), now=NOW) == {
            _utc(5, 4): pytest.approx(3.0)
        }

    def test_share_before_the_cursor_moves_to_the_first_free_hour(self):
        # Stored up to 02:00; a new session started at 02:30.
        sessions = [_session(_utc(5, 2, 30), _utc(5, 3, 30), 2.0)]
        assert session_hours(sessions, "SMART", _utc(5, 2), now=NOW) == {
            _utc(5, 3): pytest.approx(2.0)
        }

    def test_sessions_in_the_same_hour_add_up(self):
        sessions = [
            _session(_utc(5, 3, 0), _utc(5, 3, 30), 1.0),
            _session(_utc(5, 3, 32), _utc(5, 4, 0), 0.5),
        ]
        assert session_hours(sessions, "SMART", None, now=NOW) == {
            _utc(5, 3): pytest.approx(1.5)
        }

    def test_zero_length_session_books_its_energy(self):
        sessions = [_session(_utc(5, 3, 10), _utc(5, 3, 10), 0.4)]
        assert session_hours(sessions, "SMART", None, now=NOW) == {
            _utc(5, 3): pytest.approx(0.4)
        }


class TestHourlyRows:
    def test_rows_are_cumulative_from_the_cursor(self):
        rows, cursor = hourly_rows(
            {_utc(5, 2): 1.0, _utc(5, 1): 2.0}, Cursor(_utc(5, 0), 10.0)
        )
        assert rows == [
            {"start": _utc(5, 1), "sum": 12.0},
            {"start": _utc(5, 2), "sum": 13.0},
        ]
        assert cursor == Cursor(_utc(5, 2), 13.0)

    def test_hours_up_to_the_cursor_are_not_rewritten(self):
        rows, cursor = hourly_rows({_utc(5, 1): 2.0}, Cursor(_utc(5, 1), 10.0))
        assert rows == []
        assert cursor == Cursor(_utc(5, 1), 10.0)

    def test_multiplier_turns_kwh_into_money(self):
        rows, _ = hourly_rows({_utc(5, 1): 10.0}, Cursor(), multiplier=0.04)
        assert rows == [{"start": _utc(5, 1), "sum": pytest.approx(0.4)}]


def _charging_account(price=0.2, time_of_use=False):
    return {
        "electricity_consumption_charge": price,
        "current_electricity_product": {"isTimeOfUse": time_of_use},
        "devices": [
            {
                "id": "00000000-AB",
                "name": "Trydan",
                "chargingSessions": [
                    _session(_utc(5, 1), _utc(5, 3), 10.0),
                    _session(_utc(5, 4), _utc(5, 5), 1.0, kind="BOOST"),
                ],
            }
        ],
    }


class TestChargingStatistics:
    async def test_smart_boost_and_saving_series(self, recorder):
        with patch.object(stats_mod.dt_util, "utcnow", return_value=NOW):
            await StatisticsImporter(_hass()).async_import_account(
                "A-1", _charging_account(), smart_charging_discount=0.3
            )

        series = {meta["statistic_id"]: (meta, rows) for meta, rows in recorder.added}
        prefix = "octopus_energy_it:a_1_00000000_ab_"
        smart_meta, smart_rows = series[prefix + "smart_charging"]
        assert smart_meta["name"] == "Octopus Trydan smart charging"
        assert smart_meta["unit_of_measurement"] == "kWh"
        assert smart_meta["unit_class"] == "energy"
        assert [row["sum"] for row in smart_rows] == [5.0, 10.0]

        _boost_meta, boost_rows = series[prefix + "boost_charging"]
        assert [row["sum"] for row in boost_rows] == [1.0]

        saving_meta, saving_rows = series[prefix + "smart_charging_saving"]
        assert saving_meta["unit_of_measurement"] == "EUR"
        assert saving_meta["unit_class"] is None
        # 10 kWh x 0.20 EUR/kWh x 30 %
        assert saving_rows[-1]["sum"] == pytest.approx(0.6)

    async def test_no_saving_without_a_single_rate_price(self, recorder):
        with patch.object(stats_mod.dt_util, "utcnow", return_value=NOW):
            await StatisticsImporter(_hass()).async_import_account(
                "A-1",
                _charging_account(time_of_use=True),
                smart_charging_discount=0.3,
            )

        ids = [meta["statistic_id"] for meta, _ in recorder.added]
        assert not any(i.endswith("smart_charging_saving") for i in ids)
        assert any(i.endswith("smart_charging") for i in ids)

    async def test_no_saving_with_a_zero_discount(self, recorder):
        with patch.object(stats_mod.dt_util, "utcnow", return_value=NOW):
            await StatisticsImporter(_hass()).async_import_account(
                "A-1", _charging_account(), smart_charging_discount=0.0
            )

        ids = [meta["statistic_id"] for meta, _ in recorder.added]
        assert not any(i.endswith("smart_charging_saving") for i in ids)

    async def test_second_poll_imports_only_new_sessions(self, recorder):
        importer = StatisticsImporter(_hass())
        account = _charging_account()
        with patch.object(stats_mod.dt_util, "utcnow", return_value=NOW):
            await importer.async_import_account(
                "A-1", account, smart_charging_discount=0.3
            )
            recorder.added.clear()
            await importer.async_import_account(
                "A-1", account, smart_charging_discount=0.3
            )
            assert recorder.added == []

            account["devices"][0]["chargingSessions"].append(
                _session(_utc(6, 1), _utc(6, 2), 4.0)
            )
            await importer.async_import_account(
                "A-1", account, smart_charging_discount=0.3
            )

        series = {meta["statistic_id"]: rows for meta, rows in recorder.added}
        smart = series["octopus_energy_it:a_1_00000000_ab_smart_charging"]
        assert smart == [{"start": _utc(6, 1), "sum": 14.0}]

    async def test_devices_without_sessions_are_ignored(self, recorder):
        account = {"devices": [{"id": "hp", "chargingSessions": []}, {"id": None}]}
        await StatisticsImporter(_hass()).async_import_account(
            "A-1", account, smart_charging_discount=0.3
        )
        assert recorder.added == []


class TestBilledStatistics:
    MONTHS = [
        {"month": "2026-09-01", "consumption": 0.0, "cost": 13.32},
        {"month": "2026-10-01", "consumption": 2.0, "cost": 15.0},
        {"month": "2026-11-01", "consumption": 9.0, "cost": 19.01},
    ]

    def test_monthly_rows_start_on_local_first_day(self):
        rows = stats_mod.monthly_rows(self.MONTHS, "cost")
        assert [row["start"] for row in rows] == [
            _local_midnight(2026, 9, 1),
            _local_midnight(2026, 10, 1),
            _local_midnight(2026, 11, 1),
        ]
        assert [row["state"] for row in rows] == [13.32, 15.0, 19.01]
        assert [row["sum"] for row in rows] == [13.32, 28.32, 47.33]

    def test_monthly_rows_skip_missing_values(self):
        months = [{"month": "2026-09-01", "cost": None}, {"month": None, "cost": 1}]
        assert stats_mod.monthly_rows(months, "cost") == []

    async def test_imports_billed_consumption_and_cost_once(self, recorder):
        importer = StatisticsImporter(_hass())
        account = {"bills": {"gas": {"monthly": self.MONTHS}}}
        await importer.async_import_account("A-1", account)

        (cons_meta, cons_rows), (cost_meta, cost_rows) = recorder.added
        assert (
            cons_meta["statistic_id"] == "octopus_energy_it:a_1_gas_billed_consumption"
        )
        assert cons_meta["unit_of_measurement"] == "m³"
        assert cons_meta["unit_class"] == "volume"
        assert cons_rows[-1]["sum"] == 11.0
        assert cost_meta["statistic_id"] == "octopus_energy_it:a_1_gas_billed_cost"
        assert cost_meta["unit_of_measurement"] == "EUR"
        assert cost_rows[-1]["sum"] == 47.33

        # Unchanged bills: nothing is written again.
        await importer.async_import_account("A-1", account)
        assert len(recorder.added) == 2

        # A re-billed month rewrites the whole series.
        rebilled = [dict(m) for m in self.MONTHS]
        rebilled[1]["cost"] = 16.0
        await importer.async_import_account(
            "A-1", {"bills": {"gas": {"monthly": rebilled}}}
        )
        assert len(recorder.added) == 3
        _meta, rows = recorder.added[-1]
        assert [row["sum"] for row in rows] == [13.32, 29.32, 48.33]

    async def test_electricity_billed_series_in_kwh(self, recorder):
        months = [{"month": "2026-10-01", "consumption": 499.0, "cost": 119.63}]
        await StatisticsImporter(_hass()).async_import_account(
            "A-1", {"bills": {"electricity": {"monthly": months}}}
        )
        (cons_meta, _), (cost_meta, _) = recorder.added
        assert cons_meta["unit_of_measurement"] == "kWh"
        assert cons_meta["unit_class"] == "energy"
        assert (
            cost_meta["statistic_id"] == "octopus_energy_it:a_1_electricity_billed_cost"
        )


# ---------------------------------------------------------------------------
# Daily consumption per time band (issue #41)
# ---------------------------------------------------------------------------


def _day(day, f1, f2, f3, month=11):
    start = datetime(2026, month, day, tzinfo=ROME)
    return {
        "start": start.isoformat(),
        "end": None,
        "total": f1 + f2 + f3,
        "bands": {"F1": f1, "F2": f2, "F3": f3},
    }


def _product(valid_from, base, f2=None, f3=None, valid_to=None, kind="FIXED"):
    return {
        "validFrom": valid_from,
        "validTo": valid_to,
        "productType": kind,
        "pricing": {"base": base, "f2": f2, "f3": f3},
    }


DAYS = [_day(1, 10.0, 2.0, 3.0), _day(2, 0.0, 4.0, 6.0)]


class TestDailyBands:
    def test_band_amounts_keyed_by_local_day(self):
        assert daily_band_amounts(DAYS, "F2") == {
            _local_midnight(2026, 11, 1): 2.0,
            _local_midnight(2026, 11, 2): 4.0,
        }

    def test_single_rate_price_applies_to_every_band(self):
        products = [_product("2024-12-02T00:00:00+01:00", 0.2)]
        prices = band_prices(products, _local_midnight(2026, 11, 1))
        assert prices == {"F1": 0.2, "F2": 0.2, "F3": 0.2}

    def test_time_of_use_prices(self):
        products = [_product("2024-12-02T00:00:00+01:00", 0.3, f2=0.2, f3=0.1)]
        costs = daily_costs(DAYS, products)
        assert costs[_local_midnight(2026, 11, 1)] == pytest.approx(
            10 * 0.3 + 2 * 0.2 + 3 * 0.1
        )

    def test_each_day_uses_the_product_valid_that_day(self):
        products = [
            _product(
                "2025-01-01T00:00:00+01:00", 0.5, valid_to="2026-11-02T00:00:00+01:00"
            ),
            _product("2026-11-02T00:00:00+01:00", 0.1),
        ]
        costs = daily_costs(DAYS, products)
        assert costs[_local_midnight(2026, 11, 1)] == pytest.approx(15 * 0.5)
        assert costs[_local_midnight(2026, 11, 2)] == pytest.approx(10 * 0.1)

    def test_indexed_or_missing_product_has_no_cost(self):
        flex = [_product("2024-12-02T00:00:00+01:00", 0.0088, kind="VARIABLE")]
        assert daily_costs(DAYS, flex) == {}
        later = [_product("2026-11-02T00:00:00+01:00", 0.1)]
        assert list(daily_costs(DAYS, later)) == [_local_midnight(2026, 11, 2)]

    async def test_imports_bands_and_cost_from_daily_data(self, recorder):
        account = {
            # Readings still feed the consumption series; the cost now comes
            # from the daily bands, even for a time-of-use tariff.
            "electricity_readings": _electricity(100.0, 110.0),
            "electricity_consumption_charge": 0.3,
            "current_electricity_product": {"isTimeOfUse": True},
            "electricity_daily": DAYS,
            "products": [_product("2024-12-02T00:00:00+01:00", 0.3, 0.2, 0.1)],
        }
        await StatisticsImporter(_hass()).async_import_account("A-1", account)

        written = {meta["statistic_id"]: rows for meta, rows in recorder.added}
        assert list(written) == [
            "octopus_energy_it:a_1_electricity_consumption",
            "octopus_energy_it:a_1_electricity_consumption_f1",
            "octopus_energy_it:a_1_electricity_consumption_f2",
            "octopus_energy_it:a_1_electricity_consumption_f3",
            "octopus_energy_it:a_1_electricity_cost",
        ]
        assert [
            r["sum"]
            for r in written["octopus_energy_it:a_1_electricity_consumption_f3"]
        ] == [3.0, 9.0]
        assert [
            r["sum"] for r in written["octopus_energy_it:a_1_electricity_cost"]
        ] == [
            pytest.approx(3.7),
            pytest.approx(3.7 + 0.8 + 0.6),
        ]

    async def test_daily_import_resumes_after_cursor(self, recorder):
        stat_id = "octopus_energy_it:a_1_electricity_consumption_f1"
        recorder.last = {
            stat_id: [{"start": _local_midnight(2026, 11, 1).timestamp(), "sum": 50.0}]
        }
        importer = StatisticsImporter(_hass())
        await importer.async_import_daily("A-1", [*DAYS, _day(3, 1.0, 0.0, 0.0)], [])
        rows = next(r for m, r in recorder.added if m["statistic_id"] == stat_id)
        assert [r["sum"] for r in rows] == [50.0, 51.0]


def _f1(recorder):
    stat_id = "octopus_energy_it:a_1_electricity_consumption_f1"
    return [rows for meta, rows in recorder.added if meta["statistic_id"] == stat_id]


def _f1_day(day, f1):
    return _day(day, f1, 0.0, 0.0)


class TestDailyCorrections:
    """#53: a day Octopus corrected or published late kept its first value."""

    async def test_corrected_day_reaches_the_statistics(self, recorder):
        importer = StatisticsImporter(_hass())
        await importer.async_import_daily("A-1", [_f1_day(1, 5.0)], [])

        await importer.async_import_daily("A-1", [_f1_day(1, 8.0), _f1_day(2, 1.0)], [])

        first, second = _f1(recorder)
        assert [row["sum"] for row in first] == [5.0]
        assert [(row["start"], row["sum"]) for row in second] == [
            (_local_midnight(2026, 11, 1), 8.0),
            (_local_midnight(2026, 11, 2), 9.0),
        ]

    async def test_corrected_day_changes_every_later_sum(self, recorder):
        importer = StatisticsImporter(_hass())
        days = [_f1_day(1, 5.0), _f1_day(2, 2.0), _f1_day(3, 4.0)]
        await importer.async_import_daily("A-1", days, [])

        days[1] = _f1_day(2, 3.5)
        await importer.async_import_daily("A-1", [*days, _f1_day(4, 1.0)], [])

        assert [(row["start"], row["sum"]) for row in _f1(recorder)[1]] == [
            (_local_midnight(2026, 11, 2), 8.5),
            (_local_midnight(2026, 11, 3), 12.5),
            (_local_midnight(2026, 11, 4), 13.5),
        ]

    async def test_unchanged_days_are_not_written_again(self, recorder):
        importer = StatisticsImporter(_hass())
        days = [_f1_day(1, 5.0), _f1_day(2, 2.0)]
        await importer.async_import_daily("A-1", days, [])
        await importer.async_import_daily("A-1", days, [])

        assert len(_f1(recorder)) == 1

    async def test_day_published_late_is_added_between_the_others(self, recorder):
        importer = StatisticsImporter(_hass())
        await importer.async_import_daily("A-1", [_f1_day(1, 5.0), _f1_day(3, 4.0)], [])

        await importer.async_import_daily(
            "A-1", [_f1_day(1, 5.0), _f1_day(2, 2.0), _f1_day(3, 4.0)], []
        )

        assert [(row["start"], row["sum"]) for row in _f1(recorder)[1]] == [
            (_local_midnight(2026, 11, 2), 7.0),
            (_local_midnight(2026, 11, 3), 11.0),
        ]

    async def test_after_a_restart_the_stored_rows_are_compared(self, recorder):
        stat_id = "octopus_energy_it:a_1_electricity_consumption_f1"
        stored = [
            {"start": _local_midnight(2026, 11, day).timestamp(), "sum": total}
            for day, total in ((1, 105.0), (2, 107.0), (3, 111.0))
        ]
        recorder.last = {stat_id: [stored[-1]]}
        recorder.during = {stat_id: stored}
        importer = StatisticsImporter(_hass())

        await importer.async_import_daily(
            "A-1", [_f1_day(1, 5.0), _f1_day(2, 2.0), _f1_day(3, 6.0)], []
        )

        assert [(row["start"], row["sum"]) for row in _f1(recorder)[0]] == [
            (_local_midnight(2026, 11, 3), 113.0)
        ]

    async def test_only_the_latest_days_are_read_and_written_again(self, recorder):
        """The rows are asked from DAILY_REWRITE before the last one."""
        stat_id = "octopus_energy_it:a_1_electricity_consumption_f1"
        last = {"start": _local_midnight(2026, 11, 28).timestamp(), "sum": 50.0}
        recorder.last = {stat_id: [last]}
        recorder.during = {stat_id: [last]}
        importer = StatisticsImporter(_hass())

        # 1 Nov is long before the stored tail: its change is ignored.
        await importer.async_import_daily(
            "A-1", [_f1_day(1, 99.0), _f1_day(28, 1.0), _f1_day(29, 2.0)], []
        )

        assert [(row["start"], row["sum"]) for row in _f1(recorder)[0]] == [
            (_local_midnight(2026, 11, 29), 52.0)
        ]
        call = next(
            call
            for call in (
                stats_mod.get_instance.return_value.async_add_executor_job
            ).await_args_list
            if call.args[0] is stats_mod.statistics_during_period
        )
        assert call.args[2] == _local_midnight(2026, 11, 28) - stats_mod.DAILY_REWRITE

    async def test_a_price_that_changed_rewrites_the_cost_of_the_latest_days(
        self, recorder
    ):
        cost_id = "octopus_energy_it:a_1_electricity_cost"
        importer = StatisticsImporter(_hass())
        days = [_f1_day(1, 10.0), _f1_day(2, 10.0)]
        await importer.async_import_daily(
            "A-1", days, [_product("2024-12-02T00:00:00+01:00", 0.3)]
        )

        await importer.async_import_daily(
            "A-1", days, [_product("2024-12-02T00:00:00+01:00", 0.4)]
        )

        written = [
            rows for meta, rows in recorder.added if meta["statistic_id"] == cost_id
        ]
        assert [row["sum"] for row in written[1]] == [
            pytest.approx(4.0),
            pytest.approx(8.0),
        ]

    async def test_only_the_last_days_of_a_long_series_are_written_again(
        self, recorder
    ):
        importer = StatisticsImporter(_hass())
        days = [_day(day, 1.0, 0.0, 0.0, month=10) for day in range(1, 32)]
        await importer.async_import_daily("A-1", days, [])

        days[2] = _day(3, 9.0, 0.0, 0.0, month=10)  # 28 days before the last
        days[20] = _day(21, 5.0, 0.0, 0.0, month=10)  # 10 days before
        await importer.async_import_daily("A-1", days, [])

        rewritten = _f1(recorder)[1]
        assert rewritten[0]["start"] == _local_midnight(2026, 10, 21)
        assert [row["sum"] for row in rewritten[:2]] == [25.0, 26.0]
        tail = importer._tails["octopus_energy_it:a_1_electricity_consumption_f1"]
        assert tail[0][0] >= tail[-1][0] - stats_mod.DAILY_REWRITE
        assert len(tail) in (15, 16)  # the clocks change on 25 October

    def test_a_small_difference_is_compared_with_the_stored_sum_each_time(self):
        """The tail took the computed sums, so small corrections never added up."""
        tail = [(_local_midnight(2026, 11, day), float(day)) for day in (1, 2, 3)]
        amounts = {_local_midnight(2026, 11, 2): 1.0009}

        rows, same = rewritten_rows(amounts, tail)
        assert rows == []
        assert same == tail

        amounts[_local_midnight(2026, 11, 2)] = 1.0018
        rows, _tail = rewritten_rows(amounts, same)
        assert [row["sum"] for row in rows] == [2.0018, 3.0018]

    def test_a_stored_sum_that_is_not_a_number_is_written_again(self):
        tail = [
            (_local_midnight(2026, 11, 1), 1.0),
            (_local_midnight(2026, 11, 2), float("nan")),
        ]

        rows, _tail = rewritten_rows({_local_midnight(2026, 11, 2): 2.0}, tail)

        assert rows == [{"start": _local_midnight(2026, 11, 2), "sum": 3.0}]

    def test_days_that_cannot_be_stored_are_left_out(self):
        good = _f1_day(1, 5.0)
        days = [
            good,
            {**_f1_day(2, 1.0), "start": "2026-11-02T00:30:00+01:00"},
            {**_f1_day(3, 1.0), "start": "0001-01-01T00:00:00+00:00"},
            {**_f1_day(4, 1.0), "start": "9999-01-01T00:00:00+00:00"},
            _day(5, float("nan"), float("inf"), 0.0),
        ]
        product = [_product("2024-12-02T00:00:00+01:00", 0.5)]

        assert list(daily_band_amounts(days, "F1")) == [_local_midnight(2026, 11, 1)]
        assert daily_costs(days, product) == {
            _local_midnight(2026, 11, 1): 2.5,
            _local_midnight(2026, 11, 5): 0.0,
        }
        assert daily_costs([good], [_product("2024-12-02T00:00:00+01:00", "NaN")]) == {}

    async def test_a_write_that_fails_is_not_taken_as_stored(self, recorder):
        importer = StatisticsImporter(_hass())
        await importer.async_import_daily("A-1", [_f1_day(1, 5.0)], [])
        with (
            patch.object(
                stats_mod, "async_add_external_statistics", side_effect=ValueError
            ),
            pytest.raises(ValueError),
        ):
            await importer.async_import_daily(
                "A-1", [_f1_day(1, 5.0), _f1_day(2, 1.0)], []
            )

        await importer.async_import_daily("A-1", [_f1_day(1, 5.0), _f1_day(2, 1.0)], [])

        assert [row["sum"] for row in _f1(recorder)[-1]] == [6.0]

    def test_a_stored_day_without_an_amount_keeps_what_it_added(self):
        tail = [
            (_local_midnight(2026, 11, 1), 10.0),
            (_local_midnight(2026, 11, 2), 13.0),
            (_local_midnight(2026, 11, 3), 14.0),
        ]

        rows, new_tail = rewritten_rows({_local_midnight(2026, 11, 3): 5.0}, tail)

        assert rows == [{"start": _local_midnight(2026, 11, 3), "sum": 18.0}]
        assert new_tail[-1] == (_local_midnight(2026, 11, 3), 18.0)


COST = "octopus_energy_it:a_1_electricity_cost"


def _stored(*rows):
    """Return recorder rows of *rows*, ``(day of November, sum)`` pairs."""
    return [
        {"start": _local_midnight(2026, 11, day).timestamp(), "sum": total}
        for day, total in rows
    ]


def _cost_rows(recorder):
    """Return the cost series as the recorder would hold it, by start."""
    held = {}
    for meta, rows in recorder.added:
        if meta["statistic_id"] == COST:
            held.update({row["start"]: row["sum"] for row in rows})
    return held


def _commit(recorder):
    """Let the recorder store the cost rows written so far, as it does later."""
    rows = [
        {"start": start.timestamp(), "sum": total}
        for start, total in sorted(_cost_rows(recorder).items())
    ]
    recorder.last = {COST: rows[-1:]}
    recorder.during = {COST: rows}


def _cost_account(days, *, readings=(), kind="FIXED"):
    """Return an account whose days cost 1 EUR each (10 kWh at 0.1)."""
    return {
        "electricity_readings": list(readings),
        "electricity_consumption_charge": 0.1,
        "current_electricity_product": {"isTimeOfUse": False, "productType": kind},
        "electricity_daily": [_f1_day(day, 10.0) for day in days],
        "products": [_product("2024-12-02T00:00:00+01:00", 0.1, kind=kind)],
    }


class TestCostTakeover:
    """#83: daily costs were added on top of rows booked from sparse readings."""

    @pytest.mark.parametrize("step", [1, 5, 10, 20])
    async def test_the_days_a_reading_row_covers_are_counted_once(self, recorder, step):
        # 20 days at 1 EUR, each row holding the cost until the next reading.
        stored = _stored(*((day, day - 1.0 + step) for day in range(1, 21, step)))
        recorder.last = {COST: [stored[-1]]}
        recorder.during = {COST: stored}

        await StatisticsImporter(_hass(), EntryMemory(None, "e")).async_import_account(
            "A-1", _cost_account(range(1, 26))
        )

        held = {row["start"]: row["sum"] for row in stored}
        held = {datetime.fromtimestamp(start, UTC): v for start, v in held.items()}
        held.update(_cost_rows(recorder))
        assert [held[start] for start in sorted(held)] == [
            pytest.approx(float(total)) for total in range(1, 26)
        ]

    async def test_readings_used_while_the_daily_data_failed_are_replaced(
        self, recorder
    ):
        importer = StatisticsImporter(_hass(), EntryMemory(None, "e"))
        readings = [
            {"readAt": at.isoformat(), "value": value}
            for at, value in ((_noon(1), 100.0), (_noon(11), 200.0))
        ]
        await importer.async_import_account("A-1", _cost_account([], readings=readings))
        assert _cost_rows(recorder) == {_local_midnight(2026, 11, 1): 10.0}
        recorder.during = {COST: _stored((1, 10.0))}

        await importer.async_import_account(
            "A-1", _cost_account(range(1, 13), readings=readings)
        )

        assert _last_sum(recorder, COST) == pytest.approx(12.0)

    async def test_the_series_is_written_whole_only_once(self, recorder):
        memory = EntryMemory(None, "e")
        stored = _stored((20, 1.0))
        recorder.last = {COST: stored}
        recorder.during = {COST: stored}
        account = _cost_account([1, 20])
        importer = StatisticsImporter(_hass(), memory)
        await importer.async_import_account("A-1", account)
        assert _cost_rows(recorder) == {
            _local_midnight(2026, 11, 1): 1.0,
            _local_midnight(2026, 11, 20): 2.0,
        }
        _commit(recorder)
        await importer.async_import_account("A-1", account)

        # Restart, with a first day that Octopus no longer gives the same.
        recorder.added.clear()
        account["electricity_daily"][0] = _f1_day(1, 50.0)
        await StatisticsImporter(_hass(), memory).async_import_account("A-1", account)

        assert _cost_rows(recorder) == {}

    async def test_rows_the_recorder_did_not_store_are_written_again(self, recorder):
        """The recorder drops its queue when Home Assistant stops too early."""
        memory = EntryMemory(None, "e")
        recorder.last = {COST: _stored((1, 20.0))}
        recorder.during = {COST: _stored((1, 20.0))}
        account = _cost_account(range(1, 21))
        importer = StatisticsImporter(_hass(), memory)
        await importer.async_import_account("A-1", account)
        await importer.async_import_account("A-1", account)  # not stored yet
        assert dict(memory.section("daily_costs")) == {}

        recorder.added.clear()  # restart: the rows of the first run are lost
        importer = StatisticsImporter(_hass(), memory)
        await importer.async_import_account("A-1", account)

        assert _last_sum(recorder, COST) == pytest.approx(20.0)
        _commit(recorder)
        await importer.async_import_account("A-1", account)
        assert dict(memory.section("daily_costs")) == {COST: True}

    async def test_a_stored_day_without_a_price_keeps_its_cost(self, recorder):
        # 2 and 3 November are older than the days always written again.
        stored = _stored((1, 3.0), (2, 4.0), (28, 5.0))
        recorder.last = {COST: [stored[-1]]}
        recorder.during = {COST: stored}
        account = _cost_account([1, 2, 3, 28])
        account["products"] = [_product("2026-11-02T00:00:00+01:00", 0.2)]

        await StatisticsImporter(_hass(), EntryMemory(None, "e")).async_import_account(
            "A-1", account
        )

        assert _cost_rows(recorder) == {
            _local_midnight(2026, 11, 2): 5.0,
            _local_midnight(2026, 11, 3): 7.0,
            _local_midnight(2026, 11, 28): 9.0,
        }

    async def test_readings_are_not_used_again_after_the_daily_data(self, recorder):
        memory = EntryMemory(None, "e")
        importer = StatisticsImporter(_hass(), memory)
        await importer.async_import_account("A-1", _cost_account([1, 2]))
        _commit(recorder)
        await importer.async_import_account("A-1", _cost_account([1, 2]))
        recorder.added.clear()
        readings = [
            {"readAt": at.isoformat(), "value": value}
            for at, value in ((_noon(3), 100.0), (_noon(13), 200.0))
        ]

        # Restart, and the daily history cannot be read.
        await StatisticsImporter(_hass(), memory).async_import_account(
            "A-1", _cost_account([], readings=readings)
        )

        assert _cost_rows(recorder) == {}

    async def test_nothing_is_replaced_without_a_price(self, recorder):
        """The rows stay, and a later fixed offer still writes the series whole."""
        memory = EntryMemory(None, "e")
        stored = _stored((1, 10.0))
        recorder.last = {COST: stored}
        recorder.during = {COST: stored}
        importer = StatisticsImporter(_hass(), memory)

        await importer.async_import_account(
            "A-1", _cost_account([1, 2], kind="VARIABLE")
        )
        assert _cost_rows(recorder) == {}

        await importer.async_import_account("A-1", _cost_account([1, 2]))
        assert _last_sum(recorder, COST) == pytest.approx(2.0)

    async def test_a_series_deleted_meanwhile_starts_from_zero(self, recorder):
        recorder.last = {COST: _stored((2, 50.0))}
        recorder.during = {}

        await StatisticsImporter(_hass(), EntryMemory(None, "e")).async_import_account(
            "A-1", _cost_account([1, 2, 3])
        )

        assert list(_cost_rows(recorder).values()) == [1.0, 2.0, 3.0]


def test_flat_price_ignores_indexed_tariffs():
    account = {
        "electricity_consumption_charge": 0.0088,
        "current_electricity_product": {
            "isTimeOfUse": False,
            "productType": "VARIABLE",
        },
    }
    assert stats_mod._flat_electricity_price(account) is None
