"""Tests for util.py: the shared float and timestamp parsers."""

from datetime import UTC, datetime

import pytest

from custom_components.octopus_energy_it.util import parse_utc, to_float


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("abc", None),
        (True, None),
        ([], None),
        (0, 0.0),
        (3, 3.0),
        (0.25, 0.25),
        ("0.25", 0.25),
        ("0,25", 0.25),
        (" 12 ", 12.0),
        ("0E-18", 0.0),
    ],
)
def test_to_float(value, expected):
    assert to_float(value) == expected


@pytest.mark.parametrize("value", [None, "", "not-a-date", 5, ["2026-01-01"]])
def test_parse_utc_returns_none_for_what_it_cannot_read(value):
    assert parse_utc(value) is None


def test_parse_utc_converts_offsets_to_utc():
    assert parse_utc("2026-11-01T00:00:00+01:00") == datetime(
        2026, 10, 31, 23, tzinfo=UTC
    )
    assert parse_utc("2026-11-01T10:00:00Z") == datetime(2026, 11, 1, 10, tzinfo=UTC)


def test_parse_utc_reads_a_naive_timestamp_as_local_time():
    assert parse_utc("2026-07-01T12:00:00") == datetime(2026, 7, 1, 10, tzinfo=UTC)
