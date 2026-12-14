"""Regression tests for the findings of the security audit (#63).

Each test names the issue it closes. Most of them feed the integration an
answer that the Kraken API or the tariff page would not normally give: the
integration must stay up, and keep what it knows to itself.
"""

from __future__ import annotations

import json
import time
from unittest.mock import MagicMock

import pytest

from custom_components.octopus_energy_it import tariff_scraper
from custom_components.octopus_energy_it.data_processor import _balances
from custom_components.octopus_energy_it.sensor import (
    OctopusEVChargeStatusSensor,
    _build_sensors_for_account,
)

from .conftest import ACCOUNT_NUMBER, make_coordinator

# ---------------------------------------------------------------------------
# #64: a null device status or ledger type must not stop the sensor platform
# ---------------------------------------------------------------------------


def test_charge_status_sensor_accepts_a_null_device_status():
    """``device.get("status", {})`` gave None for ``"status": null``: the constructor raised."""
    account = {"devices": [{"id": "dev-1", "name": "Car", "status": None}]}
    sensor = OctopusEVChargeStatusSensor(ACCOUNT_NUMBER, make_coordinator(account))

    assert sensor.native_value == "unknown"
    assert sensor.extra_state_attributes["status_is_suspended"] is False


def test_sensors_are_built_for_a_device_with_a_null_status():
    """The raise left ``_build_sensors_for_account``: the entry got no sensor at all."""
    account = {"devices": [{"id": "dev-1", "status": None}]}

    sensors = _build_sensors_for_account(
        ACCOUNT_NUMBER, make_coordinator(account), account
    )

    assert any(isinstance(sensor, OctopusEVChargeStatusSensor) for sensor in sensors)


@pytest.mark.parametrize("ledger_type", [None, "", 5, ["X"], {"a": 1}])
def test_a_ledger_without_a_readable_type_gets_no_balance(ledger_type):
    """A null type became the key None of ``other_ledgers``; its sensor raised on ``.lower()``."""
    balances = _balances(
        [
            None,
            {"ledgerType": ledger_type, "balanceDetails": {"amountAsMinorUnits": 500}},
            {"ledgerType": "WATER_LEDGER", "balanceDetails": {"amountAsMinorUnits": 1}},
        ]
    )

    assert balances["other_ledgers"] == {"WATER_LEDGER": 0.01}


# ---------------------------------------------------------------------------
# #65: the public tariff page is read and parsed with fixed bounds
# ---------------------------------------------------------------------------


def _page_session(body: bytes, charset: str | None = "utf-8") -> MagicMock:
    """Return a session whose ``get`` streams *body* in 64 kB chunks."""
    remaining = [body]

    async def read(size: int = -1) -> bytes:
        size = min(size, 65536)
        chunk, remaining[0] = remaining[0][:size], remaining[0][size:]
        return chunk

    response = MagicMock()
    response.content.read = read
    response.charset = charset
    context = MagicMock()

    async def enter():
        return response

    async def leave(*_exc):
        return False

    context.__aenter__ = lambda _self: enter()
    context.__aexit__ = lambda _self, *exc: leave(*exc)
    session = MagicMock()
    session.get = MagicMock(return_value=context)
    return session


def _page(products: list) -> bytes:
    data = json.dumps({"props": {"pageProps": {"products": products}}})
    return (
        f'<html><script id="__NEXT_DATA__" type="application/json">{data}</script>'
        "</html>"
    ).encode()


async def test_a_tariff_page_over_the_size_limit_is_not_parsed():
    """The body was read whole with ``response.text()``, whatever its size."""
    page = _page([{"code": "FIX", "__typename": "ElectricityProductType"}])
    padding = b" " * tariff_scraper.MAX_PAGE_BYTES

    assert await tariff_scraper.fetch_public_tariffs(_page_session(page)) is not None
    assert (
        await tariff_scraper.fetch_public_tariffs(_page_session(page + padding)) is None
    )


async def test_a_tariff_page_is_read_in_chunks_up_to_the_limit():
    """Guard of the capped read: a page that arrives in many chunks was cut short."""
    filler = "x" * 200_000
    page = _page([{"code": "FIX", "description": filler}])

    result = await tariff_scraper.fetch_public_tariffs(_page_session(page))

    assert result["electricity"][0]["description"] == filler


async def test_the_products_of_a_tariff_page_are_capped():
    """Every product of the page became a sensor that scans the whole list."""
    products = [{"code": f"P{i}"} for i in range(tariff_scraper.MAX_PRODUCTS * 4)]

    result = await tariff_scraper.fetch_public_tariffs(_page_session(_page(products)))

    assert len(result["electricity"]) == tariff_scraper.MAX_PRODUCTS


@pytest.mark.parametrize("products", [None, "text", {"code": "X"}, 7])
async def test_a_tariff_page_without_a_product_list_gives_no_product(products):
    """``products`` was iterated whatever its type: a string gave one product per letter."""
    result = await tariff_scraper.fetch_public_tariffs(_page_session(_page(products)))

    assert result == {"electricity": [], "gas": []}


@pytest.mark.parametrize("charset", [None, "utf-8", "no-such-charset"])
async def test_a_tariff_page_is_decoded_whatever_charset_it_declares(charset):
    """Guard of the capped read: without ``response.text()`` nothing chose the charset."""
    page = _page([{"code": "FIX", "description": "Più verde"}])

    result = await tariff_scraper.fetch_public_tariffs(_page_session(page, charset))

    if charset == "no-such-charset":
        assert result is None
    else:
        assert result["electricity"][0]["description"] == "Più verde"


def test_a_label_is_found_after_a_character_that_grows_in_lowercase():
    """Guard: an index taken in ``block.lower()`` is wrong in ``block`` after ``İ``."""
    block = "İİİ Materia prima: <p>0,1 €/kWh</p>"

    assert tariff_scraper._extract_value(block, "materia prima:", "€/kWh") == (
        "0,1 €/kWh"
    )


def test_placet_patterns_take_bounded_time_on_unclosed_tags():
    """``label.*?<p[^>]*>`` rescanned the block for every label and every ``<p``."""
    block = "PLACET Fissa Domestico " + "Commercializzazione <p " * 3000
    html = block + "</main>"

    started = time.perf_counter()
    products = tariff_scraper._extract_placet_products(html)

    assert products == {"electricity": [], "gas": []}
    # Minutes before the fix, milliseconds after it: the margin is for slow CI.
    assert time.perf_counter() - started < 10


def test_a_placet_block_is_capped_when_the_page_has_no_end_marker_nearby():
    """The length cap applied only when the page had neither marker after the offer."""
    html = "PLACET Fissa Domestico" + "x" * 200_000 + "</main>"

    block = tariff_scraper._slice_html_block(html, "PLACET Fissa Domestico")

    assert len(block) == tariff_scraper.MAX_BLOCK_CHARS
