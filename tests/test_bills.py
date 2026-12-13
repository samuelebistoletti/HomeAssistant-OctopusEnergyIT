"""Tests for the bills: parsing, API client, sensors, event, PDF service and view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest
import voluptuous as vol

from custom_components.octopus_energy_it import (
    bill_pdf as bill_pdf_mod,
    octopus_energy_it as client_mod,
    sensor as sensor_mod,
    services as services_mod,
)
from custom_components.octopus_energy_it.bills import (
    find_bill,
    find_bill_by_id,
    parse_bill,
    previous_year_monthly,
    process_bills,
    year_over_year,
)
from custom_components.octopus_energy_it.event import OctopusNewBillEvent
from custom_components.octopus_energy_it.octopus_energy_it import (
    OctopusEnergyIT,
    OctopusEnergyITConnectionError,
)
from custom_components.octopus_energy_it.sensor import (
    OctopusAmountToPaySensor,
    OctopusBilledThisYearSensor,
    OctopusLastBillSensor,
)

ACCOUNT = "A-1B2C3D4E"


def _charge(posted, start, end, quantity, unit, gross, usage, supply, net=None):
    return {
        "__typename": "BillCharge",
        "postedDate": posted,
        "title": "Gas" if unit == "Smc" else "Electricity",
        "reasonCode": "",
        "amounts": {"net": net or gross, "tax": 0, "gross": gross},
        "consumption": {
            "startDate": start,
            "endDate": end,
            "quantity": quantity,
            "unit": unit,
            "usageCost": usage,
            "supplyCharge": supply,
        },
    }


def _credit(posted, gross, reason, title="Gas"):
    return {
        "__typename": "BillCredit",
        "postedDate": posted,
        "title": title,
        "reasonCode": reason,
        "amounts": {"net": gross, "tax": 0, "gross": gross},
    }


def _bill(bill_id, number, issued, start, end, transactions, **extra):
    node = {
        "__typename": "PeriodBasedDocumentType",
        "id": bill_id,
        "billType": "STATEMENT",
        "fromDate": start,
        "toDate": end,
        "issuedDate": issued,
        "attachments": {"edges": [{"node": {"filename": f"fattura-{bill_id}.pdf"}}]},
        "identifier": number,
        "isAnnulled": False,
        "totalCharges": {"grossTotal": 0, "taxTotal": 0},
        "totalCredits": {"grossTotal": 0},
        "documentDebtPosition": None,
        "transactions": {"edges": [{"node": tx} for tx in transactions]},
    }
    node.update(extra)
    return node


# Modelled on real Italian bills: the November gas bill re-bills October (an
# estimated reading replaced by a real one), reversing the old charge.
GAS_SEP = _bill(
    "101",
    "KG-26-1B2C3D4E-010",
    "2026-10-10",
    "2026-09-01",
    "2026-09-30",
    [_charge("2026-09-30", "2026-09-01", "2026-09-30", "0", "Smc", 1332, 0, 1332)],
    totalCharges={"grossTotal": 1332, "taxTotal": 240},
    documentDebtPosition={
        "dueDate": "2026-11-01",
        "expectedAmount": 1332,
        "remainingAmount": 0,
    },
)
GAS_OCT = _bill(
    "102",
    "KG-26-1B2C3D4E-011",
    "2026-11-11",
    "2026-10-01",
    "2026-10-31",
    [
        _charge(
            "2026-10-31", "2026-10-01", "2026-10-31", "1.0000", "Smc", 1410, 63, 1347
        )
    ],
    totalCharges={"grossTotal": 1410, "taxTotal": 249},
    documentDebtPosition={
        "dueDate": "2026-12-01",
        "expectedAmount": 1410,
        "remainingAmount": 0,
    },
)
GAS_NOV = _bill(
    "103",
    "KG-26-1B2C3D4E-012",
    "2026-12-11",
    "2026-11-01",
    "2026-11-30",
    [
        _charge(
            "2026-11-30", "2026-11-01", "2026-11-30", "9.0000", "Smc", 1901, 569, 1332
        ),
        {
            "__typename": "BillPayment",
            "postedDate": "2026-11-02",
            "title": "Direct debit",
            "reasonCode": "",
            "amounts": {"net": 1332, "tax": 0, "gross": 1332},
        },
        _charge(
            "2026-11-01", "2026-10-01", "2026-10-31", "2.0000", "Smc", 1500, 150, 1350
        ),
        _credit("2026-11-01", 1410, "REVERSED_ACCOUNT_CHARGE"),
    ],
    totalCharges={"grossTotal": 3401, "taxTotal": 541},
    totalCredits={"grossTotal": 1410},
    documentDebtPosition={
        "dueDate": "2026-12-31",
        "expectedAmount": 3401,
        "remainingAmount": 1991,
    },
)
ELECTRICITY_OCT = _bill(
    "201",
    "KE-26-1B2C3D4E-011",
    "2026-11-17",
    "2026-10-01",
    "2026-10-31",
    [
        _charge(
            "2026-10-31",
            "2026-10-01",
            "2026-10-31",
            "499.0000",
            "kWh",
            11963,
            10113,
            871,
        ),
        _credit("2026-10-01", 3000, "REFERRAL_REWARD", title="Referral"),
        {
            "__typename": "BillCharge",
            "postedDate": "2026-10-31",
            "title": "Canone RAI",
            "reasonCode": "TELEVISION_FEE",
            "amounts": {"net": 900, "tax": 0, "gross": 900},
        },
        {
            "__typename": "BillCharge",
            "postedDate": "2026-10-31",
            "title": "Energy",
            "reasonCode": "ENERGY",
            "amounts": {"net": 200, "tax": 20, "gross": 220},
        },
    ],
    totalCharges={"grossTotal": 13083, "taxTotal": 1088},
    totalCredits={"grossTotal": 3000},
    documentDebtPosition={
        "dueDate": "2026-12-07",
        "expectedAmount": 13083,
        "remainingAmount": 0,
    },
)
ANNULLED = _bill(
    "202",
    "KE-26-1B2C3D4E-012",
    "2026-12-01",
    "2026-11-01",
    "2026-11-30",
    [_charge("2026-11-30", "2026-11-01", "2026-11-30", "999", "kWh", 99999, 1, 1)],
    isAnnulled=True,
)
RAW_BILLS = [GAS_NOV, ANNULLED, ELECTRICITY_OCT, GAS_OCT, GAS_SEP]


class TestParseBill:
    def test_bill_fields_and_own_period_consumption(self):
        bill = parse_bill(GAS_NOV)
        assert bill["number"] == "KG-26-1B2C3D4E-012"
        assert bill["commodity"] == "gas"
        assert bill["amount"] == 19.91  # charges minus credits
        assert bill["charges"] == 34.01
        assert bill["credits"] == 14.1
        assert bill["vat"] == 5.41
        # The re-billed October charge is outside the bill period.
        assert bill["consumption"] == 9.0
        assert bill["unit"] == "Smc"
        assert bill["energy_cost"] == 5.69
        assert bill["fixed_cost"] == 13.32
        assert bill["unit_price"] == round(19.01 / 9, 4)
        assert bill["due_date"] == "2026-12-31"
        assert bill["amount_remaining"] == 19.91
        assert bill["has_pdf"] is True

    def test_commodity_from_number_without_consumption(self):
        raw = _bill("9", "KE-26-X-001", "2026-01-01", "2025-12-01", "2025-12-31", [])
        assert parse_bill(raw)["commodity"] == "electricity"
        assert parse_bill(raw)["consumption"] is None
        assert parse_bill(raw)["unit_price"] is None


class TestProcessBills:
    def test_groups_by_supply_newest_first(self):
        result = process_bills(RAW_BILLS)
        assert set(result) == {"gas", "electricity"}
        gas = result["gas"]
        assert gas["latest"]["number"] == "KG-26-1B2C3D4E-012"
        assert [b["number"] for b in gas["bills"]] == [
            "KG-26-1B2C3D4E-012",
            "KG-26-1B2C3D4E-011",
            "KG-26-1B2C3D4E-010",
        ]

    def test_annulled_bills_are_skipped(self):
        electricity = process_bills(RAW_BILLS)["electricity"]
        assert electricity["latest"]["number"] == "KE-26-1B2C3D4E-011"
        assert [b["id"] for b in electricity["bills"]] == ["201"]

    def test_amount_to_pay_and_due_date(self):
        result = process_bills(RAW_BILLS)
        assert result["gas"]["amount_to_pay"] == 19.91
        assert result["gas"]["due_date"] == "2026-12-31"
        assert result["gas"]["unpaid_bills"] == ["KG-26-1B2C3D4E-012"]
        assert result["electricity"]["amount_to_pay"] == 0.0
        assert result["electricity"]["due_date"] is None

    def test_amount_to_pay_unknown_without_payment_position(self):
        raw = _bill("9", "KE-26-X-001", "2026-01-01", "2025-12-01", "2025-12-31", [])
        assert process_bills([raw])["electricity"]["amount_to_pay"] is None

    def test_rebilled_month_keeps_the_latest_charge(self):
        months = {m["month"]: m for m in process_bills(RAW_BILLS)["gas"]["monthly"]}
        assert list(months) == ["2026-09-01", "2026-10-01", "2026-11-01"]
        assert months["2026-10-01"]["consumption"] == 2.0
        assert months["2026-10-01"]["cost"] == 15.0
        assert months["2026-10-01"]["bill_number"] == "KG-26-1B2C3D4E-012"

    def test_energy_lines_without_consumption_count_but_tv_fee_does_not(self):
        (october,) = process_bills(RAW_BILLS)["electricity"]["monthly"]
        assert october["cost"] == round(119.63 + 2.20, 2)
        assert october["consumption"] == 499.0

    def test_empty_or_missing(self):
        assert process_bills(None) == {}
        assert process_bills([None, {}]) == {}

    def test_find_bill(self):
        supplies = process_bills(RAW_BILLS)
        assert find_bill(supplies, None, None)["number"] == "KG-26-1B2C3D4E-012"
        assert find_bill(supplies, None, "electricity")["id"] == "201"
        assert find_bill(supplies, "KG-26-1B2C3D4E-010", None)["id"] == "101"
        assert find_bill(supplies, "KG-26-1B2C3D4E-010", "electricity") is None
        assert find_bill_by_id(supplies, "102")["number"] == "KG-26-1B2C3D4E-011"
        assert find_bill_by_id(supplies, "999") is None


def _month(month, cost, consumption=None, fixed=None, unit="kWh"):
    return {
        "month": month,
        "cost": cost,
        "consumption": consumption,
        "fixed_cost": fixed,
        "unit": unit,
    }


class TestYearOverYear:
    def test_year_to_date_against_the_same_months(self):
        monthly = [
            _month("2025-01-01", 100.0, 400.0, 10.0),
            _month("2025-02-01", 80.0, 300.0, 10.0),
            _month("2025-03-01", 70.0, 250.0, 10.0),
            _month("2025-12-01", 90.0, 350.0, 10.0),
            _month("2026-01-01", 110.0, 380.0, 12.0),
            _month("2026-02-01", 100.0, 320.0, 12.0),
        ]
        result = year_over_year(monthly)
        assert result["year"] == 2026
        assert result["months"] == [1, 2]
        assert result["compared_months"] == [1, 2]
        assert result["cost"] == 210.0
        assert result["consumption"] == 700.0
        assert result["unit"] == "kWh"
        # Only January and February of 2025, not March or December.
        assert result["previous_year_cost"] == 180.0
        assert result["previous_year_consumption"] == 700.0
        assert result["cost_change_pct"] == round(30 / 180 * 100, 1)
        assert result["consumption_change_pct"] == 0.0
        assert result["variable_unit_price"] == round((210 - 24) / 700, 4)
        assert result["previous_year_variable_unit_price"] == round(160 / 700, 4)
        # Mar 2025 to Feb 2026: four of the twelve months are billed.
        assert result["last_12_months_count"] == 4
        assert result["last_12_months_cost"] == 70.0 + 90.0 + 110.0 + 100.0
        assert result["last_12_months_consumption"] == 1300.0

    def test_contract_started_mid_year_has_no_comparison(self):
        monthly = [
            _month("2026-07-01", 50.0, 200.0, 10.0),
            _month("2026-08-01", 60.0, 220.0, 10.0),
        ]
        result = year_over_year(monthly)
        assert result["cost"] == 110.0
        assert result["compared_months"] == []
        assert result["previous_year_cost"] is None
        assert result["cost_change_pct"] is None
        assert result["consumption_change_pct"] is None
        assert result["previous_year_variable_unit_price"] is None
        assert result["last_12_months_count"] == 2

    def test_missing_months_are_left_out_of_the_change(self):
        monthly = [
            _month("2025-01-01", 100.0, 400.0),
            _month("2025-03-01", 50.0, 200.0),
            _month("2026-01-01", 120.0, 400.0),
            _month("2026-02-01", 90.0, 300.0),  # February 2025 not billed
            _month("2026-03-01", 40.0, None),  # consumption missing
        ]
        result = year_over_year(monthly)
        assert result["months"] == [1, 2, 3]
        assert result["compared_months"] == [1, 3]
        assert result["cost"] == 250.0
        assert result["previous_year_cost"] == 150.0
        # Cost compared on January and March: 160 against 150.
        assert result["cost_change_pct"] == round(10 / 150 * 100, 1)
        # Consumption compared on January only (March 2026 has none).
        assert result["consumption_change_pct"] == 0.0
        # Months without consumption are left out of the unit price.
        assert result["variable_unit_price"] == round(210 / 700, 4)

    def test_year_is_the_one_of_the_latest_billed_month(self):
        result = year_over_year([_month("2025-12-01", 10.0, 1.0)])
        assert result["year"] == 2025
        assert result["months"] == [12]

    def test_empty(self):
        assert year_over_year([]) is None
        assert year_over_year([{"month": None, "cost": 1.0}]) is None
        assert previous_year_monthly([]) == []

    def test_rebilled_month_uses_the_latest_charge(self):
        comparison = process_bills(RAW_BILLS)["gas"]["comparison"]
        assert comparison["months"] == [9, 10, 11]
        # October counts once, at its re-billed cost (15.0).
        assert comparison["cost"] == round(13.32 + 15.0 + 19.01, 2)
        assert comparison["consumption"] == 11.0

    def test_previous_year_series_moves_months_forward(self):
        monthly = [
            _month("2025-01-01", 100.0, 400.0),
            _month("2025-02-01", 80.0, 300.0),
            _month("2025-06-01", 60.0, 200.0),
            _month("2026-01-01", 110.0, 380.0),
            _month("2026-02-01", 100.0, 320.0),
        ]
        shifted = previous_year_monthly(monthly)
        # June 2025 would land in June 2026, after the latest bill: dropped.
        assert [m["month"] for m in shifted] == ["2026-01-01", "2026-02-01"]
        assert [m["cost"] for m in shifted] == [100.0, 80.0]
        assert monthly[0]["month"] == "2025-01-01"  # input untouched


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------


def _api():
    api = OctopusEnergyIT("a@example.com", "pw")
    api._token_manager.set_token("tok", expiry=4102444800)
    return api


def _page(nodes, cursor=None):
    return {
        "data": {
            "account": {
                "bills": {
                    "pageInfo": {
                        "hasNextPage": cursor is not None,
                        "endCursor": cursor,
                    },
                    "edges": [{"node": node} for node in nodes],
                }
            }
        }
    }


class TestFetchBills:
    async def test_reads_every_page_and_caches(self):
        api = _api()
        execute = AsyncMock(side_effect=[_page([GAS_NOV], "c1"), _page([GAS_OCT])])
        with patch.object(api, "_execute_graphql", new=execute):
            assert await api.fetch_bills(ACCOUNT) == [GAS_NOV, GAS_OCT]
            assert await api.fetch_bills(ACCOUNT) == [GAS_NOV, GAS_OCT]
        assert execute.await_count == 2
        assert execute.await_args_list[1].kwargs["variables"]["after"] == "c1"

    async def test_refreshes_after_bills_refresh(self):
        api = _api()
        execute = AsyncMock(side_effect=[_page([GAS_OCT]), _page([GAS_NOV, GAS_OCT])])
        with patch.object(api, "_execute_graphql", new=execute):
            await api.fetch_bills(ACCOUNT)
            api._bills[ACCOUNT] = (0.0, api._bills[ACCOUNT][1])
            assert await api.fetch_bills(ACCOUNT) == [GAS_NOV, GAS_OCT]

    async def test_error_keeps_cached_bills_and_retries_sooner(self):
        api = _api()
        failure = {"errors": [{"message": "boom"}]}
        execute = AsyncMock(side_effect=[_page([GAS_OCT]), failure])
        with patch.object(api, "_execute_graphql", new=execute):
            await api.fetch_bills(ACCOUNT)
            api._bills[ACCOUNT] = (0.0, api._bills[ACCOUNT][1])
            assert await api.fetch_bills(ACCOUNT) == [GAS_OCT]
        fetched_at = api._bills[ACCOUNT][0]
        now = datetime.now(UTC).timestamp()
        assert now - fetched_at == pytest.approx(
            client_mod.BILLS_REFRESH - client_mod.READINGS_REFRESH, abs=5
        )

    async def test_error_without_cache_returns_none(self):
        api = _api()
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)):
            assert await api.fetch_bills(ACCOUNT) is None


class TestFetchBillAttachment:
    async def test_returns_the_pdf_link(self):
        api = _api()
        response = {
            "data": {
                "account": {
                    "bill": {
                        "id": "103",
                        "attachments": {
                            "edges": [
                                {
                                    "node": {
                                        "filename": "fattura.pdf",
                                        "temporaryUrl": "https://example.com/f.pdf",
                                        "temporaryUrlExpiresAt": "2026-12-13T18:49:19+01:00",
                                    }
                                }
                            ]
                        },
                    }
                }
            }
        }
        execute = AsyncMock(return_value=response)
        with patch.object(api, "_execute_graphql", new=execute):
            result = await api.fetch_bill_attachment(ACCOUNT, "103", "STATEMENT")
        assert result == {
            "filename": "fattura.pdf",
            "url": "https://example.com/f.pdf",
            "expires_at": "2026-12-13T18:49:19+01:00",
        }
        assert execute.await_args.kwargs["variables"] == {
            "accountNumber": ACCOUNT,
            "billId": "103",
            "billType": "STATEMENT",
        }

    async def test_no_pdf(self):
        api = _api()
        response = {"data": {"account": {"bill": {"id": "1", "attachments": None}}}}
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            assert await api.fetch_bill_attachment(ACCOUNT, "1") is None

    async def test_errors(self):
        api = _api()
        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)),
            pytest.raises(OctopusEnergyITConnectionError),
        ):
            await api.fetch_bill_attachment(ACCOUNT, "1")
        refused = {
            "data": {"account": {"bill": None}},
            "errors": [{"message": "nope", "extensions": {"errorCode": "KT-CT-1"}}],
        }
        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=refused)),
            pytest.raises(client_mod.OctopusEnergyITRequestError),
        ):
            await api.fetch_bill_attachment(ACCOUNT, "1")


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------


def _coordinator(raw_bills=RAW_BILLS):
    return SimpleNamespace(
        data={ACCOUNT: {"bills": process_bills(raw_bills)}},
        last_update_success=True,
        config_entry=SimpleNamespace(entry_id="entry-1"),
    )


class TestBillSensors:
    def test_last_bill_sensor(self):
        sensor = OctopusLastBillSensor(ACCOUNT, _coordinator(), "gas")
        sensor.hass = MagicMock()
        assert sensor._attr_unique_id == f"octopus_{ACCOUNT}_gas_last_bill"
        assert sensor._attr_translation_key == "gas_last_bill"
        assert sensor.native_value == 19.91
        attributes = sensor.extra_state_attributes
        assert attributes["number"] == "KG-26-1B2C3D4E-012"
        assert attributes["due_date"] == "2026-12-31"
        assert attributes["consumption"] == 9.0
        assert attributes["pdf_url"] == (
            f"/api/octopus_energy_it/bill_pdf/entry-1/{ACCOUNT}/103?authSig=x"
        )
        assert [b["number"] for b in attributes["recent_bills"]] == [
            "KG-26-1B2C3D4E-012",
            "KG-26-1B2C3D4E-011",
            "KG-26-1B2C3D4E-010",
        ]
        assert attributes["recent_bills"][2]["pdf_url"] == (
            f"/api/octopus_energy_it/bill_pdf/entry-1/{ACCOUNT}/101?authSig=x"
        )
        assert "recent_bills" in sensor._unrecorded_attributes

    def test_pdf_link_is_signed_again_only_when_needed(self):
        sensor = OctopusLastBillSensor(ACCOUNT, _coordinator(), "gas")
        sensor.hass = MagicMock()
        now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
        with (
            patch.object(sensor_mod, "utcnow", return_value=now),
            patch.object(
                sensor_mod,
                "signed_bill_pdf_path",
                side_effect=lambda _h, _e, _a, bill_id: f"link-{bill_id}",
            ) as sign,
        ):
            assert sensor.extra_state_attributes["pdf_url"] == "link-103"
            assert sensor.extra_state_attributes["pdf_url"] == "link-103"
            # One signature per listed bill, none on the second read.
            assert sign.call_count == 3
        later = now + bill_pdf_mod.BILL_PDF_RENEW
        with (
            patch.object(sensor_mod, "utcnow", return_value=later),
            patch.object(sensor_mod, "signed_bill_pdf_path", return_value="link-2"),
        ):
            assert sensor.extra_state_attributes["pdf_url"] == "link-2"

    def test_amount_to_pay_sensor(self):
        sensor = OctopusAmountToPaySensor(ACCOUNT, _coordinator(), "gas")
        assert sensor._attr_unique_id == f"octopus_{ACCOUNT}_gas_amount_to_pay"
        assert sensor.native_value == 19.91
        assert sensor.extra_state_attributes == {
            "due_date": "2026-12-31",
            "unpaid_bills": ["KG-26-1B2C3D4E-012"],
        }

    def test_billed_this_year_sensor(self):
        sensor = OctopusBilledThisYearSensor(ACCOUNT, _coordinator(), "gas")
        assert sensor._attr_unique_id == f"octopus_{ACCOUNT}_gas_billed_this_year"
        assert sensor._attr_translation_key == "gas_billed_this_year"
        assert sensor.native_value == 47.33
        attributes = sensor.extra_state_attributes
        assert attributes["year"] == 2026
        assert attributes["consumption"] == 11.0
        assert attributes["cost_change_pct"] is None
        assert attributes["last_12_months_count"] == 3
        empty = OctopusBilledThisYearSensor(ACCOUNT, _coordinator([]), "gas")
        assert empty.native_value is None
        assert empty.extra_state_attributes["year"] is None

    def test_builder_creates_bill_sensors(self):
        coordinator = _coordinator()
        sensors = sensor_mod._build_sensors_for_account(
            ACCOUNT, coordinator, coordinator.data[ACCOUNT]
        )
        assert {s._attr_unique_id for s in sensors} == {
            f"octopus_{ACCOUNT}_gas_last_bill",
            f"octopus_{ACCOUNT}_gas_amount_to_pay",
            f"octopus_{ACCOUNT}_gas_billed_this_year",
            f"octopus_{ACCOUNT}_electricity_last_bill",
            f"octopus_{ACCOUNT}_electricity_amount_to_pay",
            f"octopus_{ACCOUNT}_electricity_billed_this_year",
        }


class TestNewBillEvent:
    def _event(self, raw_bills, last_state=None):
        coordinator = _coordinator(raw_bills)
        event = OctopusNewBillEvent(ACCOUNT, coordinator)
        event.hass = None
        event.async_get_last_state = AsyncMock(return_value=last_state)
        return event, coordinator

    async def test_existing_bills_are_the_baseline(self):
        event, _ = self._event(RAW_BILLS)
        with patch(
            "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
            new=AsyncMock(),
            create=True,
        ):
            await event.async_added_to_hass()
        assert getattr(event, "triggered", []) == []

    async def test_new_bill_fires(self):
        event, coordinator = self._event([GAS_OCT, GAS_SEP])
        event._check_new_bills()
        coordinator.data[ACCOUNT]["bills"] = process_bills(RAW_BILLS)
        event._check_new_bills()
        fired = [attrs["number"] for _type, attrs in event.triggered]
        assert fired == ["KE-26-1B2C3D4E-011", "KG-26-1B2C3D4E-012"]
        assert event.triggered[-1][1]["amount"] == 19.91
        assert event.triggered[-1][1]["commodity"] == "gas"
        event._check_new_bills()
        assert len(event.triggered) == 2

    async def test_bills_issued_after_the_restored_event_fire(self):
        last = SimpleNamespace(attributes={"issued_date": "2026-11-11"})
        event, _ = self._event(RAW_BILLS, last_state=last)
        with patch(
            "homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass",
            new=AsyncMock(),
            create=True,
        ):
            await event.async_added_to_hass()
        assert [attrs["number"] for _type, attrs in event.triggered] == [
            "KE-26-1B2C3D4E-011",
            "KG-26-1B2C3D4E-012",
        ]

    def test_no_bills_yet_waits(self):
        event, coordinator = self._event([])
        event._check_new_bills()
        assert event._known is None
        coordinator.data[ACCOUNT]["bills"] = process_bills([GAS_SEP])
        event._check_new_bills()
        assert event._known == {"101"}
        assert getattr(event, "triggered", []) == []


# ---------------------------------------------------------------------------
# get_bill_pdf service and PDF view
# ---------------------------------------------------------------------------

ATTACHMENT = {
    "filename": "fattura.pdf",
    "url": "https://example.com/f.pdf",
    "expires_at": "2026-12-13T18:49:19+01:00",
}


def _runtime(api):
    return SimpleNamespace(api=api, coordinator=_coordinator())


def _hass_with(runtime, state=ConfigEntryState.LOADED):
    entry = SimpleNamespace(
        state=state, runtime_data=runtime, domain="octopus_energy_it"
    )
    hass = MagicMock()
    hass.config_entries.async_entries = MagicMock(return_value=[entry])
    hass.config_entries.async_get_entry = MagicMock(return_value=entry)
    return hass


class TestGetBillPdfService:
    def test_schema(self):
        assert services_mod.GET_BILL_PDF_SCHEMA({}) == {}
        with pytest.raises(vol.Invalid):
            services_mod.GET_BILL_PDF_SCHEMA({"commodity": "water"})

    async def test_latest_bill(self):
        api = SimpleNamespace(fetch_bill_attachment=AsyncMock(return_value=ATTACHMENT))
        hass = _hass_with(_runtime(api))
        result = await services_mod._async_get_bill_pdf(
            SimpleNamespace(hass=hass, data={"commodity": "electricity"})
        )
        api.fetch_bill_attachment.assert_awaited_once_with(ACCOUNT, "201", "STATEMENT")
        assert result == {
            "account_number": ACCOUNT,
            "bill_number": "KE-26-1B2C3D4E-011",
            "commodity": "electricity",
            "issued_date": "2026-11-17",
            **ATTACHMENT,
        }

    async def test_unknown_bill(self):
        api = SimpleNamespace(fetch_bill_attachment=AsyncMock())
        hass = _hass_with(_runtime(api))
        with pytest.raises(ServiceValidationError) as err:
            await services_mod._async_get_bill_pdf(
                SimpleNamespace(hass=hass, data={"bill_number": "KE-00"})
            )
        assert err.value.translation_key == "bill_not_found"

    async def test_bill_without_pdf(self):
        api = SimpleNamespace(fetch_bill_attachment=AsyncMock(return_value=None))
        hass = _hass_with(_runtime(api))
        with pytest.raises(HomeAssistantError) as err:
            await services_mod._async_get_bill_pdf(SimpleNamespace(hass=hass, data={}))
        assert err.value.translation_key == "bill_pdf_missing"

    async def test_api_failure(self):
        api = SimpleNamespace(
            fetch_bill_attachment=AsyncMock(
                side_effect=OctopusEnergyITConnectionError("down")
            )
        )
        hass = _hass_with(_runtime(api))
        with pytest.raises(HomeAssistantError) as err:
            await services_mod._async_get_bill_pdf(SimpleNamespace(hass=hass, data={}))
        assert err.value.translation_key == "bill_pdf_failed"


class TestBillPdfView:
    def _request(self, hass):
        return SimpleNamespace(app={"hass": hass})

    async def test_redirects_to_a_fresh_octopus_url(self):
        api = SimpleNamespace(fetch_bill_attachment=AsyncMock(return_value=ATTACHMENT))
        hass = _hass_with(_runtime(api))
        view = bill_pdf_mod.OctopusBillPdfView()
        with pytest.raises(web.HTTPFound) as redirect:
            await view.get(self._request(hass), "entry-1", ACCOUNT, "103")
        assert redirect.value.location == ATTACHMENT["url"]
        api.fetch_bill_attachment.assert_awaited_once_with(ACCOUNT, "103", "STATEMENT")

    async def test_unknown_bill_or_entry(self):
        api = SimpleNamespace(fetch_bill_attachment=AsyncMock())
        hass = _hass_with(_runtime(api))
        view = bill_pdf_mod.OctopusBillPdfView()
        response = await view.get(self._request(hass), "entry-1", ACCOUNT, "999")
        assert response["status"] == 404
        hass = _hass_with(_runtime(api), state=ConfigEntryState.NOT_LOADED)
        response = await view.get(self._request(hass), "entry-1", ACCOUNT, "103")
        assert response["status"] == 404
        api.fetch_bill_attachment.assert_not_awaited()

    async def test_missing_pdf_and_api_error(self):
        api = SimpleNamespace(fetch_bill_attachment=AsyncMock(return_value=None))
        view = bill_pdf_mod.OctopusBillPdfView()
        response = await view.get(
            self._request(_hass_with(_runtime(api))), "entry-1", ACCOUNT, "103"
        )
        assert response["status"] == 404
        api.fetch_bill_attachment = AsyncMock(
            side_effect=OctopusEnergyITConnectionError("down")
        )
        response = await view.get(
            self._request(_hass_with(_runtime(api))), "entry-1", ACCOUNT, "103"
        )
        assert response["status"] == 502


def test_signed_path_lifetime():
    with patch.object(bill_pdf_mod, "async_sign_path", return_value="signed") as sign:
        assert bill_pdf_mod.signed_bill_pdf_path("hass", "e", ACCOUNT, "1") == "signed"
    _hass, path, lifetime = sign.call_args.args
    assert path == f"/api/octopus_energy_it/bill_pdf/e/{ACCOUNT}/1"
    assert lifetime == timedelta(days=1)
    assert sign.call_args.kwargs == {"use_content_user": True}
