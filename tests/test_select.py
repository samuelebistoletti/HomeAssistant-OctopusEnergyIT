"""Tests for select.py: the ready-by time select."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.octopus_energy_it.select import (
    OctopusDeviceTargetTimeSelect,
    _build_time_options,
    async_setup_entry,
)

from .conftest import ACCOUNT_NUMBER, make_coordinator

DEVICE_ID = "device-1"


def _device(**overrides) -> dict:
    device = {
        "id": DEVICE_ID,
        "name": "My Car",
        "preferences": {"schedules": [{"max": 80, "time": "07:00:00"}]},
        "preferenceSetting": {
            "scheduleSettings": [
                {"timeFrom": "06:00", "timeTo": "08:00", "timeStep": 60}
            ]
        },
    }
    device.update(overrides)
    return device


def _select(device=None, *, success=True):
    coordinator = make_coordinator({"devices": [device or _device()]})
    api = MagicMock()
    api.set_device_preferences = AsyncMock(return_value=success)
    select = OctopusDeviceTargetTimeSelect(ACCOUNT_NUMBER, DEVICE_ID, coordinator, api)
    return select, coordinator, api


class TestTimeOptions:
    def test_options_follow_the_schedule_settings(self):
        assert _build_time_options(_device()) == ["06:00", "07:00", "08:00"]

    def test_no_device_has_no_options(self):
        assert _build_time_options(None) == []

    @pytest.mark.parametrize("step", [0, -5, "x", None])
    def test_unusable_step_falls_back_to_half_hours(self, step):
        device = _device(
            preferenceSetting={
                "scheduleSettings": [
                    {"timeFrom": "06:00", "timeTo": "07:00", "timeStep": step}
                ]
            }
        )
        assert _build_time_options(device) == ["06:00", "06:30", "07:00"]

    def test_unreadable_window_has_no_options(self):
        device = _device(
            preferenceSetting={
                "scheduleSettings": [{"timeFrom": "soon", "timeTo": "later"}]
            }
        )
        assert _build_time_options(device) == []


class TestReadyTimeSelect:
    def test_state_and_identity(self):
        select, _coordinator, _api = _select()
        assert select._attr_unique_id == (
            f"octopus_{ACCOUNT_NUMBER}_{DEVICE_ID}_target_time_select"
        )
        assert select.current_option == "07:00"
        assert select.options == ["06:00", "07:00", "08:00"]
        assert select.translation_placeholders == {
            "account": ACCOUNT_NUMBER,
            "device": "My Car",
        }

    def test_missing_device_has_no_state(self):
        select, coordinator, _api = _select()
        coordinator.data = {ACCOUNT_NUMBER: {"devices": []}}
        assert select.current_option is None
        assert select.options == []
        assert select.translation_placeholders["device"] == DEVICE_ID

    async def test_selecting_sends_the_time_and_updates_the_schedule(self):
        select, coordinator, api = _select()
        await select.async_select_option("08:00")

        api.set_device_preferences.assert_awaited_once_with(
            DEVICE_ID, 80, "08:00", time_window=("06:00", "08:00")
        )
        schedule = coordinator.data[ACCOUNT_NUMBER]["devices"][0]["preferences"][
            "schedules"
        ][0]
        assert schedule["time"] == "08:00:00"
        coordinator.async_set_updated_data.assert_called_once()
        coordinator.async_request_refresh.assert_awaited_once()

    async def test_option_outside_the_window_is_refused(self):
        select, _coordinator, api = _select()
        with pytest.raises(HomeAssistantError) as err:
            await select.async_select_option("12:00")
        assert err.value.translation_key == "invalid_ready_time"
        api.set_device_preferences.assert_not_awaited()

    async def test_refused_update_raises_and_keeps_the_schedule(self):
        select, coordinator, _api = _select(success=False)
        with pytest.raises(HomeAssistantError) as err:
            await select.async_select_option("08:00")
        assert err.value.translation_key == "ready_time_update_failed"
        assert select.current_option == "07:00"
        coordinator.async_request_refresh.assert_not_awaited()


class TestSetup:
    async def _entities(self, devices):
        coordinator = make_coordinator({"devices": devices})
        entry = MagicMock()
        entry.data = {"account_numbers": [ACCOUNT_NUMBER]}
        entry.runtime_data.coordinator = coordinator
        added = []
        await async_setup_entry(MagicMock(), entry, added.extend)
        return added

    async def test_one_select_per_device_with_a_schedule(self):
        entities = await self._entities(
            [_device(), _device(id="device-2"), {"id": "no-schedule"}, "junk"]
        )
        assert [entity._device_id for entity in entities] == [DEVICE_ID, "device-2"]

    async def test_device_without_the_preferences_capability_is_skipped(self):
        other = {"__typename": "FlexSuspendDeviceCapability"}
        assert await self._entities([_device(capabilities=[other])]) == []


class TestUpdateLocalSchedule:
    def test_missing_device_changes_nothing_and_sends_no_update(self):
        select, coordinator, _api = _select()
        coordinator.data = {ACCOUNT_NUMBER: {"devices": []}}
        select._update_local_schedule(target_time="08:00")
        coordinator.async_set_updated_data.assert_not_called()

    def test_missing_coordinator_data_does_not_raise(self):
        select, coordinator, _api = _select()
        coordinator.data = None
        select._update_local_schedule(target_time="08:00")
        coordinator.async_set_updated_data.assert_not_called()

    def test_updates_the_shared_device_and_signals_with_a_new_dict(self):
        select, coordinator, _api = _select()
        before = coordinator.data
        select._update_local_schedule(target_percentage=60, target_time="06:00:00")
        schedule = before[ACCOUNT_NUMBER]["devices"][0]["preferences"]["schedules"][0]
        assert schedule == {"max": 60, "time": "06:00:00"}
        (sent,) = coordinator.async_set_updated_data.call_args.args
        assert sent == before
        assert sent is not before

    def test_device_without_a_schedule_still_signals(self):
        select, coordinator, _api = _select(_device(preferences={}))
        select._update_local_schedule(target_time="08:00")
        coordinator.async_set_updated_data.assert_called_once()
