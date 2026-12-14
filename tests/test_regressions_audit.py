"""Regression tests for the findings of the security audit (#63).

Each test names the issue it closes. Most of them feed the integration an
answer that the Kraken API or the tariff page would not normally give: the
integration must stay up, and keep what it knows to itself.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import logging
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
import voluptuous as vol

from custom_components.octopus_energy_it import (
    services as services_mod,
    statistics as statistics_mod,
    tariff_scraper,
)
from custom_components.octopus_energy_it.coordinator import (
    MAX_LOST_DEVICES,
    OctopusEnergyITDataUpdateCoordinator,
    update_device_reauth_issues,
    update_electricity_tariff_issue,
)
from custom_components.octopus_energy_it.data_processor import (
    _balances,
    _product_entry,
    process_api_data,
)
from custom_components.octopus_energy_it.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.octopus_energy_it.dispatch_history import (
    MAX_AHEAD,
    MAX_DISPATCHES,
    DispatchHistory,
)
from custom_components.octopus_energy_it.octopus_energy_it import (
    MAX_ANSWER_BYTES,
    MAX_DEVICES,
    MAX_PLANNED_DISPATCHES,
    OctopusEnergyIT,
    _GraphQLClient,
)
from custom_components.octopus_energy_it.sensor import (
    OctopusEVChargeStatusSensor,
    OctopusPublicTariffSensor,
    _build_sensors_for_account,
)
from custom_components.octopus_energy_it.statistics import (
    MAX_SESSION,
    StatisticsImporter,
    session_hours,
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


# ---------------------------------------------------------------------------
# #66: account number, POD, PDR and credentials stay out of the log
# ---------------------------------------------------------------------------


async def test_the_client_logs_a_failed_account_without_its_identifiers(caplog):
    """The client logged the account number and the PDR of a failed request whole."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    with (
        patch.object(api, "_request_partial", AsyncMock(return_value=(None, []))),
        patch.object(api, "ensure_token", AsyncMock(return_value=True)),
        caplog.at_level(logging.DEBUG),
    ):
        await api.fetch_all_data(ACCOUNT_NUMBER)
        await api.fetch_gas_meter_readings(ACCOUNT_NUMBER, "00881234567890")

    assert ACCOUNT_NUMBER[-4:] in caplog.text
    assert ACCOUNT_NUMBER not in caplog.text
    assert "00881234567890" not in caplog.text


def test_a_statistics_import_is_logged_without_the_account_number(caplog):
    """The import line named the statistic, and its name holds the account number."""
    importer = StatisticsImporter(MagicMock())
    row = {"start": datetime(2026, 12, 1, tzinfo=UTC), "state": 1.0, "sum": 1.0}
    with (
        patch.object(statistics_mod, "async_add_external_statistics"),
        caplog.at_level(logging.DEBUG),
    ):
        written = importer._write(
            f"octopus_energy_it:{ACCOUNT_NUMBER.lower()}_billed_cost",
            f"Octopus {ACCOUNT_NUMBER} billed electricity cost",
            [row],
            statistics_mod.Cursor(),
            unit="EUR",
            unit_class=None,
        )

    assert written == 1
    assert "Imported 1 rows" in caplog.text
    assert ACCOUNT_NUMBER not in caplog.text
    assert ACCOUNT_NUMBER.lower() not in caplog.text


async def test_the_coordinator_logs_and_names_itself_without_the_account_number(
    caplog,
):
    """``Failed to fetch data for account A-...`` was a WARNING, and the name held it."""
    api = MagicMock(
        auth_failed=False, fetch_account_bundle=AsyncMock(return_value=None)
    )
    coordinator = OctopusEnergyITDataUpdateCoordinator(
        MagicMock(),
        MagicMock(),
        api,
        [ACCOUNT_NUMBER],
        SimpleNamespace(data={}, async_request_refresh=AsyncMock()),
    )

    with caplog.at_level(logging.DEBUG), pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    assert "Failed to fetch data for account" in caplog.text
    assert ACCOUNT_NUMBER not in caplog.text
    assert ACCOUNT_NUMBER not in coordinator.name


def test_an_invalid_account_payload_is_logged_by_type_only(caplog):
    """The whole payload was logged when it was not a dictionary."""
    with caplog.at_level(logging.WARNING):
        process_api_data(
            {"account": ["IT001E12345678", "Via Roma 1"]}, ACCOUNT_NUMBER, MagicMock()
        )

    assert "Via Roma" not in caplog.text
    assert "IT001E12345678" not in caplog.text


async def test_a_login_error_that_quotes_the_credentials_is_scrubbed(caplog):
    """The Kraken message of a failed login was logged unchanged at ERROR."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    answer = {
        "errors": [
            {
                "message": "No user user@example.com with password s3cret-pw",
                "extensions": {"errorCode": "KT-CT-1138"},
            }
        ]
    }
    with (
        patch.object(api, "_execute_graphql", AsyncMock(return_value=answer)),
        caplog.at_level(logging.DEBUG),
    ):
        assert await api.login() is False

    assert "Login failed with code KT-CT-1138" in caplog.text
    assert "s3cret-pw" not in caplog.text
    assert "user@example.com" not in caplog.text


# ---------------------------------------------------------------------------
# #67: the diagnostics download holds no identifier of the customer
# ---------------------------------------------------------------------------

_ACCOUNT_SNAPSHOT = Path(__file__).parent / "fixtures" / "account_data_snapshot.json"
# Values of the snapshot that identify the customer, by what they are.
_IDENTIFIERS = {
    "account number": "1B2C3D4E",
    "POD": "IT001E00000000",
    "PDR": "00000000000000",
    "account id": '"1000"',
    "property id": "prop-1",
    "supply point id": "esp-1",
    "device id": "00000000-0000-0000-0000-000000000001",
    "integration device id": "ext-1",
    "device name": "My Car",
    "agreement id": "agr-2",
    "terms link": "https://example.com/",
}


async def test_diagnostics_of_a_whole_account_hold_no_identifier():
    """Redaction by key missed ``id``, device names and the copies of the terms link."""
    account = json.loads(_ACCOUNT_SNAPSHOT.read_text())
    account_number = account["account_number"]
    runtime = SimpleNamespace(
        api=SimpleNamespace(
            fetch_rate_limit_info=AsyncMock(return_value={}),
            fetch_electricity_measurements=AsyncMock(return_value=[]),
        ),
        coordinator=SimpleNamespace(
            last_update_success=True,
            update_interval="0:00:30",
            data={account_number: account},
        ),
        account_number=account_number,
        public_products_coordinator=SimpleNamespace(data={}),
    )
    entry = SimpleNamespace(data={"email": "user@example.com"}, runtime_data=runtime)

    result = await async_get_config_entry_diagnostics(None, entry)

    dumped = json.dumps(result)
    for what, value in _IDENTIFIERS.items():
        assert value in json.dumps(account), f"the snapshot has no {what}"
        assert value not in dumped, what
    data = result["accounts"]["account_1"]["data"]
    assert data["current_electricity_product"]["name"] == "Octopus Intelligent"
    assert data["devices"][0]["deviceType"] == "ELECTRIC_VEHICLES"


# ---------------------------------------------------------------------------
# #68: the bill PDF link is checked before the redirect, and reused
# ---------------------------------------------------------------------------


def _attachment_answer(url: str, valid_for: timedelta) -> dict:
    node = {
        "filename": "fattura.pdf",
        "temporaryUrl": url,
        "temporaryUrlExpiresAt": (datetime.now(UTC) + valid_for).isoformat(),
    }
    return {
        "data": {
            "account": {
                "bill": {"id": "103", "attachments": {"edges": [{"node": node}]}}
            }
        }
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/f.pdf",
        "javascript:alert(1)",
        "//example.com/f.pdf",
        "/local/f.pdf",
        "https:///f.pdf",
        "https://example.com/f.pdf\r\nSet-Cookie: a=b",
        12,
    ],
)
async def test_a_bill_pdf_link_that_is_not_https_is_not_passed_on(url, caplog):
    """The view redirected to whatever ``temporaryUrl`` held."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    answer = _attachment_answer(url, timedelta(hours=1))
    with (
        patch.object(api, "_execute_graphql", AsyncMock(return_value=answer)),
        caplog.at_level(logging.WARNING),
    ):
        assert await api.fetch_bill_attachment(ACCOUNT_NUMBER, "103") is None
    if url:
        assert "not an https address" in caplog.text
        assert ACCOUNT_NUMBER not in caplog.text


async def test_a_bill_pdf_link_is_reused_while_it_is_valid():
    """Every GET of the signed PDF link sent a request to Kraken."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    answer = _attachment_answer("https://example.com/f.pdf", timedelta(hours=1))
    execute = AsyncMock(return_value=answer)
    with patch.object(api, "_execute_graphql", execute):
        first = await api.fetch_bill_attachment(ACCOUNT_NUMBER, "103")
        again = await api.fetch_bill_attachment(ACCOUNT_NUMBER, "103")
        await api.fetch_bill_attachment(ACCOUNT_NUMBER, "104")

    assert first == again
    assert first["url"] == "https://example.com/f.pdf"
    assert execute.await_count == 2  # bill 103 once, bill 104 once


async def test_a_bill_pdf_link_about_to_expire_is_not_reused():
    """Every GET sent a request; reusing a link without this check would outlive it."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    answer = _attachment_answer("https://example.com/f.pdf", timedelta(minutes=5))
    execute = AsyncMock(return_value=answer)
    with patch.object(api, "_execute_graphql", execute):
        await api.fetch_bill_attachment(ACCOUNT_NUMBER, "103")
        await api.fetch_bill_attachment(ACCOUNT_NUMBER, "103")

    assert execute.await_count == 2


async def test_a_bill_without_pdf_is_not_asked_again_at_once():
    """Every GET of the signed link of a bill without PDF sent a request to Kraken."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    answer = {"data": {"account": {"bill": {"id": "103", "attachments": None}}}}
    execute = AsyncMock(return_value=answer)
    with patch.object(api, "_execute_graphql", execute):
        assert await api.fetch_bill_attachment(ACCOUNT_NUMBER, "103") is None
        assert await api.fetch_bill_attachment(ACCOUNT_NUMBER, "103") is None

    assert execute.await_count == 1


# ---------------------------------------------------------------------------
# #69: the client follows no redirect and reads an answer up to a size
# ---------------------------------------------------------------------------


class _Answer:
    """A streamed HTTP answer, like an aiohttp ``ClientResponse``."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body
        self.bytes_read = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def content(self):
        async def read(size: int = -1) -> bytes:
            chunk, self._body = self._body[:size], self._body[size:]
            self.bytes_read += len(chunk)
            return chunk

        return SimpleNamespace(read=read)

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(None, (), status=self.status)


def _client(answer: _Answer) -> tuple[_GraphQLClient, MagicMock]:
    session = MagicMock()
    session.post = MagicMock(return_value=answer)
    return _GraphQLClient("https://api.example/graphql/", session=session), session


async def test_the_client_asks_aiohttp_not_to_follow_redirects():
    """A 307 or 308 made aiohttp post the login body again to the new address."""
    client, session = _client(_Answer(200, b'{"data": {}}'))

    await client.execute_async("mutation { login }", {"password": "s3cret-pw"})

    assert session.post.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_a_redirect_answer_is_a_transport_error(status):
    """Guard: a redirect that is not followed must not be read as an answer."""
    client, _session = _client(_Answer(status, b'{"data": {"token": "x"}}'))

    with pytest.raises(aiohttp.ClientError, match="redirect"):
        await client.execute_async("query { ok }")


async def test_an_answer_over_the_size_limit_is_given_up():
    """``response.json()`` read and parsed a body of any size."""
    answer = _Answer(200, b" " * (MAX_ANSWER_BYTES * 2))
    client, _session = _client(answer)

    with pytest.raises(aiohttp.ClientError, match="larger"):
        await client.execute_async("query { ok }")
    assert answer.bytes_read == MAX_ANSWER_BYTES + 1


async def test_an_answer_at_the_size_limit_is_read():
    """Guard of the cap: the limit itself is allowed."""
    body = b'{"data": {"ok": 1}}'
    answer = _Answer(200, body + b" " * (MAX_ANSWER_BYTES - len(body)))
    client, _session = _client(answer)

    assert await client.execute_async("query { ok }") == {"data": {"ok": 1}}


# ---------------------------------------------------------------------------
# #70: sizes taken from an API answer have a limit
# ---------------------------------------------------------------------------

_NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _charge(start: datetime, end: datetime) -> dict:
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "energy_kwh": 10.0,
        "type": "SMART",
    }


def test_a_charging_session_of_years_is_booked_on_its_last_week():
    """A session that started in year 1 made one loop step per hour: millions."""
    endless = _charge(datetime(1, 1, 2, tzinfo=UTC), _NOW - timedelta(hours=1))

    hours = session_hours([endless], "SMART", None, now=_NOW)

    assert len(hours) == MAX_SESSION // timedelta(hours=1)
    assert sum(hours.values()) == pytest.approx(10.0)


def _planned(device: str, start: datetime, end: datetime) -> dict:
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "type": "SMART",
        "deltaKwh": -1.0,
        "meta": {"deviceId": device},
    }


def test_a_dispatch_that_ends_far_ahead_is_not_recorded():
    """A dispatch ending in year 9999 was stored and never old enough to drop."""
    history = DispatchHistory(MagicMock(), "entry-1")
    far = _planned("dev-1", _NOW, _NOW + MAX_AHEAD + timedelta(seconds=1))
    near = _planned("dev-1", _NOW + timedelta(hours=1), _NOW + MAX_AHEAD)

    history.record([far, near], _NOW)

    stored = history.query("dev-1", _NOW, _NOW + timedelta(days=4000))
    assert [item["start"] for item in stored] == [near["start"]]


def test_a_full_dispatch_history_records_nothing_new():
    """The history grew by every dispatch of every answer, with no limit."""
    history = DispatchHistory(MagicMock(), "entry-1")
    earlier = _NOW - timedelta(hours=1)
    real = _planned("dev-1", earlier, _NOW)
    history.record([real], earlier)
    flood = [
        _planned("dev-2", _NOW + timedelta(seconds=n), _NOW + timedelta(hours=1))
        for n in range(MAX_DISPATCHES + 50)
    ]

    history.record(flood, _NOW)
    assert history.record(flood, _NOW) is False  # nothing to save again

    window = (_NOW - timedelta(days=1), _NOW + timedelta(days=1))
    assert len(history.query("dev-1", *window)) == 1
    assert len(history.query("dev-2", *window)) == MAX_DISPATCHES - 1


async def test_a_stored_dispatch_that_ends_far_ahead_is_dropped():
    """A dispatch ending in year 9999, once stored, was never old enough to drop."""
    history = DispatchHistory(MagicMock(), "entry-1")
    far = (_NOW + MAX_AHEAD + timedelta(days=1)).isoformat()
    stored = {"device_id": "dev-1", "start": _NOW.isoformat(), "end": far}
    history._store.async_load = AsyncMock(return_value={"dispatches": [stored]})
    await history.async_load()

    assert history.record([], _NOW) is True

    assert history.query("dev-1", _NOW, _NOW + timedelta(days=4000)) == []


async def test_the_planned_dispatches_of_a_device_are_cut():
    """Every dispatch of an answer was kept and shown, whatever their number."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    plan = [{"start": f"s{n}"} for n in range(MAX_PLANNED_DISPATCHES + 5)]
    answer = {"flexPlannedDispatches": plan}
    with patch.object(api, "_request", AsyncMock(return_value=answer)):
        dispatches = await api.fetch_flex_planned_dispatches("dev-1")

    assert dispatches == plan[:MAX_PLANNED_DISPATCHES]


def test_lost_connection_times_are_kept_for_a_number_of_devices():
    """A device that left while its connection was lost stayed in the map for good."""
    lost_since = {
        f"gone-{n}": _NOW - timedelta(days=n + 1) for n in range(MAX_LOST_DEVICES)
    }
    device = {"id": "dev-1", "status": {"currentState": "LOST_CONNECTION"}}

    update_device_reauth_issues(MagicMock(), [device], lost_since, _NOW)

    assert len(lost_since) == MAX_LOST_DEVICES
    assert "dev-1" in lost_since
    assert f"gone-{MAX_LOST_DEVICES - 1}" not in lost_since  # the oldest


def _devices_answer(count: int) -> dict:
    return {"data": {"devices": [{"id": f"dev-{n}"} for n in range(count)]}}


async def test_the_device_list_of_an_answer_is_cut(caplog):
    """Every device of the answer cost a burst of requests, whatever their number."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    dispatches = AsyncMock(return_value=[])
    with (
        patch.object(
            api,
            "_execute_graphql",
            AsyncMock(return_value=_devices_answer(MAX_DEVICES + 30)),
        ),
        patch.object(api, "fetch_flex_planned_dispatches", dispatches),
        caplog.at_level(logging.WARNING),
    ):
        result = await api.fetch_all_data(ACCOUNT_NUMBER)

    assert len(result["devices"]) == MAX_DEVICES
    assert dispatches.await_count == MAX_DEVICES
    assert f"only the first {MAX_DEVICES} are used" in caplog.text
    assert ACCOUNT_NUMBER not in caplog.text


async def test_the_state_of_a_device_that_left_is_dropped():
    """Dispatches, request times and sessions stayed for every device id ever seen."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    for device_id in ("dev-0", "gone"):
        api._last_dispatches[device_id] = [{"start": "x"}]
        api._dispatches_requested_at[device_id] = 1.0
        api._charging_sessions.store(device_id, [{"id": 1}])
        api._sessions_backfilled.add(device_id)
    with (
        patch.object(
            api, "_execute_graphql", AsyncMock(return_value=_devices_answer(1))
        ),
        patch.object(api, "fetch_flex_planned_dispatches", AsyncMock(return_value=[])),
    ):
        await api.fetch_all_data(ACCOUNT_NUMBER)

    assert set(api._last_dispatches) == {"dev-0"}
    assert set(api._dispatches_requested_at) == {"dev-0"}
    assert api._sessions_backfilled == {"dev-0"}
    assert api._charging_sessions.last("gone") is None
    assert api._charging_sessions.last("dev-0") == [{"id": 1}]


async def test_an_answer_without_devices_keeps_the_state_of_the_known_ones():
    """Guard of the drop: one empty answer must not start the session history again."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    api._charging_sessions.store("dev-0", [{"id": 1}])
    api._sessions_backfilled.add("dev-0")
    with patch.object(
        api, "_execute_graphql", AsyncMock(return_value=_devices_answer(0))
    ):
        result = await api.fetch_all_data(ACCOUNT_NUMBER)

    assert result["devices"] == []
    assert api._sessions_backfilled == {"dev-0"}
    assert api._charging_sessions.last("dev-0") == [{"id": 1}]


async def test_a_device_id_that_is_not_text_does_not_fail_the_account():
    """Guard of the drop: an odd id is one bad device, not a failed update."""
    api = OctopusEnergyIT("user@example.com", "s3cret-pw")
    answer = {"data": {"devices": [{"id": ["x"]}, {"id": "dev-0"}]}}
    with (
        patch.object(api, "_execute_graphql", AsyncMock(return_value=answer)),
        patch.object(api, "fetch_flex_planned_dispatches", AsyncMock(return_value=[])),
    ):
        result = await api.fetch_all_data(ACCOUNT_NUMBER)

    assert result is not None
    assert len(result["devices"]) == 2


# ---------------------------------------------------------------------------
# #71: text of an API answer shown by the frontend
# ---------------------------------------------------------------------------


def test_a_device_name_cannot_put_markup_in_a_repair():
    """The device name went into the Markdown of the repair description as it was."""
    ir.async_create_issue.reset_mock()
    device = {
        "id": "dev-1",
        "name": "Car](https://evil.example) ![x](https://evil.example/p.png)\n# "
        + "A" * 500,
        "status": {"current": "LIVE", "currentState": "AUTHENTICATION_FAILED"},
        "reAuthenticationState": {"isEligible": True},
    }

    raised = update_device_reauth_issues(MagicMock(), [device], {}, _NOW)

    assert raised == {"device_reauthentication_dev-1"}
    shown = ir.async_create_issue.call_args.kwargs["translation_placeholders"]["device"]
    assert shown.startswith("Car\\]\\(https\\://evil\\.example\\) \\!\\[x\\]")
    assert "\n" not in shown
    assert len(shown.replace("\\", "")) <= 40


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("https://evil.example/login", "https\\://evil\\.example/login"),
        ("www.evil.example", "www\\.evil\\.example"),
        ("a@evil.example", "a\\@evil\\.example"),
        ("  \u200b ", "dev-1"),
        (None, "dev-1"),
        ("Auto di Anna", "Auto di Anna"),
    ],
)
def test_a_device_name_that_is_an_address_is_not_a_link_in_a_repair(name, shown):
    """A bare address as device name became a link in the repair description."""
    ir.async_create_issue.reset_mock()
    device = {
        "id": "dev-1",
        "name": name,
        "status": {"currentState": "AUTHENTICATION_FAILED"},
    }

    update_device_reauth_issues(MagicMock(), [device], {}, _NOW)

    placeholders = ir.async_create_issue.call_args.kwargs["translation_placeholders"]
    assert placeholders == {"device": shown}


def test_an_account_number_cannot_put_markup_in_a_repair():
    """The account number of the answer went into the repair description as it was."""
    ir.async_create_issue.reset_mock()

    update_electricity_tariff_issue(MagicMock(), "A-1 [x](javascript:alert(1))", False)

    shown = ir.async_create_issue.call_args.kwargs["translation_placeholders"]
    assert shown == {"account_number": "A-1 \\[x\\]\\(javascript\\:alert\\(1\\)\\)"}


@pytest.mark.parametrize(
    ("link", "published"),
    [
        ("https://octopusenergy.it/terms.pdf", "https://octopusenergy.it/terms.pdf"),
        ("http://octopusenergy.it/terms.pdf", "http://octopusenergy.it/terms.pdf"),
        ("javascript:alert(1)", None),
        ("data:text/html,<script>alert(1)</script>", None),
        ("/terms.pdf", None),
        (None, None),
    ],
)
def test_a_terms_link_is_published_only_when_it_is_a_web_address(link, published):
    """``terms_url`` held ``termsAndConditionsUrl`` whatever its scheme."""
    code = "000129ESFML88XXXXXXXXOCTOFIXv187"
    product = {
        "code": code,
        "fullName": "Octopus Fissa 12M",
        "params": {"consumptionCharge": "0.1958"},
        "termsAndConditionsUrl": link,
    }
    sensor = OctopusPublicTariffSensor(
        MagicMock(data={"electricity": [product]}),
        product_code=code,
        source="electricity",
        device_identifier="octopus_public_tariffs",
        product_name="Octopus Fissa 12M",
    )
    assert sensor.extra_state_attributes["terms_url"] == published

    agreement = {"id": "agr-1", "product": {"code": "X", "termsAndConditionsUrl": link}}
    assert (
        _product_entry({}, agreement, "electricity")["termsAndConditionsUrl"]
        == published
    )


# ---------------------------------------------------------------------------
# #72: the actions on the contract are for administrators
# ---------------------------------------------------------------------------


def test_the_actions_on_the_contract_are_registered_for_administrators():
    """Any user of Home Assistant could send a gas reading and get a bill link."""
    async_register_admin_service.reset_mock()
    hass = MagicMock()

    services_mod.async_setup_services(hass)

    admin = {call.args[2] for call in async_register_admin_service.call_args_list}
    assert admin == {"submit_gas_reading", "get_bill_pdf"}
    every = {call.args[1] for call in hass.services.async_register.call_args_list}
    assert every == admin | {
        "set_device_preferences",
        "boost_charge",
        "get_dispatch_history",
    }


def test_a_gas_reading_has_an_upper_limit():
    """The reading sent to Octopus had no upper bound."""
    schema = services_mod.SUBMIT_GAS_READING_SCHEMA
    assert schema({"reading": services_mod.MAX_GAS_READING})["reading"] == 99_999_999
    with pytest.raises(vol.Invalid):
        schema({"reading": services_mod.MAX_GAS_READING + 1})


# ---------------------------------------------------------------------------
# #73: the agent workflow does not work on a pull request from a fork
# ---------------------------------------------------------------------------


def test_the_mention_job_refuses_a_fork_before_it_checks_code_out():
    """The job ran the agent, with a write token, on a pull request from any fork."""
    workflow = Path(__file__).parent.parent / ".github" / "workflows" / "claude.yaml"
    mention = workflow.read_text().split("\n  mention:\n")[1]

    gate = mention.index("isCrossRepository")
    assert 'if [ "$from_fork" != "false" ]' in mention  # closed when unreadable
    assert gate < mention.index("actions/checkout")
    assert gate < mention.index("claude-code-action")
