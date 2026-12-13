"""Tests for sensor.py — dispatch window logic and meter reading sensors."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

from custom_components.octopus_energy_it.sensor import (
    OctopusElectricityLastDailyReadingSensor,
    OctopusElectricityLastReadingSensor,
    OctopusElectricityPriceSensor,
    OctopusEvNextDispatchEndSensor,
    OctopusEvNextDispatchStartSensor,
    _effective_dispatch_window,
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


class TestEffectiveDispatchWindow:
    """Tests for the _effective_dispatch_window helper."""

    def test_active_and_future_returns_active(self):
        """When both current and future dispatches exist, the active one wins."""
        account_data = {
            "current_start": _T_1601,
            "current_end": _T_1701,
            "next_start": _T_1700,
            "next_end": _T_1800,
        }
        start, end = _effective_dispatch_window(account_data)
        assert start == _T_1601
        assert end == _T_1701

    def test_only_future_returns_future(self):
        """When current_start is absent, fall through to next_start / next_end."""
        account_data = {
            "next_start": _T_1700,
            "next_end": _T_1800,
        }
        start, end = _effective_dispatch_window(account_data)
        assert start == _T_1700
        assert end == _T_1800

    def test_only_active_returns_active(self):
        """Only current_start / current_end present — returns them."""
        account_data = {
            "current_start": _T_1601,
            "current_end": _T_1701,
        }
        start, end = _effective_dispatch_window(account_data)
        assert start == _T_1601
        assert end == _T_1701

    def test_no_dispatches_returns_none_none(self):
        """Empty account data yields (None, None)."""
        start, end = _effective_dispatch_window({})
        assert start is None
        assert end is None

    def test_current_start_none_explicit_falls_back_to_next(self):
        """Explicit None for current_start triggers fall-through to next_*."""
        account_data = {
            "current_start": None,
            "current_end": _T_1701,
            "next_start": _T_1800,
            "next_end": _T_1900,
        }
        start, end = _effective_dispatch_window(account_data)
        assert start == _T_1800
        assert end == _T_1900

    def test_missing_next_end_returns_none_end(self):
        """Only future start set (edge case) — end is None."""
        account_data = {"next_start": _T_1700}
        start, end = _effective_dispatch_window(account_data)
        assert start == _T_1700
        assert end is None


# ---------------------------------------------------------------------------
# OctopusEvNextDispatchStartSensor.native_value
# ---------------------------------------------------------------------------


class TestOctopusEvNextDispatchStartSensor:
    """Tests for OctopusEvNextDispatchStartSensor.native_value."""

    def _sensor(self, account_data):
        coord = _make_coordinator(account_data)
        return _make_sensor(OctopusEvNextDispatchStartSensor, coord)

    def test_active_dispatch_plus_future_returns_active_start(self):
        sensor = self._sensor(
            {
                "current_start": _T_1601,
                "current_end": _T_1701,
                "next_start": _T_1700,
                "next_end": _T_1800,
            }
        )
        assert sensor.native_value == _T_1601

    def test_only_future_dispatch_returns_future_start(self):
        sensor = self._sensor(
            {
                "next_start": _T_1700,
                "next_end": _T_1800,
            }
        )
        assert sensor.native_value == _T_1700

    def test_no_dispatches_returns_none(self):
        sensor = self._sensor({})
        assert sensor.native_value is None

    def test_no_coordinator_data_returns_none(self):
        coord = MagicMock()
        coord.data = None
        sensor = _make_sensor(OctopusEvNextDispatchStartSensor, coord)
        assert sensor.native_value is None


# ---------------------------------------------------------------------------
# OctopusEvNextDispatchEndSensor.native_value
# ---------------------------------------------------------------------------


class TestOctopusEvNextDispatchEndSensor:
    """Tests for OctopusEvNextDispatchEndSensor.native_value."""

    def _sensor(self, account_data):
        coord = _make_coordinator(account_data)
        return _make_sensor(OctopusEvNextDispatchEndSensor, coord)

    def test_active_dispatch_plus_future_returns_active_end(self):
        sensor = self._sensor(
            {
                "current_start": _T_1601,
                "current_end": _T_1701,
                "next_start": _T_1700,
                "next_end": _T_1800,
            }
        )
        assert sensor.native_value == _T_1701

    def test_only_future_dispatch_returns_future_end(self):
        sensor = self._sensor(
            {
                "next_start": _T_1700,
                "next_end": _T_1800,
            }
        )
        assert sensor.native_value == _T_1800

    def test_no_dispatches_returns_none(self):
        sensor = self._sensor({})
        assert sensor.native_value is None

    def test_no_coordinator_data_returns_none(self):
        coord = MagicMock()
        coord.data = None
        sensor = _make_sensor(OctopusEvNextDispatchEndSensor, coord)
        assert sensor.native_value is None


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
