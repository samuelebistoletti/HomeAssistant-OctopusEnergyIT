"""Regression tests for defects found in the entity platforms and services.

Each comment or docstring describes the defect as it was before the fix.
Nothing is sent to Octopus.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest

from custom_components.octopus_energy_it import (
    sensor as sensor_mod,
    services as services_mod,
)
from custom_components.octopus_energy_it.octopus_energy_it import OctopusEnergyIT
from custom_components.octopus_energy_it.select import OctopusDeviceTargetTimeSelect
from custom_components.octopus_energy_it.switch import OctopusSwitch

from .conftest import make_coordinator

ACCOUNT = "A-1B2C3D4E"
DEVICE_ID = "00000000-0000-0000-0000-000000000001"


def _coordinator(account_data: dict) -> MagicMock:
    return make_coordinator(account_data, account=ACCOUNT)


def _recorded_attributes(entity) -> dict:
    """Return the attributes the recorder stores for *entity*."""
    hidden = getattr(entity, "_unrecorded_attributes", frozenset())
    return {
        key: value
        for key, value in entity.extra_state_attributes.items()
        if key not in hidden
    }


# ---------------------------------------------------------------------------
# 1. Contract start sensors show the UTC date, one day before the real one
# ---------------------------------------------------------------------------
#
# Kraken answers agreement dates in UTC: a contract starting on 1 November
# (midnight, Europe/Rome) comes as "2026-10-31T23:00:00+00:00". The sensors
# take the date of that string as it is, so they show 31/10/2026.


@pytest.mark.parametrize(
    ("cls", "key", "valid_from", "expected"),
    [
        (
            sensor_mod.OctopusElectricityContractStartSensor,
            "electricity_contract_start",
            "2026-10-31T23:00:00+00:00",  # winter time, UTC+1
            "01/11/2026",
        ),
        (
            sensor_mod.OctopusElectricityContractStartSensor,
            "electricity_contract_start",
            "2025-04-30T22:00:00+00:00",  # summer time, UTC+2
            "01/05/2025",
        ),
        (
            sensor_mod.OctopusGasContractStartSensor,
            "gas_contract_start",
            "2026-01-31T23:00:00+00:00",
            "01/02/2026",
        ),
    ],
)
def test_contract_start_is_the_local_date(cls, key, valid_from, expected):
    sensor = cls(ACCOUNT, _coordinator({key: valid_from}))

    assert sensor.native_value == expected


@pytest.mark.parametrize(
    ("cls", "key"),
    [
        (sensor_mod.OctopusElectricityContractEndSensor, "electricity_contract_end"),
        (sensor_mod.OctopusGasContractEndSensor, "gas_contract_end"),
    ],
)
def test_contract_end_is_the_last_valid_local_day(cls, key):
    """``validTo`` is an exclusive end at local midnight: the day before counts."""
    sensor = cls(ACCOUNT, _coordinator({key: "2027-10-31T23:00:00+00:00"}))

    assert sensor.native_value == "31/10/2027"


def test_plain_dates_are_not_shifted():
    sensor = sensor_mod.OctopusElectricityContractStartSensor(
        ACCOUNT, _coordinator({"electricity_contract_start": "2026-11-01"})
    )

    assert sensor.native_value == "01/11/2026"


# ---------------------------------------------------------------------------
# 2. Ready-by time select has no options without schedule settings
# ---------------------------------------------------------------------------
#
# ``preferenceSetting`` (and its ``timeFrom``/``timeTo``) is nullable in the
# Kraken schema. The service action and the number entity fall back to the
# default 04:00-17:00 window, the select is still created but offers nothing:
# its state is unknown and every choice is refused.


def _device(preference_setting) -> dict:
    return {
        "id": DEVICE_ID,
        "name": "Test EV",
        "deviceType": "ELECTRIC_VEHICLES",
        "status": {"currentState": "SMART_CONTROL_CAPABLE", "isSuspended": False},
        "preferences": {
            "schedules": [{"dayOfWeek": "MONDAY", "max": 80, "time": "07:00:00"}]
        },
        "preferenceSetting": preference_setting,
    }


@pytest.mark.parametrize(
    "preference_setting",
    [
        None,
        {"scheduleSettings": []},
        {"scheduleSettings": [{"timeFrom": None, "timeTo": None, "timeStep": 30}]},
    ],
    ids=["no-setting", "no-schedule-settings", "null-time-window"],
)
def test_ready_time_select_offers_the_default_window(preference_setting):
    coordinator = _coordinator({"devices": [_device(preference_setting)]})
    select = OctopusDeviceTargetTimeSelect(
        account_number=ACCOUNT,
        device_id=DEVICE_ID,
        coordinator=coordinator,
        api=MagicMock(),
    )

    assert select.current_option == "07:00"
    # Home Assistant shows "unknown" when the current option is not listed.
    assert select.current_option in select.options


# ---------------------------------------------------------------------------
# 3. Smart-control switch hides a refused command
# ---------------------------------------------------------------------------
#
# When Kraken refuses (or does not answer) the suspension change, the switch
# goes back to its previous state and the action ends without any error: the
# user, or the automation, is told that it worked. The boost switch, the
# number and the select raise HomeAssistantError in the same situation.


@pytest.mark.parametrize("method", ["async_turn_on", "async_turn_off"])
async def test_smart_control_switch_reports_a_refused_command(method):
    device = {"id": DEVICE_ID, "status": {"isSuspended": False}}
    api = MagicMock()
    # change_device_suspension answers None when Kraken refuses the change.
    api.change_device_suspension = AsyncMock(return_value=None)
    switch = OctopusSwitch(api, device, _coordinator({"devices": [device]}), ACCOUNT)
    switch.async_write_ha_state = MagicMock()

    with pytest.raises(HomeAssistantError):
        await getattr(switch, method)()

    # The optimistic state is still rolled back.
    assert switch.is_on is True


# ---------------------------------------------------------------------------
# 4. set_device_preferences: the error for a bad time names the wrong window
# ---------------------------------------------------------------------------
#
# An unparsable ``target_time`` is reported with a hard-coded 04:00-17:00
# window, also for a device whose window is 04:00-11:00.


async def test_invalid_target_time_error_names_the_device_window():
    device = _device(
        {
            "scheduleSettings": [
                {"timeFrom": "04:00:00", "timeTo": "11:00:00", "timeStep": 30}
            ]
        }
    )
    api = MagicMock()
    api.format_time_to_hh_mm = OctopusEnergyIT.format_time_to_hh_mm
    api.set_device_preferences = AsyncMock(return_value=True)
    runtime = SimpleNamespace(api=api, coordinator=_coordinator({"devices": [device]}))
    hass = MagicMock()
    hass.config_entries.async_entries = MagicMock(
        return_value=[
            SimpleNamespace(state=ConfigEntryState.LOADED, runtime_data=runtime)
        ]
    )
    call = SimpleNamespace(
        hass=hass,
        data={
            "device_id": DEVICE_ID,
            "target_percentage": 80,
            "target_time": "half past six",
        },
    )

    with pytest.raises(ServiceValidationError) as err:
        await services_mod._async_set_device_preferences(call)

    assert err.value.translation_key == "invalid_target_time"
    placeholders = err.value.translation_placeholders
    assert (placeholders["start"], placeholders["end"]) == ("04:00", "11:00")


# ---------------------------------------------------------------------------
# 5. Performance: attributes that change at every update fill the recorder
# ---------------------------------------------------------------------------


def test_ev_status_recorded_attributes_are_stable_between_updates():
    """``last_synced_at`` changes every 30 s, so every update is a new row.

    Measured on the dev instance: 636 states with 635 different attribute
    sets (about 1.2 kB each) in 5.2 hours for this one sensor.
    """
    coordinator = _coordinator({"devices": [_device(None)]})
    start = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    ticks = iter(start + timedelta(seconds=30 * step) for step in range(10))

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(ticks)

    with patch.object(sensor_mod, "datetime", _Clock):
        sensor = sensor_mod.OctopusEVChargeStatusSensor(ACCOUNT, coordinator)
        sensor.async_write_ha_state = MagicMock()
        first = _recorded_attributes(sensor)
        sensor._handle_coordinator_update()  # 30 s later, same device data
        second = _recorded_attributes(sensor)

    assert first == second


_TERMS_URL = (
    "https://s3.eu-south-1.amazonaws.com/documents/terms.pdf"
    "?X-Amz-Date={stamp}&X-Amz-Signature={signature}"
)


def _product(stamp: str, signature: str) -> dict:
    return {
        "code": "000129ESFML88XXXXXXXXOCTOFIXv187",
        "displayName": "Octopus Fissa 12M",
        "fullName": "Octopus Fissa 12M",
        "termsAndConditionsUrl": _TERMS_URL.format(stamp=stamp, signature=signature),
        "pricing": {"base": 0.1958},
        "params": {"consumptionCharge": "0.1958"},
    }


@pytest.mark.parametrize(
    ("cls", "key"),
    [
        (sensor_mod.OctopusElectricityProductInfoSensor, "current_electricity_product"),
        (sensor_mod.OctopusGasProductInfoSensor, "current_gas_product"),
    ],
)
def test_product_recorded_attributes_ignore_the_signed_terms_link(cls, key):
    """``terms_url`` is a pre-signed S3 link that Kraken renews at every answer.

    Measured on the dev instance: a new 3.5-4.3 kB attribute set every account
    refresh (15 minutes) for each product sensor, with nothing else changed.
    """
    coordinator = _coordinator({key: _product("20261213T120000Z", "aaaa")})
    sensor = cls(ACCOUNT, coordinator)
    first = _recorded_attributes(sensor)

    coordinator.data = {ACCOUNT: {key: _product("20261213T121500Z", "bbbb")}}
    second = _recorded_attributes(sensor)

    assert first == second


def test_public_tariff_recorded_attributes_ignore_the_signed_terms_link():
    """Same link on the public tariff sensors, renewed at every hourly scrape."""
    coordinator = MagicMock()
    coordinator.data = {"electricity": [_product("20261213T120000Z", "aaaa")]}
    sensor = sensor_mod.OctopusPublicTariffSensor(
        coordinator,
        product_code="000129ESFML88XXXXXXXXOCTOFIXv187",
        source="electricity",
        device_identifier="octopus_public_tariffs",
        product_name="Octopus Fissa 12M",
    )
    first = _recorded_attributes(sensor)

    coordinator.data = {"electricity": [_product("20261213T130000Z", "bbbb")]}
    second = _recorded_attributes(sensor)

    assert first == second


def _device_entities():
    """One entity of each class that is named after its smart device."""
    from custom_components.octopus_energy_it.number import (
        OctopusDeviceChargeTargetNumber,
    )
    from custom_components.octopus_energy_it.select import OctopusDeviceTargetTimeSelect
    from custom_components.octopus_energy_it.sensor import (
        OctopusLastChargingSessionSensor,
    )
    from custom_components.octopus_energy_it.switch import (
        BoostChargeSwitch,
        OctopusSwitch,
    )

    device = {
        "id": "dev-1",
        "name": "Tesla\nModel 3",
        "deviceType": "ELECTRIC_VEHICLES",
    }
    coordinator = _coordinator({"devices": [device]})
    api = MagicMock()
    return {
        ("switch", "ev_charge_smart_control"): OctopusSwitch(
            api, device, coordinator, ACCOUNT
        ),
        ("switch", "ev_boost_charge"): BoostChargeSwitch(
            coordinator, api, "dev-1", device["name"], ACCOUNT
        ),
        ("number", "ev_charge_target_number"): OctopusDeviceChargeTargetNumber(
            ACCOUNT, "dev-1", coordinator, api
        ),
        ("select", "ev_ready_time_select"): OctopusDeviceTargetTimeSelect(
            ACCOUNT, "dev-1", coordinator, api
        ),
        ("sensor", "last_charging_session"): OctopusLastChargingSessionSensor(
            ACCOUNT, coordinator, "dev-1"
        ),
    }


@pytest.mark.parametrize(
    "path",
    [
        "strings.json",
        "translations/en.json",
        "translations/it.json",
        "translations/de.json",
    ],
)
def test_the_entities_of_a_smart_device_are_named_after_it(path):
    """#55: an EV and a charger on one account had entities with the same names."""
    import json
    from pathlib import Path

    root = Path(__file__).parent.parent / "custom_components" / "octopus_energy_it"
    names = json.loads((root / path).read_text())["entity"]
    for (platform, key), entity in _device_entities().items():
        name = names[platform][key]["name"]
        assert entity._attr_translation_key == key
        # One line: the device name comes from the API.
        assert name.format(**entity.translation_placeholders).endswith(
            "(Tesla Model 3)"
        ), (platform, key)


def test_the_last_electricity_reading_date_is_the_day_of_the_last_reading():
    """#79: it was the day of the reading before, and nothing with one reading."""
    from custom_components.octopus_energy_it.sensor import (
        OctopusElectricityLastReadingDateSensor,
    )

    reading = {"start": "2026-11-01T00:00:00+01:00", "end": "2026-12-01T00:00:00+01:00"}
    sensor = OctopusElectricityLastReadingDateSensor(
        ACCOUNT, _coordinator({"electricity_last_reading": reading})
    )
    assert sensor.native_value == "01/12/2026"

    first = OctopusElectricityLastReadingDateSensor(
        ACCOUNT,
        _coordinator({"electricity_last_reading": {**reading, "start": None}}),
    )
    assert first.native_value == "01/12/2026"
