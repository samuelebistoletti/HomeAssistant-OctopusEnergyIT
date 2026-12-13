"""Tests for the helpers and mixins of entity.py."""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from custom_components.octopus_energy_it.entity import (
    CAPABILITY_BOOST,
    CAPABILITY_SUSPEND,
    PENDING_STATE_TIMEOUT,
    OctopusPendingStateMixin,
    device_supports,
    device_time_window,
    find_device,
)

from .conftest import ACCOUNT_NUMBER, make_coordinator

CAPS = [
    {"__typename": "FlexTriggerBoostChargeCapability"},
    {"__typename": "FlexUpdatePreferencesCapability"},
]


def test_listed_capability_is_supported():
    assert device_supports({"capabilities": CAPS}, CAPABILITY_BOOST) is True


def test_missing_capability_is_not_supported():
    assert device_supports({"capabilities": CAPS}, CAPABILITY_SUSPEND) is False


def test_unknown_capabilities_return_none():
    assert device_supports({}, CAPABILITY_BOOST) is None
    assert device_supports({"capabilities": None}, CAPABILITY_BOOST) is None


def test_time_window_from_schedule_settings():
    device = {
        "preferenceSetting": {
            "scheduleSettings": [{"timeFrom": "04:00:00", "timeTo": "11:00:00"}]
        }
    }
    assert device_time_window(device) == ("04:00", "11:00")


def test_time_window_defaults_without_settings():
    assert device_time_window({}) == ("04:00", "17:00")
    assert device_time_window(None) == ("04:00", "17:00")


from custom_components.octopus_energy_it.entity import boost_flags


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (
            {
                "currentState": "SMART_CONTROL_CAPABLE",
                "isSuspended": False,
            },
            (False, True),
        ),
        # A smart charge in progress can be boosted (was reported unavailable).
        (
            {
                "currentState": "SMART_CONTROL_IN_PROGRESS",
                "isSuspended": False,
            },
            (False, True),
        ),
        (
            {"currentState": "BOOSTING", "isSuspended": False},
            (True, True),
        ),
        (
            {
                "currentState": "SMART_CONTROL_CAPABLE",
                "isSuspended": True,
            },
            (False, False),
        ),
        (
            {
                "currentState": "LOST_CONNECTION",
                "isSuspended": False,
            },
            (False, False),
        ),
        # Still onboarding: not boostable.
        (
            {"currentState": "AUTHENTICATION_COMPLETE", "isSuspended": False},
            (False, False),
        ),
        ({}, (False, False)),
    ],
)
def test_boost_flags(status, expected):
    assert boost_flags({"status": status}) == expected


# ---------------------------------------------------------------------------
# find_device
# ---------------------------------------------------------------------------


def test_find_device_returns_the_device_of_the_account():
    car = {"id": "car", "name": "My Car"}
    coordinator = make_coordinator({"devices": [{"id": "charger"}, car]})
    assert find_device(coordinator, ACCOUNT_NUMBER, "car") is car


@pytest.mark.parametrize(
    "account_data",
    [
        {},
        {"devices": None},
        {"devices": "junk"},
        {"devices": ["junk", None, {"name": "no id"}, {"id": "other"}]},
    ],
)
def test_find_device_returns_none_when_the_device_is_not_there(account_data):
    coordinator = make_coordinator(account_data)
    assert find_device(coordinator, ACCOUNT_NUMBER, "car") is None


def test_find_device_survives_missing_coordinator_data():
    coordinator = make_coordinator({"devices": [{"id": "car"}]})
    assert find_device(coordinator, "A-OTHER", "car") is None
    coordinator.data = None
    assert find_device(coordinator, ACCOUNT_NUMBER, "car") is None


# ---------------------------------------------------------------------------
# OctopusPendingStateMixin: the one optimistic-state machine of the switches
# ---------------------------------------------------------------------------

_UTCNOW = "custom_components.octopus_energy_it.entity.utcnow"
_T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class _Switch(OctopusPendingStateMixin):
    _device_id = "device-under-test"

    def __init__(self) -> None:
        self.async_write_ha_state = MagicMock()


def _pending_switch(state: bool) -> _Switch:
    switch = _Switch()
    with patch(_UTCNOW, return_value=_T0):
        switch._set_pending(state)
    return switch


class TestPendingState:
    def test_nothing_pending_at_first(self):
        assert _Switch()._pending() is None

    @pytest.mark.parametrize("state", [True, False])
    def test_requested_state_is_shown_and_written(self, state):
        switch = _pending_switch(state)
        switch.async_write_ha_state.assert_called_once()
        with patch(_UTCNOW, return_value=_T0 + PENDING_STATE_TIMEOUT):
            assert switch._pending() is state

    def test_unconfirmed_state_is_dropped_after_the_timeout(self):
        switch = _pending_switch(True)
        late = _T0 + PENDING_STATE_TIMEOUT + timedelta(seconds=1)
        with patch(_UTCNOW, return_value=late):
            assert switch._pending() is None
        assert switch._pending_state is None
        assert switch._pending_until is None

    def test_confirmation_ends_the_wait(self):
        switch = _pending_switch(True)
        switch._confirm_pending(True)
        assert switch._pending() is None

    def test_other_state_does_not_confirm(self):
        switch = _pending_switch(True)
        switch._confirm_pending(False)
        with patch(_UTCNOW, return_value=_T0):
            assert switch._pending() is True

    def test_clear_drops_the_requested_state(self):
        switch = _pending_switch(False)
        switch._clear_pending()
        assert switch._pending() is None
