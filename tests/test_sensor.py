"""Tests for sensor.py — dispatch window logic and meter reading sensors."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from custom_components.octopus_energy_it.data_processor import dispatch_plan
from custom_components.octopus_energy_it.sensor import (
    OctopusElectricityLastDailyReadingSensor,
    OctopusElectricityLastReadingSensor,
    OctopusElectricityPriceSensor,
    OctopusEvNextDispatchEndSensor,
    OctopusEvNextDispatchStartSensor,
    OctopusEvPlannedDispatchesSensor,
)

from .conftest import make_coordinator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ACCOUNT = "A-TEST001"

_UTC = UTC

_T_1601 = datetime(2024, 1, 15, 16, 1, 0, tzinfo=_UTC)
_T_1700 = datetime(2024, 1, 15, 17, 0, 0, tzinfo=_UTC)
_T_1701 = datetime(2024, 1, 15, 17, 1, 0, tzinfo=_UTC)
_T_1800 = datetime(2024, 1, 15, 18, 0, 0, tzinfo=_UTC)
_T_1801 = datetime(2024, 1, 15, 18, 1, 0, tzinfo=_UTC)
_T_1900 = datetime(2024, 1, 15, 19, 0, 0, tzinfo=_UTC)


def _make_coordinator(account_data: dict):
    return make_coordinator(account_data, account=ACCOUNT)


def _make_sensor(cls, coordinator):
    return cls(ACCOUNT, coordinator)


def _plan(*windows, now=_T_1601):
    """Account data for dispatches given as (start, end[, kWh, type])."""
    dispatches = [
        {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "deltaKwh": extra[0] if extra else None,
            "type": extra[1] if len(extra) > 1 else None,
        }
        for start, end, *extra in windows
    ]
    return {"planned_dispatches": dispatches, **dispatch_plan(dispatches, now)}


_ACTIVE = (_T_1601, _T_1701, 4.5, "SMART")
_FUTURE = (_T_1800, _T_1900, 9.0, "BOOST")


@pytest.mark.parametrize(
    "cls", [OctopusEvNextDispatchStartSensor, OctopusEvNextDispatchEndSensor]
)
class TestNextDispatchSensorsWithoutData:
    def test_no_dispatches(self, cls):
        sensor = _make_sensor(cls, _make_coordinator(_plan()))
        assert sensor.native_value is None
        assert sensor.available is False

    def test_account_data_without_a_plan(self, cls):
        sensor = _make_sensor(cls, _make_coordinator({"devices": []}))
        assert sensor.native_value is None
        assert sensor.available is False

    def test_no_coordinator_data(self, cls):
        coord = MagicMock()
        coord.data = None
        sensor = _make_sensor(cls, coord)
        assert sensor.native_value is None
        assert sensor.extra_state_attributes == {}
        assert sensor.available is False

    def test_unavailable_after_a_failed_update(self, cls):
        coord = _make_coordinator(_plan(_ACTIVE))
        coord.last_update_success = False
        assert _make_sensor(cls, coord).available is False


class TestOctopusEvNextDispatchStartSensor:
    def _sensor(self, account_data):
        coord = _make_coordinator(account_data)
        return _make_sensor(OctopusEvNextDispatchStartSensor, coord)

    def test_active_dispatch_wins_over_the_next_one(self):
        sensor = self._sensor(_plan(_FUTURE, _ACTIVE))
        assert sensor.native_value == _T_1601
        assert sensor.available is True
        assert sensor.extra_state_attributes == {
            "end": _T_1701.isoformat(),
            "energy_kwh": 4.5,
            "type": "SMART",
        }

    def test_only_future_dispatch(self):
        sensor = self._sensor(_plan(_FUTURE))
        assert sensor.native_value == _T_1800
        assert sensor.extra_state_attributes == {
            "end": _T_1900.isoformat(),
            "energy_kwh": 9.0,
            "type": "BOOST",
        }


class TestOctopusEvNextDispatchEndSensor:
    def _sensor(self, account_data):
        coord = _make_coordinator(account_data)
        return _make_sensor(OctopusEvNextDispatchEndSensor, coord)

    def test_active_dispatch_wins_over_the_next_one(self):
        sensor = self._sensor(_plan(_FUTURE, _ACTIVE))
        assert sensor.native_value == _T_1701
        assert sensor.available is True
        assert sensor.extra_state_attributes == {
            "start": _T_1601.isoformat(),
            "energy_kwh": 4.5,
            "type": "SMART",
        }

    def test_only_future_dispatch(self):
        sensor = self._sensor(_plan(_FUTURE))
        assert sensor.native_value == _T_1900
        assert sensor.extra_state_attributes == {
            "start": _T_1800.isoformat(),
            "energy_kwh": 9.0,
            "type": "BOOST",
        }


class TestOctopusEvPlannedDispatchesSensor:
    def _sensor(self, account_data):
        coord = _make_coordinator(account_data)
        return _make_sensor(OctopusEvPlannedDispatchesSensor, coord)

    def test_counts_the_dispatches_and_lists_them_in_time_order(self):
        sensor = self._sensor(_plan(_FUTURE, _ACTIVE))
        assert sensor.native_value == 2
        assert sensor.extra_state_attributes == {
            "dispatches": [
                {
                    "start": _T_1601.isoformat(),
                    "end": _T_1701.isoformat(),
                    "energy_kwh": 4.5,
                    "type": "SMART",
                    "is_active": True,
                },
                {
                    "start": _T_1800.isoformat(),
                    "end": _T_1900.isoformat(),
                    "energy_kwh": 9.0,
                    "type": "BOOST",
                    "is_active": False,
                },
            ],
            "current_start": _T_1601.isoformat(),
            "current_end": _T_1701.isoformat(),
        }

    def test_no_dispatches(self):
        sensor = self._sensor(_plan())
        assert sensor.native_value == 0
        assert sensor.extra_state_attributes == {
            "dispatches": [],
            "current_start": None,
            "current_end": None,
        }
        assert sensor.available is True


# ---------------------------------------------------------------------------
# OctopusElectricityLastDailyReadingSensor.native_value
# ---------------------------------------------------------------------------


class TestOctopusElectricityLastDailyReadingSensor:
    """Tests for OctopusElectricityLastDailyReadingSensor.native_value."""

    def _sensor(self, reading):
        account_data = (
            {"electricity_last_reading": reading} if reading is not None else {}
        )
        coord = _make_coordinator(account_data)
        return _make_sensor(OctopusElectricityLastDailyReadingSensor, coord)

    def test_value_rounded_to_three_decimal_places(self):
        sensor = self._sensor({"value": "1.2345"})
        result = sensor.native_value
        assert result == 1.234
        # Confirm it is NOT rounded to 2 decimal places
        assert result != round(1.2345, 2)

    def test_value_exact_three_decimals_unchanged(self):
        sensor = self._sensor({"value": "100.123"})
        assert sensor.native_value == 100.123

    def test_value_needs_no_rounding(self):
        sensor = self._sensor({"value": "42.0"})
        assert sensor.native_value == 42.0

    def test_value_none_returns_none(self):
        sensor = self._sensor({"value": None})
        assert sensor.native_value is None

    def test_reading_absent_returns_none(self):
        sensor = self._sensor(None)
        assert sensor.native_value is None

    def test_integer_value_as_string(self):
        sensor = self._sensor({"value": "50"})
        assert sensor.native_value == 50.0

    def test_extra_precision_truncates_at_third_place(self):
        # round(1.23456, 3) == 1.235 (standard rounding)
        sensor = self._sensor({"value": "1.23456"})
        assert sensor.native_value == round(1.23456, 3)


# ---------------------------------------------------------------------------
# OctopusElectricityLastReadingSensor.native_value
# ---------------------------------------------------------------------------


class TestOctopusElectricityLastReadingSensor:
    """Tests for OctopusElectricityLastReadingSensor.native_value (end_register_value)."""

    def _sensor(self, reading):
        account_data = (
            {"electricity_last_reading": reading} if reading is not None else {}
        )
        coord = _make_coordinator(account_data)
        return _make_sensor(OctopusElectricityLastReadingSensor, coord)

    def test_value_rounded_to_three_decimal_places(self):
        sensor = self._sensor({"end_register_value": "100.123456"})
        assert sensor.native_value == 100.123

    def test_value_none_returns_none(self):
        sensor = self._sensor({"end_register_value": None})
        assert sensor.native_value is None

    def test_reading_absent_returns_none(self):
        sensor = self._sensor(None)
        assert sensor.native_value is None

    def test_integer_string_value(self):
        sensor = self._sensor({"end_register_value": "9999"})
        assert sensor.native_value == 9999.0

    def test_high_precision_rounding(self):
        sensor = self._sensor({"end_register_value": "0.9999"})
        assert sensor.native_value == round(0.9999, 3)

    def test_reading_without_end_register_key_returns_none(self):
        # Reading dict has no end_register_value key at all
        sensor = self._sensor({"value": "42.0"})
        assert sensor.native_value is None


# ---------------------------------------------------------------------------
# OctopusPublicTariffSensor — a new product version keeps the sensor available
# ---------------------------------------------------------------------------


def _public_product(code, name="Octopus Fissa 12M", charge="0.1958"):
    return {
        "code": code,
        "fullName": name,
        "params": {"consumptionCharge": charge},
    }


class TestOctopusPublicTariffSensor:
    def _sensor(self, data):
        from custom_components.octopus_energy_it.sensor import OctopusPublicTariffSensor

        coordinator = MagicMock()
        coordinator.data = data
        return OctopusPublicTariffSensor(
            coordinator,
            product_code="000129ESFML88XXXXXXXXOCTOFIXv187",
            source="electricity",
            device_identifier="octopus_public_tariffs",
            product_name="Octopus Fissa 12M",
        )

    def test_matches_the_code_it_was_created_with(self):
        sensor = self._sensor(
            {"electricity": [_public_product("000129ESFML88XXXXXXXXOCTOFIXv187")]}
        )
        assert sensor.available is True
        assert sensor.native_value == 0.1958

    def test_follows_a_new_version_of_the_same_product(self):
        # Octopus publishes a new version (new code) when the price changes:
        # the sensor must not stay unavailable until Home Assistant restarts.
        sensor = self._sensor(
            {
                "electricity": [
                    _public_product("000129ESFML88XXXXXXXXOCTOFIXv188", charge="0.18")
                ]
            }
        )
        assert sensor.available is True
        assert sensor.native_value == 0.18
        assert sensor.extra_state_attributes["code"].endswith("v188")

    def test_unavailable_when_the_product_is_gone(self):
        sensor = self._sensor(
            {"electricity": [_public_product("OTHER", name="Octopus Flex Mono")]}
        )
        assert sensor.available is False


class TestStaleAccountData:
    """After a failed update the price shows unavailable, not the last value."""

    def _sensor(self, last_update_success):
        coordinator = _make_coordinator(
            {"current_electricity_product": {"pricing": {"base": "0,12"}}}
        )
        coordinator.last_update_success = last_update_success
        return _make_sensor(OctopusElectricityPriceSensor, coordinator)

    def test_available_after_successful_update(self):
        sensor = self._sensor(True)
        assert sensor.native_value == 0.12
        assert sensor.available is True

    def test_unavailable_after_failed_update(self):
        assert self._sensor(False).available is False
