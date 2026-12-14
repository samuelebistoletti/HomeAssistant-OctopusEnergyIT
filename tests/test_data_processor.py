"""Tests for custom_components/octopus_energy_it/data_processor.py.

Everything here is pure: plain dicts in, plain dicts out.

Covers:
  - product_valid_at, dispatch_plan, planned_dispatches, product_entries,
    first_supply_point
  - process_api_data (ledgers, supply points, dispatches, current product,
    contract expiry, devices, gas and electricity readings, fetch times)
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.octopus_energy_it.data_processor import (
    ELECTRICITY,
    GAS,
    build_electricity_reading,
    device_battery_size_kwh,
    device_model,
    dispatch_plan,
    first_supply_point,
    planned_dispatches,
    process_api_data,
    product_entries,
    product_valid_at,
    supply_point_id,
)

_UTC = UTC


def _iso(dt: datetime) -> str:
    return dt.isoformat()


_NOW = datetime(2026, 3, 18, 12, 0, 0, tzinfo=_UTC)


# ---------------------------------------------------------------------------
# product_valid_at
# ---------------------------------------------------------------------------


class TestProductValidAt:
    """Tests for product_valid_at."""

    def _call(self, products, now=_NOW):
        return product_valid_at(products, now)

    def test_empty_list_returns_none(self):
        assert self._call([]) is None

    def test_none_list_returns_none(self):
        # The function guard: `if not products_list: return None`
        assert self._call(None) is None

    def test_product_without_validfrom_is_skipped(self):
        products = [{"code": "X", "validFrom": None}]
        assert self._call(products) is None

    def test_future_validfrom_is_skipped(self):
        future = _iso(_NOW + timedelta(days=1))
        products = [{"code": "X", "validFrom": future}]
        assert self._call(products) is None

    def test_expired_product_is_skipped(self):
        past_start = _iso(_NOW - timedelta(days=10))
        past_end = _iso(_NOW - timedelta(days=1))
        products = [{"code": "X", "validFrom": past_start, "validTo": past_end}]
        assert self._call(products) is None

    def test_current_product_returned(self):
        start = _iso(_NOW - timedelta(days=5))
        products = [{"code": "ACTIVE", "validFrom": start}]
        result = self._call(products)
        assert result is not None
        assert result["code"] == "ACTIVE"

    def test_product_valid_until_future_returned(self):
        start = _iso(_NOW - timedelta(days=5))
        end = _iso(_NOW + timedelta(days=30))
        products = [{"code": "ACTIVE", "validFrom": start, "validTo": end}]
        result = self._call(products)
        assert result is not None
        assert result["code"] == "ACTIVE"

    def test_most_recent_valid_product_selected(self):
        """When multiple products are valid, the one with the latest validFrom wins."""
        older = _iso(_NOW - timedelta(days=30))
        newer = _iso(_NOW - timedelta(days=5))
        products = [
            {"code": "OLD", "validFrom": older},
            {"code": "NEW", "validFrom": newer},
        ]
        result = self._call(products)
        assert result["code"] == "NEW"

    def test_product_starting_exactly_now_is_current(self):
        products = [{"code": "NOW", "validFrom": _iso(_NOW)}]
        result = self._call(products)
        assert result is not None
        assert result["code"] == "NOW"

    def test_product_ending_exactly_now_is_no_longer_valid(self):
        """validTo is exclusive: the product that starts there takes over."""
        start = _iso(_NOW - timedelta(days=1))
        ended = {"code": "ENDED", "validFrom": start, "validTo": _iso(_NOW)}
        assert self._call([ended]) is None
        successor = {"code": "NEXT", "validFrom": _iso(_NOW)}
        assert self._call([ended, successor])["code"] == "NEXT"

    def test_unreadable_valid_to_means_no_end(self):
        start = _iso(_NOW - timedelta(days=1))
        product = {"code": "OPEN", "validFrom": start, "validTo": "not-a-date"}
        assert self._call([product])["code"] == "OPEN"


# ---------------------------------------------------------------------------
# dispatch_plan
# ---------------------------------------------------------------------------


def _dispatch(start_h, end_h, **extra):
    return {
        "start": _iso(_NOW + timedelta(hours=start_h)),
        "end": _iso(_NOW + timedelta(hours=end_h)),
        **extra,
    }


class TestDispatchPlan:
    def test_no_dispatches(self):
        assert dispatch_plan([], _NOW) == {
            "current_start": None,
            "current_end": None,
            "next_start": None,
            "next_end": None,
            "dispatch_window": None,
            "dispatch_slots": [],
        }

    def test_active_dispatch_is_the_window_and_the_next_one_follows(self):
        active = _dispatch(-1, 1, deltaKwh=3.5, type="SMART")
        later = _dispatch(2, 3, deltaKwh=7.0, type="BOOST")
        plan = dispatch_plan([later, active], _NOW)

        assert plan["current_start"] == _NOW - timedelta(hours=1)
        assert plan["current_end"] == _NOW + timedelta(hours=1)
        assert plan["next_start"] == _NOW + timedelta(hours=2)
        assert plan["next_end"] == _NOW + timedelta(hours=3)
        assert plan["dispatch_window"] == {
            "start": _NOW - timedelta(hours=1),
            "end": _NOW + timedelta(hours=1),
            "energy_kwh": 3.5,
            "type": "SMART",
        }
        assert [slot["is_active"] for slot in plan["dispatch_slots"]] == [True, False]
        assert plan["dispatch_slots"][1] == {
            "start": later["start"],
            "end": later["end"],
            "energy_kwh": 7.0,
            "type": "BOOST",
            "is_active": False,
        }

    def test_without_an_active_dispatch_the_window_is_the_next_one(self):
        plan = dispatch_plan(
            [_dispatch(5, 6), _dispatch(2, 3, deltaKwh=1.0), _dispatch(-3, -2)], _NOW
        )
        assert plan["current_start"] is None
        assert plan["dispatch_window"]["start"] == _NOW + timedelta(hours=2)
        assert plan["dispatch_window"]["energy_kwh"] == 1.0
        assert plan["next_start"] == _NOW + timedelta(hours=2)

    def test_only_past_dispatches_leave_no_window(self):
        plan = dispatch_plan([_dispatch(-3, -2)], _NOW)
        assert plan["dispatch_window"] is None
        assert len(plan["dispatch_slots"]) == 1

    def test_start_and_end_instants_are_inclusive(self):
        assert dispatch_plan([_dispatch(0, 1)], _NOW)["current_start"] == _NOW
        assert dispatch_plan([_dispatch(-1, 0)], _NOW)["current_end"] == _NOW

    def test_slots_are_ordered_as_instants_not_as_strings(self):
        # 13:00+02:00 is 11:00 UTC, before 12:30+00:00, but sorts after it.
        early = {
            "start": "2026-03-18T13:00:00+02:00",
            "end": "2026-03-18T13:30:00+02:00",
        }
        late = {
            "start": "2026-03-18T12:30:00+00:00",
            "end": "2026-03-18T13:00:00+00:00",
        }
        plan = dispatch_plan([late, early], _NOW - timedelta(hours=6))
        assert [slot["start"] for slot in plan["dispatch_slots"]] == [
            early["start"],
            late["start"],
        ]
        assert plan["next_start"] == datetime(2026, 3, 18, 11, 0, tzinfo=_UTC)

    def test_unreadable_dispatch_is_listed_last_and_never_active(self):
        bad = {"start": "not-a-date", "end": "also-not-a-date", "type": "SMART"}
        plan = dispatch_plan([bad, _dispatch(-1, 1)], _NOW)
        assert [slot["is_active"] for slot in plan["dispatch_slots"]] == [True, False]
        assert plan["dispatch_slots"][1]["start"] == "not-a-date"
        assert plan["current_start"] == _NOW - timedelta(hours=1)


# ---------------------------------------------------------------------------
# Helpers for process_api_data tests
# ---------------------------------------------------------------------------

ACCOUNT = "A-TEST1234"


def _minimal_account_data(
    *,
    electricity_supply_points=None,
    gas_supply_points=None,
    ledgers=None,
    properties_extra=None,
    **bundle,
):
    """Build a minimal raw bundle, as ``fetch_account_bundle`` returns it."""
    props = [
        {
            "id": "prop-001",
            "electricitySupplyPoints": electricity_supply_points or [],
            "gasSupplyPoints": gas_supply_points or [],
        }
    ]
    if properties_extra:
        props.extend(properties_extra)
    return {
        "account": {
            "id": "acc-001",
            "ledgers": ledgers or [],
            "properties": props,
        },
        "devices": [],
        "dispatches": {},
        **bundle,
    }


def _agreement(code, valid_from, valid_to=None, agreement_id="agr-1", **prices):
    """Build an agreement as Kraken returns it, prices as strings."""
    return {
        "id": agreement_id,
        "validFrom": valid_from if valid_from is None else _iso(valid_from),
        "validTo": valid_to if valid_to is None else _iso(valid_to),
        "isActive": True,
        "product": {
            "code": code,
            "displayName": code.title(),
            "fullName": f"Octopus {code.title()}",
            "description": f"{code} description",
            "termsAndConditionsUrl": f"https://example.com/{code}.pdf",
            "params": {"productType": "FIXED_SINGLE_RATE"},
            "prices": prices or {"consumptionCharge": "0.25"},
        },
    }


def _electricity_point(*agreements, **extra):
    return {
        "id": "esp-001",
        "pod": "IT001E12345678901",
        "agreements": list(agreements),
        **extra,
    }


def _gas_point(*agreements, **extra):
    return {
        "id": "gsp-001",
        "pdr": "00881234567890",
        "agreements": list(agreements),
        **extra,
    }


# ---------------------------------------------------------------------------
# process_api_data — basic structure
# ---------------------------------------------------------------------------


class TestProcessApiDataStructure:
    """Tests that process_api_data returns the expected top-level shape."""

    def test_bundle_without_account_gives_the_empty_account(self):
        for bundle in ({}, {"devices": []}, {"account": None}, {"account": "x"}):
            result = process_api_data(bundle, ACCOUNT, _NOW)
            assert result["account_number"] == ACCOUNT
            assert result["account"] == {}
            assert result["devices"] == []
            assert result["current_electricity_product"] is None
            assert result["electricity_agreements"] == []
            assert result["gas_agreements"] == []

    def test_account_number_field_populated(self):
        result = process_api_data(_minimal_account_data(), ACCOUNT, _NOW)
        assert result["account_number"] == ACCOUNT
        assert result["account"]["id"] == "acc-001"

    def test_the_bundle_is_not_changed(self):
        """The same cached account is processed again at every poll."""
        bundle = _minimal_account_data(
            electricity_supply_points=[
                _electricity_point(_agreement("FLEX", _NOW - timedelta(days=5)))
            ],
            gas_supply_points=[_gas_point(_agreement("GAS", _NOW - timedelta(days=5)))],
            ledgers=[{"ledgerType": "X", "balanceDetails": {"amountAsMinorUnits": 1}}],
            devices=[{"id": "dev-1", "vehicleBatterySize": "64"}],
            dispatches={"dev-1": [{"start": "bad", "end": "worse"}]},
            gas_readings=[{"value": 2}, {"value": 1}],
        )
        before = copy.deepcopy(bundle)
        first = process_api_data(bundle, ACCOUNT, _NOW)
        assert bundle == before
        assert process_api_data(bundle, ACCOUNT, _NOW) == first

    def test_keys_nothing_reads_are_gone(self):
        result = process_api_data(_minimal_account_data(), ACCOUNT, _NOW)
        for key in (
            "available_products",
            "devices_raw",
            "products_raw",
            "property_ids",
            "properties",
            "ledgers",
        ):
            assert key not in result


# ---------------------------------------------------------------------------
# process_api_data — ledger extraction
# ---------------------------------------------------------------------------


class TestProcessApiDataLedgers:
    def test_electricity_balance_extracted(self):
        data = _minimal_account_data(
            ledgers=[
                {
                    "balanceDetails": {"amountAsMinorUnits": 4250},
                    "ledgerType": "ELECTRICITY_LEDGER",
                }
            ]
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_balance"] == pytest.approx(42.50)

    def test_gas_balance_extracted(self):
        data = _minimal_account_data(
            ledgers=[
                {
                    "balanceDetails": {"amountAsMinorUnits": 900},
                    "ledgerType": "GAS_LEDGER",
                }
            ]
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["gas_balance"] == pytest.approx(9.00)

    def test_heat_balance_extracted(self):
        data = _minimal_account_data(
            ledgers=[
                {
                    "balanceDetails": {"amountAsMinorUnits": 600},
                    "ledgerType": "HEAT_LEDGER",
                }
            ]
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["heat_balance"] == pytest.approx(6.00)

    def test_multiple_ledgers_parsed(self):
        data = _minimal_account_data(
            ledgers=[
                {
                    "balanceDetails": {"amountAsMinorUnits": 4250},
                    "ledgerType": "ELECTRICITY_LEDGER",
                },
                {
                    "balanceDetails": {"amountAsMinorUnits": 900},
                    "ledgerType": "GAS_LEDGER",
                },
            ]
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_balance"] == pytest.approx(42.50)
        assert result["gas_balance"] == pytest.approx(9.00)

    def test_balance_minor_units_as_string_or_missing(self):
        """BigInt amounts may arrive as strings; a missing amount counts as zero."""
        data = _minimal_account_data(
            ledgers=[
                {
                    "balanceDetails": {"amountAsMinorUnits": "-1234"},
                    "ledgerType": "ELECTRICITY_LEDGER",
                },
                {"balanceDetails": None, "ledgerType": "GAS_LEDGER"},
            ]
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_balance"] == pytest.approx(-12.34)
        assert result["gas_balance"] == pytest.approx(0.0)

    def test_other_ledger_goes_to_other_ledgers(self):
        data = _minimal_account_data(
            ledgers=[
                {
                    "balanceDetails": {"amountAsMinorUnits": 100},
                    "ledgerType": "REWARDS_LEDGER",
                }
            ]
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert "REWARDS_LEDGER" in result["other_ledgers"]
        assert result["other_ledgers"]["REWARDS_LEDGER"] == pytest.approx(1.00)

    def test_no_ledgers_gives_zero_balances(self):
        data = _minimal_account_data(ledgers=[])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_balance"] == 0
        assert result["gas_balance"] == 0


# ---------------------------------------------------------------------------
# process_api_data — electricity supply point
# ---------------------------------------------------------------------------


class TestProcessApiDataElectricitySupplyPoint:
    _SUPPLY_POINT = {
        "id": "esp-001",
        "pod": "IT001E12345678901",
        "status": "ACTIVE",
        "enrolmentStatus": "ENROLLED",
        "enrolmentStartDate": "2023-01-01",
        "supplyStartDate": "2023-01-15",
        "cancellationReason": None,
        "isSmartMeter": True,
        "agreements": [],
    }

    def test_pod_extracted(self):
        data = _minimal_account_data(electricity_supply_points=[self._SUPPLY_POINT])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_pod"] == "IT001E12345678901"

    def test_supply_point_id_extracted(self):
        data = _minimal_account_data(electricity_supply_points=[self._SUPPLY_POINT])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_supply_point_id"] == "esp-001"

    def test_enrolment_status_extracted(self):
        data = _minimal_account_data(electricity_supply_points=[self._SUPPLY_POINT])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_enrolment_status"] == "ENROLLED"

    def test_smart_meter_flag_extracted(self):
        data = _minimal_account_data(electricity_supply_points=[self._SUPPLY_POINT])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_is_smart_meter"] is True

    def test_no_supply_points_gives_none_pod(self):
        data = _minimal_account_data(electricity_supply_points=[])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_pod"] is None


# ---------------------------------------------------------------------------
# process_api_data — account without an electricity tariff
# ---------------------------------------------------------------------------


class TestProcessApiDataElectricityTariff:
    def test_no_products_leaves_products_empty(self):
        result = process_api_data(_minimal_account_data(), ACCOUNT, _NOW)
        assert result["products"] == []
        assert result["current_electricity_product"] is None
        assert result["has_electricity_tariff"] is False

    def test_with_products_sets_has_electricity_tariff(self):
        data = _minimal_account_data(
            electricity_supply_points=[
                _electricity_point(_agreement("FLEX", _NOW - timedelta(days=5)))
            ]
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert [p["code"] for p in result["products"]] == ["FLEX"]
        assert result["has_electricity_tariff"] is True
        assert result["current_electricity_product"] is result["products"][0]


# ---------------------------------------------------------------------------
# process_api_data — dispatch windows
# ---------------------------------------------------------------------------


class TestProcessApiDataDispatches:
    @staticmethod
    def _raw(start_hours, end_hours, **extra):
        return {
            "start": _iso(_NOW + timedelta(hours=start_hours)),
            "end": _iso(_NOW + timedelta(hours=end_hours)),
            **extra,
        }

    def test_active_dispatch_sets_current_start_end(self):
        data = _minimal_account_data(dispatches={"dev-1": [self._raw(-1, 1)]})
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["current_start"] is not None
        assert result["current_end"] is not None
        # The whole plan is stored for the entities to read.
        expected = dispatch_plan(result["planned_dispatches"], _NOW)
        for key, value in expected.items():
            assert result[key] == value
        assert result["dispatch_window"]["start"] == _NOW - timedelta(hours=1)
        assert result["dispatch_slots"][0]["is_active"] is True

    def test_future_dispatch_sets_next_start_end(self):
        data = _minimal_account_data(dispatches={"dev-1": [self._raw(2, 3)]})
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["current_start"] is None
        assert result["next_start"] is not None

    def test_no_dispatches_gives_none_windows(self):
        for dispatches in ({}, None, {"dev-1": []}, {"dev-1": None}):
            data = _minimal_account_data(dispatches=dispatches)
            result = process_api_data(data, ACCOUNT, _NOW)
            assert result["planned_dispatches"] == []
            assert result["current_start"] is None
            assert result["next_start"] is None

    def test_dispatches_of_every_device_are_shaped_into_one_list(self):
        first = self._raw(2, 3, energyAddedKwh="7.5", type="SMART")
        second = self._raw(4, 5)
        data = _minimal_account_data(dispatches={"dev-1": [first], "dev-2": [second]})
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["planned_dispatches"] == [
            {
                "start": first["start"],
                "end": first["end"],
                "deltaKwh": 7.5,  # a number, not the API text (#55)
                "type": "SMART",
                "meta": {"deviceId": "dev-1"},
            },
            {
                "start": second["start"],
                "end": second["end"],
                "deltaKwh": None,
                "type": "UNKNOWN",
                "meta": {"deviceId": "dev-2"},
            },
        ]
        assert planned_dispatches(data["dispatches"]) == result["planned_dispatches"]
        assert result["dispatch_window"]["energy_kwh"] == 7.5

    def test_dispatches_shorter_than_the_minimum_are_left_out(self):
        short = self._raw(1, 1.1)
        long_ = self._raw(2, 3)
        unreadable = {"start": "bad", "end": "worse"}
        data = _minimal_account_data(dispatches={"dev-1": [short, long_, unreadable]})
        result = process_api_data(
            data, ACCOUNT, _NOW, min_dispatch_duration=timedelta(minutes=15)
        )
        assert [d["start"] for d in result["planned_dispatches"]] == [
            long_["start"],
            "bad",
        ]
        assert result["next_start"] == _NOW + timedelta(hours=2)
        everything = process_api_data(data, ACCOUNT, _NOW)
        assert len(everything["planned_dispatches"]) == 3


# ---------------------------------------------------------------------------
# process_api_data — electricity contract expiry
# ---------------------------------------------------------------------------


class TestProcessApiDataContractExpiry:
    @staticmethod
    def _result(valid_from, valid_to):
        data = _minimal_account_data(
            electricity_supply_points=[
                _electricity_point(_agreement("FIX", valid_from, valid_to))
            ],
            gas_supply_points=[_gas_point(_agreement("GAS", valid_from, valid_to))],
        )
        return process_api_data(data, ACCOUNT, _NOW)

    def test_contract_days_until_expiry_calculated(self):
        result = self._result(_NOW - timedelta(days=5), _NOW + timedelta(days=10))
        assert result["electricity_contract_days_until_expiry"] == 10
        assert result["gas_contract_days_until_expiry"] == 10
        assert result["electricity_contract_start"] == _iso(_NOW - timedelta(days=5))
        assert result["gas_contract_end"] == _iso(_NOW + timedelta(days=10))

    def test_expired_contract_has_no_current_product(self):
        result = self._result(_NOW - timedelta(days=30), _NOW - timedelta(days=1))
        assert result["current_electricity_product"] is None
        assert result["electricity_contract_days_until_expiry"] is None
        assert result["electricity_contract_end"] is None
        assert result["current_gas_product"] is None
        assert result["gas_contract_days_until_expiry"] is None
        assert result["gas_price"] is None
        # The agreements are still listed.
        assert [p["code"] for p in result["products"]] == ["FIX"]

    def test_no_validto_gives_none_expiry(self):
        result = self._result(_NOW - timedelta(days=5), None)
        assert result["current_electricity_product"]["code"] == "FIX"
        assert result["electricity_contract_days_until_expiry"] is None
        assert result["gas_contract_days_until_expiry"] is None


# ---------------------------------------------------------------------------
# process_api_data — devices and vehicle battery
# ---------------------------------------------------------------------------


class TestProcessApiDataDevices:
    def test_devices_populated(self):
        data = _minimal_account_data()
        data["devices"] = [{"id": "dev-001", "name": "My EV"}]
        result = process_api_data(data, ACCOUNT, _NOW)
        assert len(result["devices"]) == 1
        assert result["devices"][0]["id"] == "dev-001"

    def test_vehicle_battery_size_extracted(self):
        data = _minimal_account_data()
        data["devices"] = [{"id": "dev-001", "vehicleBatterySize": "64.5"}]
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["vehicle_battery_size_in_kwh"] == pytest.approx(64.5)

    def test_vehicle_battery_size_legacy_variant_shape(self):
        data = _minimal_account_data()
        data["devices"] = [{"id": "dev-001", "vehicleVariant": {"batterySize": 75.0}}]
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["vehicle_battery_size_in_kwh"] == pytest.approx(75.0)

    def test_battery_size_skips_devices_without_one(self):
        data = _minimal_account_data()
        data["devices"] = [
            {"id": "charger", "deviceType": "CHARGE_POINTS"},
            {"id": "ev", "vehicleBatterySize": 77},
        ]
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["vehicle_battery_size_in_kwh"] == pytest.approx(77.0)

    def test_no_vehicle_gives_none_battery(self):
        data = _minimal_account_data()
        data["devices"] = [{"id": "dev-001"}]
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["vehicle_battery_size_in_kwh"] is None

    def test_invalid_battery_size_handled(self):
        data = _minimal_account_data()
        data["devices"] = [
            {"id": "dev-001", "vehicleVariant": {"batterySize": "not-a-number"}}
        ]
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["vehicle_battery_size_in_kwh"] is None


# ---------------------------------------------------------------------------
# process_api_data — electricity last reading
# ---------------------------------------------------------------------------


class TestProcessApiDataElectricityReading:
    _SUPPLY_POINT = {
        "id": "esp-001",
        "pod": "IT001E12345678901",
        "status": "ACTIVE",
        "enrolmentStatus": "ENROLLED",
        "enrolmentStartDate": "2023-01-01",
        "supplyStartDate": "2023-01-15",
        "cancellationReason": None,
        "isSmartMeter": True,
        "agreements": [],
    }

    def test_positive_delta_stored(self):
        t1 = _iso(_NOW - timedelta(hours=2))
        t2 = _iso(_NOW - timedelta(hours=1))
        measurements = [
            {"readAt": t1, "value": 100.0, "unit": "kWh", "source": "SMART"},
            {"readAt": t2, "value": 101.5, "unit": "kWh", "source": "SMART"},
        ]
        data = _minimal_account_data(
            electricity_supply_points=[self._SUPPLY_POINT],
            electricity_measurements=measurements,
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        reading = result["electricity_last_reading"]
        assert reading is not None
        assert reading["value"] == pytest.approx(1.5)

    def test_negative_delta_discarded(self):
        t1 = _iso(_NOW - timedelta(hours=2))
        t2 = _iso(_NOW - timedelta(hours=1))
        measurements = [
            {"readAt": t1, "value": 200.0, "unit": "kWh", "source": "SMART"},
            {"readAt": t2, "value": 190.0, "unit": "kWh", "source": "SMART"},
        ]
        data = _minimal_account_data(
            electricity_supply_points=[self._SUPPLY_POINT],
            electricity_measurements=measurements,
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        reading = result["electricity_last_reading"]
        # Negative delta → value should be None (discarded)
        assert reading["value"] is None

    def test_no_measurements_gives_none_reading(self):
        data = _minimal_account_data(
            electricity_supply_points=[self._SUPPLY_POINT],
            electricity_measurements=[],
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["electricity_last_reading"] is None


# ---------------------------------------------------------------------------
# Supply points and product entries
# ---------------------------------------------------------------------------


class TestFirstSupplyPoint:
    def test_first_supply_point_of_the_first_property_that_has_one(self):
        account = {
            "properties": [
                {"id": "p1", "electricitySupplyPoints": [], "gasSupplyPoints": None},
                {
                    "id": "p2",
                    "electricitySupplyPoints": [{"pod": "POD-1"}, {"pod": "POD-2"}],
                    "gasSupplyPoints": [{"pdr": "PDR-1"}],
                },
            ]
        }
        property_id, point = first_supply_point(account, ELECTRICITY)
        assert (property_id, supply_point_id(point, ELECTRICITY)) == ("p2", "POD-1")
        property_id, point = first_supply_point(account, GAS)
        assert (property_id, supply_point_id(point, GAS)) == ("p2", "PDR-1")

    @pytest.mark.parametrize("account", [None, {}, {"properties": None}])
    def test_account_without_supply_points(self, account):
        assert first_supply_point(account, ELECTRICITY) == (None, None)
        assert supply_point_id(None, GAS) is None


class TestGasSupplyPoint:
    _POINT = _gas_point(
        _agreement(
            "GAS",
            _NOW - timedelta(days=5),
            consumptionCharge="0.25",
            annualStandingCharge="84",
        ),
        status="ON_SUPPLY",
        enrolmentStatus="COMPLETED",
        enrolmentStartDate="2024-11-20",
        supplyStartDate="2024-12-01",
        isSmartMeter=False,
        cancellationReason=None,
    )

    def test_gas_supply_point_keys(self):
        data = _minimal_account_data(gas_supply_points=[self._POINT])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["gas_pdr"] == "00881234567890"
        assert result["gas_property_id"] == "prop-001"
        assert result["gas_supply_point"] is self._POINT
        assert result["gas_supply_status"] == "ON_SUPPLY"
        assert result["gas_enrolment_status"] == "COMPLETED"
        assert result["gas_enrolment_start"] == "2024-11-20"
        assert result["gas_supply_start"] == "2024-12-01"
        assert result["gas_is_smart_meter"] is False
        assert result["gas_agreements"] == [
            {
                "id": "agr-1",
                "valid_from": _iso(_NOW - timedelta(days=5)),
                "valid_to": None,
                "is_active": True,
                "product_code": "GAS",
                "product_name": "Gas",
            }
        ]
        # Electricity has no supply point here.
        assert result["electricity_pod"] is None
        assert result["electricity_supply_point"] is None
        assert "electricity_daily" not in result

    def test_gas_product_keys(self):
        data = _minimal_account_data(gas_supply_points=[self._POINT])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["gas_price"] == pytest.approx(0.25)
        assert result["gas_annual_standing_charge"] == pytest.approx(84.0)
        assert result["gas_terms_url"] == "https://example.com/GAS.pdf"
        assert result["gas_contract_start"] == _iso(_NOW - timedelta(days=5))
        assert result["current_gas_product"] is result["gas_products"][0]

    def test_gas_product_without_a_price_has_no_price(self):
        """#78: it gave 0, which is a price."""
        point = _gas_point(
            _agreement("GAS", _NOW - timedelta(days=5), annualStandingCharge="84")
        )
        result = process_api_data(
            _minimal_account_data(gas_supply_points=[point]), ACCOUNT, _NOW
        )
        assert result["gas_price"] is None

    def test_gas_readings_newest_first_become_oldest_first(self):
        readings = [{"readingDate": "2026-03-01"}, {"readingDate": "2026-02-01"}]
        data = _minimal_account_data(
            gas_supply_points=[self._POINT], gas_readings=readings
        )
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["gas_last_reading"] is readings[0]
        assert result["gas_readings"] == readings[::-1]

    def test_gas_readings_without_a_pdr_are_ignored(self):
        data = _minimal_account_data(gas_readings=[{"readingDate": "2026-03-01"}])
        result = process_api_data(data, ACCOUNT, _NOW)
        assert result["gas_last_reading"] is None
        assert result["gas_readings"] == []


class TestProductEntries:
    def test_electricity_entry(self):
        agreement = _agreement(
            "TOU",
            _NOW - timedelta(days=5),
            _NOW + timedelta(days=360),
            consumptionCharge="0.1450",
            consumptionChargeF2="0.1350",
            consumptionChargeF3=None,
            consumptionChargeUnits="EUR/kWh",
            annualStandingCharge="108.00",
            annualStandingChargeUnits="EUR/year",
        )
        agreement["product"]["params"] = {
            "productType": "FIXED_TIME_OF_USE",
            "consumptionChargeF3": "0.1150",
        }
        account = {
            "properties": [{"electricitySupplyPoints": [_electricity_point(agreement)]}]
        }
        assert product_entries(account, ELECTRICITY) == [
            {
                "code": "TOU",
                "description": "TOU description",
                "name": "Octopus Tou",
                "displayName": "Tou",
                "validFrom": _iso(_NOW - timedelta(days=5)),
                "validTo": _iso(_NOW + timedelta(days=360)),
                "agreementId": "agr-1",
                "termsAndConditionsUrl": "https://example.com/TOU.pdf",
                "params": agreement["product"]["params"],
                "productType": "FIXED_TIME_OF_USE",
                "isTimeOfUse": True,
                "pricing": {
                    "base": 0.145,
                    "f2": 0.135,
                    # A price missing from ``prices`` is read from ``params``.
                    "f3": 0.115,
                    "units": "EUR/kWh",
                    "annualStandingCharge": 108.0,
                    "annualStandingChargeUnits": "EUR/year",
                },
            }
        ]

    def test_gas_entry(self):
        agreement = _agreement(
            "GAS",
            _NOW - timedelta(days=5),
            consumptionCharge="0.45",
            annualStandingCharge="84.00",
            consumptionChargeUnits="ignored",
        )
        agreement["product"]["params"] = {"consumptionChargeUnits": "EUR/Smc"}
        account = {"properties": [{"gasSupplyPoints": [_gas_point(agreement)]}]}
        assert product_entries(account, GAS) == [
            {
                "code": "GAS",
                "description": "GAS description",
                "name": "Octopus Gas",
                "displayName": "Gas",
                "validFrom": _iso(_NOW - timedelta(days=5)),
                "validTo": None,
                "agreementId": "agr-1",
                "termsAndConditionsUrl": "https://example.com/GAS.pdf",
                "params": {"consumptionChargeUnits": "EUR/Smc"},
                # The gas unit comes from ``params`` only.
                "pricing": {
                    "base": 0.45,
                    "units": "EUR/Smc",
                    "annualStandingCharge": 84.0,
                },
            }
        ]

    @pytest.mark.parametrize(
        ("product_type", "prices", "expected"),
        [
            ("FIXED_SINGLE_RATE", {"consumptionCharge": "0.2"}, False),
            ("Time_Of_Use", {"consumptionCharge": "0.2"}, True),
            ("TOU", {"consumptionCharge": "0.2"}, True),
            ("FIXED", {"consumptionCharge": "0.2", "consumptionChargeF3": "0.1"}, True),
            (None, {"consumptionCharge": "0.2"}, False),
        ],
    )
    def test_time_of_use(self, product_type, prices, expected):
        agreement = _agreement("X", _NOW, **prices)
        agreement["product"]["params"] = {"productType": product_type}
        account = {
            "properties": [{"electricitySupplyPoints": [_electricity_point(agreement)]}]
        }
        (entry,) = product_entries(account, ELECTRICITY)
        assert entry["isTimeOfUse"] is expected
        assert entry["productType"] == (product_type or "")

    def test_supply_point_without_agreements_gives_its_own_product(self):
        product = _agreement("OWN", None)["product"]
        account = {
            "properties": [
                {"electricitySupplyPoints": [_electricity_point(product=product)]}
            ]
        }
        (entry,) = product_entries(account, ELECTRICITY)
        assert (entry["code"], entry["validFrom"], entry["agreementId"]) == (
            "OWN",
            None,
            None,
        )

    def test_agreement_without_product_gives_no_entry(self):
        agreement = _agreement("X", _NOW)
        agreement["product"] = None
        point = _electricity_point(
            agreement, product=_agreement("OWN", None)["product"]
        )
        assert (
            product_entries(
                {"properties": [{"electricitySupplyPoints": [point]}]}, ELECTRICITY
            )
            == []
        )

    def test_every_supply_point_counts_and_duplicates_are_dropped(self):
        agreement = _agreement("A", _NOW)
        first = _electricity_point(agreement, dict(agreement))
        second = {**_electricity_point(agreement), "id": "esp-002"}
        account = {
            "properties": [
                {"electricitySupplyPoints": [first]},
                {"electricitySupplyPoints": [second], "gasSupplyPoints": None},
            ]
        }
        assert len(product_entries(account, ELECTRICITY)) == 2
        assert product_entries(account, GAS) == []
        assert product_entries({}, GAS) == []


class TestVehicleHelpers:
    def test_battery_size_prefers_current_field(self):
        device = {"vehicleBatterySize": "60", "vehicleVariant": {"batterySize": 50}}
        assert device_battery_size_kwh(device) == pytest.approx(60.0)

    def test_battery_size_none_when_missing_or_invalid(self):
        assert device_battery_size_kwh({}) is None
        assert device_battery_size_kwh({"vehicleBatterySize": "n/a"}) is None

    def test_model_combines_make_and_model(self):
        assert device_model({"make": "Tesla", "model": "Model 3"}) == "Tesla Model 3"

    def test_model_falls_back_to_legacy_variant(self):
        assert device_model({"vehicleVariant": {"model": "ID.3"}}) == "ID.3"

    def test_model_none_when_unknown(self):
        assert device_model({"make": None, "model": ""}) is None


# ---------------------------------------------------------------------------
# build_electricity_reading (issue #26: negative deltas across registers)
# ---------------------------------------------------------------------------

POD = "IT001E00000001"


def _m(value, read_at, register="R1", supply_point=POD, quality="ACTUAL"):
    return {
        "value": value,
        "readAt": read_at,
        "unit": "kWh",
        "source": "DSO",
        "registerId": register,
        "readingQuality": quality,
        "supplyPointId": supply_point,
    }


class TestBuildElectricityReading:
    def test_delta_between_two_readings_of_same_register(self):
        entry = build_electricity_reading(
            [_m(100.0, "2026-11-01T00:00:00Z"), _m(112.5, "2026-11-02T00:00:00Z")],
            POD,
            "A-1",
        )
        assert entry["value"] == pytest.approx(12.5)
        assert entry["start"] == "2026-11-01T00:00:00Z"
        assert entry["end_register_value"] == 112.5
        assert entry["register_id"] == "R1"

    def test_readings_are_sorted_by_time(self):
        entry = build_electricity_reading(
            [_m(112.5, "2026-11-02T00:00:00Z"), _m(100.0, "2026-11-01T00:00:00Z")],
            POD,
            "A-1",
        )
        assert entry["value"] == pytest.approx(12.5)

    def test_issue_26_other_register_is_not_subtracted(self):
        # Values from the report: 34284.06 then 28198.24 on a different register.
        entry = build_electricity_reading(
            [
                _m(34270.00, "2026-10-07T00:00:00Z", register="R1"),
                _m(34284.06, "2026-10-08T00:00:00Z", register="R1"),
                _m(28198.24, "2026-10-08T00:00:00Z", register="R2"),
                _m(28210.00, "2026-10-09T00:00:00Z", register="R2"),
            ],
            POD,
            "A-1",
        )
        assert entry["register_id"] == "R2"
        assert entry["value"] == pytest.approx(11.76)

    def test_readings_of_another_supply_point_are_ignored(self):
        entry = build_electricity_reading(
            [
                _m(4403.98, "2026-10-08T00:00:00Z"),
                _m(1567.54, "2026-10-09T00:00:00Z", supply_point="PDR-GAS"),
            ],
            POD,
            "A-1",
        )
        assert entry["end_register_value"] == 4403.98
        assert entry["value"] is None

    def test_negative_delta_on_same_register_is_discarded(self):
        entry = build_electricity_reading(
            [_m(200.0, "2026-11-01T00:00:00Z"), _m(150.0, "2026-11-02T00:00:00Z")],
            POD,
            "A-1",
        )
        assert entry["value"] is None
        assert entry["end_register_value"] == 150.0

    def test_single_reading_has_no_delta(self):
        entry = build_electricity_reading(
            [_m(100.0, "2026-11-01T00:00:00Z")], POD, "A-1"
        )
        assert entry["value"] is None
        assert entry["start"] is None

    def test_same_timestamp_is_not_a_previous_reading(self):
        entry = build_electricity_reading(
            [_m(100.0, "2026-11-01T00:00:00Z"), _m(100.0, "2026-11-01T00:00:00Z")],
            POD,
            "A-1",
        )
        assert entry["value"] is None

    def test_missing_metadata_is_treated_as_one_register(self):
        older = _m(10.0, "2026-11-01T00:00:00Z", register=None, supply_point=None)
        newer = _m(11.0, "2026-11-02T00:00:00Z", register=None, supply_point=None)
        entry = build_electricity_reading([older, newer], POD, "A-1")
        assert entry["value"] == pytest.approx(1.0)

    def test_no_usable_measurements_returns_none(self):
        assert build_electricity_reading([], POD, "A-1") is None
        assert (
            build_electricity_reading(
                [{"value": None, "readAt": "2026-11-01T00:00:00Z"}], POD, "A-1"
            )
            is None
        )


class TestLastUpdated:
    def test_last_updated_is_what_the_client_reports(self):
        stamp = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
        fetched_at = {
            "account": None,
            "readings": None,
            "bills": stamp,
            "charging_sessions": None,
        }
        data = _minimal_account_data(fetched_at=fetched_at)
        assert process_api_data(data, ACCOUNT, _NOW)["last_updated"] == fetched_at

    def test_last_updated_without_fetch_times(self):
        result = process_api_data(_minimal_account_data(), ACCOUNT, _NOW)
        assert result["last_updated"] == {}
