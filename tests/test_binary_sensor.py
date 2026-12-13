"""Tests for binary_sensor.py — IntelligentDispatchingBinarySensor."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from custom_components.octopus_energy_it.binary_sensor import (
    OctopusIntelligentDispatchingBinarySensor,
)

from .conftest import make_coordinator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ACCOUNT = "A-TEST001"
_UTC = UTC

# A fixed "now" we can control via patch
_NOW = datetime(2024, 1, 15, 17, 30, 0, tzinfo=_UTC)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _make_coordinator(planned_dispatches: list):
    return make_coordinator(
        {"devices": [{"id": "dev-001"}], "planned_dispatches": planned_dispatches},
        account=ACCOUNT,
    )


def _make_sensor(coordinator) -> OctopusIntelligentDispatchingBinarySensor:
    return OctopusIntelligentDispatchingBinarySensor(ACCOUNT, coordinator)


def _sensor_with_dispatches(
    dispatches: list,
) -> OctopusIntelligentDispatchingBinarySensor:
    return _make_sensor(_make_coordinator(dispatches))


# ---------------------------------------------------------------------------
# OctopusIntelligentDispatchingBinarySensor.is_on
# ---------------------------------------------------------------------------


class TestIntelligentDispatchingBinarySensorIsOn:
    """Tests for OctopusIntelligentDispatchingBinarySensor.is_on."""

    def _is_on(self, dispatches, now=_NOW):
        """Helper: evaluate is_on with a fixed 'now'.

        The production code does `from homeassistant.util.dt import utcnow`,
        so `utcnow` is bound directly in the binary_sensor module namespace.
        We must patch it there, not on the dt stub module.
        """
        sensor = _sensor_with_dispatches(dispatches)
        target = "custom_components.octopus_energy_it.binary_sensor.utcnow"
        with patch(target, return_value=now):
            return sensor.is_on

    # ------------------------------------------------------------------
    # Dispatch containing 'now'
    # ------------------------------------------------------------------

    def test_dispatch_window_containing_now_is_on_true(self):
        """A dispatch whose window contains the current time → is_on=True."""
        dispatches = [
            {
                "start": _iso(_NOW - timedelta(minutes=30)),
                "end": _iso(_NOW + timedelta(minutes=30)),
            }
        ]
        assert self._is_on(dispatches) is True

    def test_dispatch_starting_exactly_at_now_is_on_true(self):
        """Boundary: start == now → active (start <= now <= end)."""
        dispatches = [
            {
                "start": _iso(_NOW),
                "end": _iso(_NOW + timedelta(hours=1)),
            }
        ]
        assert self._is_on(dispatches) is True

    def test_dispatch_ending_exactly_at_now_is_on_true(self):
        """Boundary: end == now → still active (start <= now <= end)."""
        dispatches = [
            {
                "start": _iso(_NOW - timedelta(hours=1)),
                "end": _iso(_NOW),
            }
        ]
        assert self._is_on(dispatches) is True

    # ------------------------------------------------------------------
    # Future dispatch
    # ------------------------------------------------------------------

    def test_dispatch_in_future_is_on_false(self):
        """Dispatch that hasn't started yet → is_on=False."""
        dispatches = [
            {
                "start": _iso(_NOW + timedelta(hours=1)),
                "end": _iso(_NOW + timedelta(hours=2)),
            }
        ]
        assert self._is_on(dispatches) is False

    # ------------------------------------------------------------------
    # Past dispatch
    # ------------------------------------------------------------------

    def test_dispatch_in_past_is_on_false(self):
        """Dispatch that already ended → is_on=False."""
        dispatches = [
            {
                "start": _iso(_NOW - timedelta(hours=2)),
                "end": _iso(_NOW - timedelta(hours=1)),
            }
        ]
        assert self._is_on(dispatches) is False

    # ------------------------------------------------------------------
    # Empty / missing dispatches
    # ------------------------------------------------------------------

    def test_empty_planned_dispatches_is_on_false(self):
        assert self._is_on([]) is False

    def test_no_planned_dispatches_key_is_on_false(self):
        """Account data has no planned_dispatches key at all."""
        coordinator = MagicMock()
        coordinator.data = {ACCOUNT: {"devices": [{"id": "dev-001"}]}}
        coordinator.last_update_success = True
        sensor = _make_sensor(coordinator)
        assert sensor.is_on is False

    def test_no_coordinator_data_is_on_false(self):
        coordinator = MagicMock()
        coordinator.data = None
        coordinator.last_update_success = True
        sensor = _make_sensor(coordinator)
        assert sensor.is_on is False

    # ------------------------------------------------------------------
    # Multiple dispatches — only one active
    # ------------------------------------------------------------------

    def test_multiple_dispatches_one_active_returns_true(self):
        """Among several dispatches, the one containing now activates the sensor."""
        dispatches = [
            # past
            {
                "start": _iso(_NOW - timedelta(hours=3)),
                "end": _iso(_NOW - timedelta(hours=2)),
            },
            # active
            {
                "start": _iso(_NOW - timedelta(minutes=15)),
                "end": _iso(_NOW + timedelta(minutes=15)),
            },
            # future
            {
                "start": _iso(_NOW + timedelta(hours=1)),
                "end": _iso(_NOW + timedelta(hours=2)),
            },
        ]
        assert self._is_on(dispatches) is True

    def test_multiple_dispatches_none_active_returns_false(self):
        dispatches = [
            {
                "start": _iso(_NOW - timedelta(hours=3)),
                "end": _iso(_NOW - timedelta(hours=2)),
            },
            {
                "start": _iso(_NOW + timedelta(hours=1)),
                "end": _iso(_NOW + timedelta(hours=2)),
            },
        ]
        assert self._is_on(dispatches) is False

    # ------------------------------------------------------------------
    # Malformed dispatch entries are skipped gracefully
    # ------------------------------------------------------------------

    def test_dispatch_missing_start_is_skipped(self):
        dispatches = [
            {"end": _iso(_NOW + timedelta(hours=1))},
        ]
        assert self._is_on(dispatches) is False

    def test_dispatch_missing_end_is_skipped(self):
        dispatches = [
            {"start": _iso(_NOW - timedelta(hours=1))},
        ]
        assert self._is_on(dispatches) is False

    def test_dispatch_with_invalid_datetime_string_is_skipped(self):
        """Invalid datetime strings must not raise — sensor returns False."""
        dispatches = [
            {"start": "not-a-date", "end": "also-not-a-date"},
        ]
        # Should not raise; sensor treats the dispatch as non-active
        result = self._is_on(dispatches)
        assert result is False

    # ------------------------------------------------------------------
    # Account not in coordinator data
    # ------------------------------------------------------------------

    def test_account_not_in_coordinator_data_is_on_false(self):
        coordinator = MagicMock()
        coordinator.data = {"OTHER-ACCOUNT": {"planned_dispatches": []}}
        coordinator.last_update_success = True
        sensor = _make_sensor(coordinator)
        assert sensor.is_on is False


# ---------------------------------------------------------------------------
# OctopusIntelligentDispatchingBinarySensor.available
# ---------------------------------------------------------------------------


class TestIntelligentDispatchingBinarySensorAvailable:
    """Tests for OctopusIntelligentDispatchingBinarySensor.available."""

    def test_available_when_coordinator_ok_and_account_present(self):
        coordinator = _make_coordinator([])
        coordinator.last_update_success = True
        sensor = _make_sensor(coordinator)
        assert sensor.available is True

    def test_unavailable_when_coordinator_update_failed(self):
        coordinator = _make_coordinator([])
        coordinator.last_update_success = False
        sensor = _make_sensor(coordinator)
        assert sensor.available is False

    def test_unavailable_when_coordinator_data_is_none(self):
        coordinator = MagicMock()
        coordinator.data = None
        coordinator.last_update_success = True
        sensor = _make_sensor(coordinator)
        assert sensor.available is False

    def test_unavailable_when_coordinator_data_not_dict(self):
        coordinator = MagicMock()
        coordinator.data = ["not", "a", "dict"]
        coordinator.last_update_success = True
        sensor = _make_sensor(coordinator)
        assert sensor.available is False

    def test_unavailable_when_account_not_in_data(self):
        coordinator = MagicMock()
        coordinator.data = {"OTHER-ACCOUNT": {}}
        coordinator.last_update_success = True
        sensor = _make_sensor(coordinator)
        assert sensor.available is False

    def test_unavailable_when_coordinator_is_none(self):
        sensor = _make_sensor(MagicMock())
        sensor.coordinator = None
        assert sensor.available is False
