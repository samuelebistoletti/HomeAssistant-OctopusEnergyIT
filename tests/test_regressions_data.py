"""Regression tests for defects found in the data modules.

Each docstring describes the defect as it was before the fix.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.octopus_energy_it import statistics as stats_mod
from custom_components.octopus_energy_it.data_processor import process_api_data
from custom_components.octopus_energy_it.statistics import StatisticsImporter
from custom_components.octopus_energy_it.tariff_scraper import _extract_placet_products

ROME = ZoneInfo("Europe/Rome")
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def _local(year, month, day, hour=0):
    return datetime(year, month, day, hour, tzinfo=ROME).astimezone(UTC)


def _utc(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


def _hass():
    return SimpleNamespace(config=SimpleNamespace(currency="EUR"))


@pytest.fixture
def recorder():
    """Patch the recorder API; ``added`` collects every write."""
    state = SimpleNamespace(last={}, added=[])
    instance = MagicMock()

    async def _executor(func, *args):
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
    if not rows:
        return None
    return max(rows, key=lambda row: row["start"])["sum"]


# ---------------------------------------------------------------------------
# tariff_scraper.py: PLACET offers, on the markup of the live page
# ---------------------------------------------------------------------------

_TOOLTIP = (
    '<span data-part="tooltip-root"><button data-part="tooltip-button" '
    'type="button" aria-label="Il PUN Index GME"><svg></svg></button></span>'
)


# Structure of https://octopusenergy.it/le-nostre-tariffe (2026-12-13), with
# classes, tooltips' text and SVG paths removed. *filler* stands for the SVG
# paths between the prices and the document links.
def _placet_variabile_html(filler: str = "") -> str:
    return (
        "<h2>PLACET Variabile Domestico</h2></div>"
        '<div data-part="card-root"><div><div><svg></svg>'
        "<span><strong>Luce</strong></span></div>"
        "<div><div><p><strong>Materia prima F1:</strong></p>"
        "<p><strong>Materia prima F23:</strong></p></div>"
        f"<div><div><p>PUN</p>{_TOOLTIP}<p>+ 0,130091 €/kWh</p></div>"
        f"<div><p>PUN</p>{_TOOLTIP}"
        "<p>+ <!-- -->0,109358<!-- --> <!-- -->€/kWh</p></div></div></div>"
        "<div><p><strong>Commercializzazione</strong></p>"
        "<div><p>16,67<!-- --> €/mese</p></div></div>"
        "<p>IVA e imposte escluse, perdite incluse.</p></div></div>"
        '<div data-part="card-root"><div><div><svg></svg>'
        "<span><strong>Gas</strong></span></div>"
        "<div><p><strong>Materia prima:</strong></p>"
        "<div><p>PSVDAm</p><p>+</p><p>0,327985 €/Smc</p></div></div>"
        "<div><p><strong>Commercializzazione</strong></p>"
        "<div><p>25<!-- --> €/mese</p></div></div>"
        "<p>IVA e imposte escluse.</p></div></div>"
        f'<div><svg><path d="{filler}"></path></svg>'
        '<a href="/files/PLACET_VARIABILE_GAS.pdf">CTE e Scheda Sintetica Gas</a>'
        '<a href="/files/PLACET_VARIABILE_LUCE.pdf">CTE e Scheda Sintetica Luce</a>'
        "</div></main>"
    )


_PLACET_FISSA_HTML = (
    "<h2>PLACET Fissa Domestico</h2></div>"
    '<div data-part="card-root"><div><div><svg></svg>'
    "<span><strong>Luce</strong></span></div>"
    "<div><p><strong>Materia prima:</strong></p><p>0,30 €/kWh</p></div>"
    "<div><p><strong>Commercializzazione</strong></p>"
    "<div><p>16,67<!-- --> €/mese</p></div></div></div></div>"
    '<div data-part="card-root"><div><div><svg></svg>'
    "<span><strong>Gas</strong></span></div>"
    "<div><p><strong>Materia prima:</strong></p><p>3,50 €/Smc</p></div>"
    "<div><p><strong>Commercializzazione</strong></p>"
    "<div><p>25<!-- --> €/mese</p></div></div></div></div>"
    '<a href="/files/PLACET_FISSA_GAS.pdf">CTE e Scheda Sintetica Gas</a>'
    '<a href="/files/PLACET_FISSA_LUCE.pdf">CTE e Scheda Sintetica Luce</a>'
)


class TestPlacetScraping:
    def test_variabile_f23_price_is_not_the_f1_price(self):
        """The F23 spread is read from the first price after its label: F1's.

        The page lists both labels first, then both prices, so the lazy regex
        after "Materia prima F23:" stops at the F1 price.
        """
        product = _extract_placet_products(_placet_variabile_html())["electricity"][0]

        assert product["params"]["consumptionCharge"] == "0,130091"
        assert product["params"]["consumptionChargeF2"] == "0,109358"
        assert product["params"]["consumptionChargeF3"] == "0,109358"

    def test_variabile_document_link_survives_a_long_block(self):
        """The last block is cut at 20,000 characters, before its links.

        On the live page the PLACET_VARIABILE_LUCE link is 23,942 characters
        after the heading (inline SVG paths), so the offer has no document.
        """
        html = _placet_variabile_html(filler="M0 0L1 1" * 3000)  # 24,000 chars
        product = _extract_placet_products(html)["electricity"][0]

        assert (
            product["termsAndConditionsUrl"]
            == "https://octopusenergy.it/files/PLACET_VARIABILE_LUCE.pdf"
        )

    def test_placet_gas_offers_are_extracted(self):
        """The gas card is never found: the split regex escapes ``\\s`` twice.

        ``r">\\\\s*Gas\\\\s*<"`` matches a literal backslash, so the PLACET gas
        offers of the page (3,50 €/Smc fixed, 25 €/month) never reach the gas
        public products.
        """
        gas = _extract_placet_products(_PLACET_FISSA_HTML)["gas"]

        assert [offer["code"] for offer in gas] == ["PLACET_FISSA_GAS"]
        assert gas[0]["params"]["consumptionCharge"] == "3,50"
        assert gas[0]["params"]["annualStandingCharge"] == "300.00"


# ---------------------------------------------------------------------------
# statistics.py: charging sessions
# ---------------------------------------------------------------------------


def _session(start, end, kwh, kind="SMART"):
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "energy_kwh": kwh,
        "type": kind,
    }


class TestChargingSessionInTheCursorHour:
    async def test_second_session_ending_in_the_same_hour_is_imported(self, recorder):
        """A session that ends in the hour of the last stored row is dropped.

        03:00-03:20 is imported (cursor 03:00). The car is plugged in again
        and charges 03:30-03:50: its last hour is 03:00, "not after the
        cursor", so its 2 kWh never reach the statistics.
        """
        stat_id = "octopus_energy_it:a_1_dev_1_smart_charging"
        device = {
            "id": "dev-1",
            "name": "Car",
            "chargingSessions": [_session(_utc(5, 3, 0), _utc(5, 3, 20), 1.0)],
        }
        importer = StatisticsImporter(_hass())
        with patch.object(stats_mod.dt_util, "utcnow", return_value=NOW):
            await importer.async_import_charging(
                "A-1", device, price=None, discount=0.0
            )
            assert _last_sum(recorder, stat_id) == 1.0

            device["chargingSessions"].append(
                _session(_utc(5, 3, 30), _utc(5, 3, 50), 2.0)
            )
            await importer.async_import_charging(
                "A-1", device, price=None, discount=0.0
            )

        assert _last_sum(recorder, stat_id) == pytest.approx(3.0)


# ---------------------------------------------------------------------------
# data_processor.py: next dispatch
# ---------------------------------------------------------------------------


class TestNextDispatch:
    async def test_next_dispatch_is_the_earliest_whatever_the_utc_offset(self):
        """Dispatches are sorted by their ISO strings, not by their instants.

        With two notations of the offset (two devices, or the night summer
        time ends) the text order differs from the time order and
        ``next_start`` is the later dispatch.
        """
        now = datetime(2026, 11, 5, 18, 0, tzinfo=UTC)
        early = {
            "start": "2026-11-06T00:30:00+01:00",
            "end": "2026-11-06T01:30:00+01:00",
        }
        late = {
            "start": "2026-11-06T00:00:00+00:00",
            "end": "2026-11-06T01:00:00+00:00",
        }
        api = MagicMock()
        api.fetch_bills = AsyncMock(return_value=[])
        api.last_fetched = MagicMock(return_value=None)
        data = {
            "account": {"id": "acc-001", "ledgers": [], "properties": []},
            "products": [],
            "gas_products": [],
            "devices": [],
            "plannedDispatches": [late, early],
            "completedDispatches": [],
        }

        with patch(
            "custom_components.octopus_energy_it.data_processor.utcnow",
            return_value=now,
        ):
            result = await process_api_data(data, "A-1", api, {})

        # 00:30+01:00 is 23:30 UTC, half an hour before the other dispatch.
        assert result["A-1"]["next_start"] == datetime(2026, 11, 5, 23, 30, tzinfo=UTC)
