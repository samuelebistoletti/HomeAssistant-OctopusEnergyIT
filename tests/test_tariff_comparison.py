"""Tariff comparison with the public fixed-price offers (issue #42)."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from custom_components.octopus_energy_it.sensor import (
    OctopusOfferComparisonSensor,
    _build_sensors_for_account,
)
from custom_components.octopus_energy_it.tariff_comparison import (
    compare_offers,
    electricity_usage,
    gas_usage,
    is_indexed,
    period_cost,
)

from .conftest import make_coordinator

ROME = ZoneInfo("Europe/Rome")
ACCOUNT = "A-1B2C3D4E"


def _days(count, f1=1.0, f2=2.0, f3=3.0, last=datetime(2026, 12, 11, tzinfo=ROME)):
    return [
        {
            "start": (last - timedelta(days=offset)).isoformat(),
            "bands": {"F1": f1, "F2": f2, "F3": f3},
        }
        for offset in reversed(range(count))
    ]


def _offer(name, f1, standing=72.0, f2=None, f3=None, kind="FIXED_SINGLE_RATE"):
    return {
        "code": name.upper().replace(" ", "_"),
        "fullName": name,
        "params": {
            "productType": kind,
            "consumptionCharge": None if f1 is None else str(f1),
            "consumptionChargeF2": f2,
            "consumptionChargeF3": f3,
            "annualStandingCharge": str(standing),
        },
    }


def _own(base, standing=72.0, f2=None, f3=None, kind="FIXED_SINGLE_RATE"):
    return {
        "name": "Octopus Fissa 12M",
        "productType": kind,
        "pricing": {
            "base": base,
            "f2": f2,
            "f3": f3,
            "annualStandingCharge": standing,
        },
    }


class TestUsage:
    def test_electricity_keeps_the_latest_year(self):
        usage = electricity_usage(_days(400))
        assert usage["days"] == 365
        assert usage["bands"] == {"F1": 365.0, "F2": 730.0, "F3": 1095.0}
        assert usage["total"] == 2190.0
        assert usage["period_end"] == "2026-12-11"
        assert usage["period_start"] == "2025-12-12"

    def test_electricity_shorter_history(self):
        usage = electricity_usage(_days(10))
        assert usage["days"] == 10
        assert usage["total"] == 60.0

    def test_no_usage_without_days(self):
        assert electricity_usage([]) is None
        assert gas_usage([]) is None

    def test_gas_keeps_the_latest_twelve_billed_months(self):
        months = [
            {"month": f"2025-{m:02d}-01", "consumption": 10.0} for m in range(1, 13)
        ] + [{"month": "2026-01-01", "consumption": 30.0}]
        usage = gas_usage(months)
        assert usage["total"] == 140.0  # Feb 2025 .. Jan 2026
        assert usage["days"] == 365
        assert usage["period_start"] == "2025-02-01"
        assert usage["period_end"] == "2026-01-01"


class TestCompare:
    def test_period_cost_prorates_the_fixed_fee(self):
        usage = {"bands": {"F1": 100.0, "F2": 0.0, "F3": 0.0}, "days": 73}
        assert period_cost({"F1": 0.2, "standing": 73.0}, usage) == pytest.approx(
            20.0 + 14.6
        )

    def test_time_of_use_offer_prices_each_band(self):
        usage = {"bands": {"F1": 10.0, "F2": 20.0, "F3": 30.0}, "days": 0}
        prices = {"F1": 0.3, "F2": 0.2, "F3": 0.1, "standing": 0}
        assert period_cost(prices, usage) == pytest.approx(3 + 4 + 3)

    def test_ranks_fixed_offers_and_skips_indexed_ones(self):
        usage = electricity_usage(_days(365))
        offers = [
            _offer("Fissa 12M", 0.187),
            _offer("Flex Mono", 0.0088, kind="VARIABLE"),
            _offer("PLACET Variabile", 0.13, kind="PLACET_VARIABLE"),
            _offer("Fissa 24M Vincolata", 0.1628),
            _offer("Broken", None),
        ]
        result = compare_offers(usage, _own(0.1386), offers)
        assert result["current_cost"] == pytest.approx(2190 * 0.1386 + 72, abs=0.01)
        names = [offer["name"] for offer in result["offers"]]
        assert names == ["Fissa 24M Vincolata", "Fissa 12M"]
        cheapest = result["offers"][0]
        assert cheapest["saving"] == pytest.approx(2190 * (0.1386 - 0.1628), abs=0.01)

    def test_indexed_current_product_has_no_saving(self):
        usage = electricity_usage(_days(30))
        result = compare_offers(
            usage, _own(0.0088, kind="VARIABLE"), [_offer("Fissa", 0.15)]
        )
        assert result["current_cost"] is None
        assert result["offers"][0]["saving"] is None

    def test_each_cost_comes_with_its_prices(self):
        """#90: an offer on sale today can share the current product's name."""
        usage = {"bands": {"F1": 4342.5}, "total": 4342.5, "days": 365}
        own = {"pricing": {"base": 0.35, "annualStandingCharge": 84}}
        on_sale = {
            "fullName": "Octopus Fissa 12M Gas",
            "params": {
                "productType": "FIXED_SINGLE_RATE",
                "consumptionCharge": "0.76",
                "annualStandingCharge": "84",
            },
        }
        result = compare_offers(usage, own, [on_sale])
        assert result["current_prices"] == {
            "price": 0.35,
            "standing_charge_annual": 84.0,
        }
        offer = result["offers"][0]
        assert offer["price"] == 0.76
        assert offer["standing_charge_annual"] == 84.0
        assert "price_f2" not in offer
        assert offer["cost"] == pytest.approx(4342.5 * 0.76 + 84, abs=0.01)

    def test_time_of_use_prices_are_listed_per_band(self):
        usage = {"bands": {"F1": 1.0, "F2": 1.0, "F3": 1.0}, "total": 3.0, "days": 0}
        own = {"pricing": {"base": 0.3, "f2": 0.2, "f3": 0.1}}
        result = compare_offers(usage, own, [])
        assert result["current_prices"] == {
            "price": 0.3,
            "price_f2": 0.2,
            "price_f3": 0.1,
            "standing_charge_annual": None,
        }

    def test_time_of_use_offer_lists_its_band_prices(self):
        usage = {"bands": {"F1": 1.0, "F2": 1.0, "F3": 1.0}, "total": 3.0, "days": 0}
        offer = {
            "fullName": "Fissa bioraria",
            "params": {
                "productType": "FIXED_TIME_OF_USE",
                "consumptionCharge": "0.3",
                "consumptionChargeF2": "0.2",
                "consumptionChargeF3": "0.1",
            },
        }
        ranked = compare_offers(usage, None, [offer])["offers"][0]
        assert (ranked["price"], ranked["price_f2"], ranked["price_f3"]) == (
            0.3,
            0.2,
            0.1,
        )
        assert ranked["cost"] == pytest.approx(0.6)

    def test_indexed_current_product_has_no_prices(self):
        usage = electricity_usage(_days(30))
        result = compare_offers(usage, _own(0.0088, kind="VARIABLE"), [])
        assert result["current_prices"] == {}

    def test_is_indexed_reads_params_too(self):
        assert is_indexed({"params": {"productType": "VARIABLE"}})
        assert not is_indexed({"params": {"productType": "PLACET_FIXED"}})
        assert not is_indexed({})


def _coordinator(account_data):
    return make_coordinator(account_data, account=ACCOUNT)


class TestOfferComparisonSensor:
    ACCOUNT_DATA = {
        "electricity_daily": _days(365),
        "current_electricity_product": _own(0.1386),
        "current_gas_product": _own(0.345, standing=84.0),
        "bills": {
            "gas": {
                "monthly": [
                    {"month": f"2026-{m:02d}-01", "consumption": 10.0}
                    for m in range(1, 13)
                ]
            }
        },
    }

    def _public(self):
        public = MagicMock()
        public.data = {
            "electricity": [_offer("Fissa 12M", 0.187), _offer("Fissa 24M", 0.12)],
            "gas": [_offer("Fissa 12M Gas", 0.76, standing=84.0)],
        }
        return public

    def test_electricity_sensor(self):
        sensor = OctopusOfferComparisonSensor(
            ACCOUNT, _coordinator(self.ACCOUNT_DATA), self._public(), "electricity"
        )
        assert sensor.native_value == pytest.approx(2190 * (0.1386 - 0.12), abs=0.01)
        attributes = sensor.extra_state_attributes
        assert attributes["cheapest_offer"] == "Fissa 24M"
        assert attributes["current_offer"] == "Octopus Fissa 12M"
        assert attributes["consumption_f3"] == 1095.0
        assert attributes["period_days"] == 365
        assert len(attributes["offers"]) == 2
        assert (
            sensor._attr_unique_id == f"octopus_{ACCOUNT}_electricity_offer_comparison"
        )

    def test_gas_sensor_negative_when_current_is_cheapest(self):
        sensor = OctopusOfferComparisonSensor(
            ACCOUNT, _coordinator(self.ACCOUNT_DATA), self._public(), "gas"
        )
        assert sensor.native_value == pytest.approx(120 * (0.345 - 0.76), abs=0.01)
        assert "consumption_f1" not in sensor.extra_state_attributes

    def test_no_value_without_offers(self):
        public = MagicMock()
        public.data = None
        sensor = OctopusOfferComparisonSensor(
            ACCOUNT, _coordinator(self.ACCOUNT_DATA), public, "gas"
        )
        assert sensor.native_value is None

    def test_built_only_with_the_data_it_needs(self):
        coordinator = _coordinator(self.ACCOUNT_DATA)
        built = _build_sensors_for_account(
            ACCOUNT,
            coordinator,
            self.ACCOUNT_DATA,
            public_products_coordinator=self._public(),
        )
        kinds = sorted(
            s._commodity for s in built if isinstance(s, OctopusOfferComparisonSensor)
        )
        assert kinds == ["electricity", "gas"]
        without_public = _build_sensors_for_account(
            ACCOUNT, coordinator, self.ACCOUNT_DATA
        )
        assert not any(
            isinstance(s, OctopusOfferComparisonSensor) for s in without_public
        )
