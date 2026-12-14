"""Tests for util.py: the shared float and timestamp parsers."""

from datetime import UTC, datetime

import pytest

from custom_components.octopus_energy_it.util import (
    mask,
    mask_all,
    parse_utc,
    plain_text,
    to_float,
    web_url,
)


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


@pytest.mark.parametrize(
    ("value", "masked"),
    [
        ("A-1B2C3D4E", "***3D4E"),
        ("IT001E12345678", "***5678"),
        ("1234", "***"),
        ("", "***"),
        (None, "***"),
        (12345678, "***5678"),
    ],
)
def test_mask_keeps_only_the_last_four_characters(value, masked):
    assert mask(value) == masked


def test_mask_all_masks_every_item():
    assert mask_all(None) == []
    assert mask_all(["A-1B2C3D4E", None]) == ["***3D4E", "***"]
    assert mask_all({"A-1B2C3D4E": {}}) == ["***3D4E"]


@pytest.mark.parametrize(
    ("value", "schemes", "expected"),
    [
        ("https://example.com/a?b=1", ("https",), "https://example.com/a?b=1"),
        (" HTTPS://Example.com/a ", ("https",), "HTTPS://Example.com/a"),
        ("http://example.com/a", ("https",), None),
        ("http://example.com/a", ("http", "https"), "http://example.com/a"),
        ("javascript:alert(1)", ("http", "https"), None),
        ("data:text/html,x", ("http", "https"), None),
        ("//example.com/a", ("https",), None),
        ("/files/a.pdf", ("https",), None),
        ("https:///a", ("https",), None),
        ("https://[bad", ("https",), None),
        ("https://exa\nmple.com/a", ("https",), None),
        ("https://example.com/a\r\nSet-Cookie: a=b", ("https",), None),
        ("\x00https://example.com/a", ("https",), None),
        ("https://example.com/a b", ("https",), None),
        ("", ("https",), None),
        (None, ("https",), None),
        (7, ("https",), None),
    ],
)
def test_web_url_passes_only_a_web_address(value, schemes, expected):
    assert web_url(value, schemes=schemes) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Tesla Model 3", "Tesla Model 3"),
        ("Wallbox Pulsar Plus", "Wallbox Pulsar Plus"),
        ("v1.5: a@b", "v1\\.5\\: a\\@b"),
        ("A-1B2C3D4E", "A-1B2C3D4E"),
        ("My_Car (home)", "My\\_Car \\(home\\)"),
        ("a\nb\tc\x00d", "a b c d"),
        ("<img src=x>", "\\<img src=x\\>"),
        ("back\\slash", "back\\\\slash"),
        (None, ""),
        (42, "42"),
        ("x" * 41, "x" * 39 + "…"),
        ("x" * 40, "x" * 40),
    ],
)
def test_plain_text_is_one_short_line_without_markup(value, expected):
    assert plain_text(value) == expected


def test_one_line_is_short_printable_text_without_escapes():
    from custom_components.octopus_energy_it.util import one_line

    assert one_line("Tesla\nModel\x00 3 (blue)") == "Tesla Model 3 (blue)"
    assert one_line(None) == ""
    assert len(one_line("x" * 100)) == 40
