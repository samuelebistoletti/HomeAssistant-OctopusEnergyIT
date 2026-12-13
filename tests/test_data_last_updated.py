"""Tests for the "last updated" diagnostic sensors and the distributor phone."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from custom_components.octopus_energy_it import sensor as sensor_mod
from custom_components.octopus_energy_it.data_processor import data_fetched_at
from custom_components.octopus_energy_it.octopus_energy_it import (
    COMPREHENSIVE_QUERY,
    OctopusEnergyIT,
)
from custom_components.octopus_energy_it.sensor import (
    OctopusDataLastUpdatedSensor,
    OctopusElectricityMeterStatusSensor,
)

ACCOUNT = "A-TEST"
POD = "IT001E12345678"
PDR = "00881234567890"
DEVICE = "dev-1"
FAILED = {"errors": [{"message": "boom"}]}


def _api():
    api = OctopusEnergyIT("a@example.com", "pw")
    api._token_manager.set_token("tok", expiry=4102444800)
    return api


def _bills_page():
    return {
        "data": {
            "account": {
                "bills": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [{"node": {"id": "1"}}],
                }
            }
        }
    }


def _sessions_page():
    return {
        "data": {
            "devices": [
                {
                    "id": DEVICE,
                    "chargingSessions": {
                        "pageInfo": {"hasPreviousPage": False},
                        "edges": [{"node": {"start": "2026-12-01T22:00:00+00:00"}}],
                    },
                }
            ]
        }
    }


def _account_response():
    return {
        "data": {
            "account": {"id": "acc", "ledgers": [], "properties": []},
            "devices": [],
            "completedDispatches": [],
        }
    }


def _age(api, kind, scope, moment):
    """Pretend the last successful fetch of (kind, scope) happened at *moment*."""
    api._fetched_at[(kind, scope)] = moment


OLD = datetime(2026, 1, 1, tzinfo=UTC)


# ---------------------------------------------------------------------------
# API client timestamps
# ---------------------------------------------------------------------------


class TestFetchedAt:
    def test_unknown_or_missing_scope(self):
        api = _api()
        assert api.fetched_at("bills", ACCOUNT) is None
        assert api.fetched_at("bills", None) is None

    async def test_bills_success_updates_failure_keeps(self):
        api = _api()
        execute = AsyncMock(side_effect=[_bills_page(), FAILED])
        with patch.object(api, "_execute_graphql", new=execute):
            await api.fetch_bills(ACCOUNT)
            first = api.fetched_at("bills", ACCOUNT)
            assert first is not None
            _age(api, "bills", ACCOUNT, OLD)
            api._bills[ACCOUNT] = (0.0, api._bills[ACCOUNT][1])  # cache expired
            await api.fetch_bills(ACCOUNT)
        assert api.fetched_at("bills", ACCOUNT) == OLD

    async def test_cache_hit_does_not_count(self):
        api = _api()
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=_bills_page())
        ):
            await api.fetch_bills(ACCOUNT)
            _age(api, "bills", ACCOUNT, OLD)
            await api.fetch_bills(ACCOUNT)  # served from the cache
        assert api.fetched_at("bills", ACCOUNT) == OLD

    async def test_readings_success_updates_failure_keeps(self):
        api = _api()
        reading = [{"readAt": "2026-12-01T00:00:00+00:00", "value": "1"}]
        with patch.object(
            api,
            "_fetch_electricity_measurements",
            new=AsyncMock(side_effect=[reading, []]),
        ):
            await api.fetch_electricity_measurements("prop-1", POD, last=10)
            assert api.fetched_at("readings", POD) is not None
            _age(api, "readings", POD, OLD)
            api._readings_cache.clear()
            await api.fetch_electricity_measurements("prop-1", POD, last=10)
        assert api.fetched_at("readings", POD) == OLD

    async def test_gas_readings_are_keyed_by_pdr(self):
        api = _api()
        with patch.object(
            api,
            "_fetch_gas_meter_readings",
            new=AsyncMock(return_value=[{"readingDate": "2026-12-01"}]),
        ):
            await api.fetch_gas_meter_readings(ACCOUNT, PDR, first=5)
        assert api.fetched_at("readings", PDR) is not None

    async def test_charging_sessions_success_updates_failure_keeps(self):
        api = _api()
        execute = AsyncMock(side_effect=[_sessions_page(), FAILED])
        with patch.object(api, "_execute_graphql", new=execute):
            await api.fetch_charging_sessions(ACCOUNT, DEVICE)
            assert api.fetched_at("charging_sessions", DEVICE) is not None
            _age(api, "charging_sessions", DEVICE, OLD)
            cached = api._charging_sessions[DEVICE]
            api._charging_sessions[DEVICE] = (0.0, cached[1])
            await api.fetch_charging_sessions(ACCOUNT, DEVICE)
        assert api.fetched_at("charging_sessions", DEVICE) == OLD

    async def test_account_success_updates_failure_keeps(self):
        api = _api()
        execute = AsyncMock(side_effect=[_account_response(), None])
        with (
            patch.object(api, "_execute_graphql", new=execute),
            patch.object(
                api, "fetch_flex_planned_dispatches", new=AsyncMock(return_value=[])
            ),
        ):
            await api.fetch_all_data(ACCOUNT)
            assert api.fetched_at("account", ACCOUNT) is not None
            _age(api, "account", ACCOUNT, OLD)
            api._account_cache.clear()
            assert await api.fetch_all_data(ACCOUNT) is None
        assert api.fetched_at("account", ACCOUNT) == OLD


# ---------------------------------------------------------------------------
# Coordinator data
# ---------------------------------------------------------------------------


class TestDataFetchedAt:
    def test_collects_every_kind(self):
        api = _api()
        older = datetime(2026, 12, 1, tzinfo=UTC)
        newer = datetime(2026, 12, 2, tzinfo=UTC)
        _age(api, "account", ACCOUNT, newer)
        _age(api, "bills", ACCOUNT, older)
        _age(api, "readings", POD, newer)
        _age(api, "readings", PDR, older)
        _age(api, "charging_sessions", DEVICE, older)
        account_data = {
            "electricity_pod": POD,
            "gas_pdr": PDR,
            "devices": [
                {"id": DEVICE, "deviceType": "ELECTRIC_VEHICLES"},
                {"id": "thermostat", "deviceType": "THERMOSTATS"},
            ],
        }
        assert data_fetched_at(api, ACCOUNT, account_data) == {
            "account": newer,
            "bills": older,
            "readings": newer,
            "readings_electricity": newer,
            "readings_gas": older,
            "charging_sessions": older,
        }

    def test_nothing_fetched_yet(self):
        result = data_fetched_at(_api(), ACCOUNT, {})
        assert set(result.values()) == {None}


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------


def _coordinator(account_data):
    return SimpleNamespace(data={ACCOUNT: account_data}, last_update_success=True)


class TestLastUpdatedSensors:
    def test_sensor(self):
        moment = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
        coordinator = _coordinator(
            {
                "data_fetched_at": {
                    "readings": moment,
                    "readings_electricity": moment,
                    "readings_gas": None,
                }
            }
        )
        sensor = OctopusDataLastUpdatedSensor(ACCOUNT, coordinator, "readings")
        assert sensor._attr_unique_id == f"octopus_{ACCOUNT}_readings_last_updated"
        assert sensor._attr_translation_key == "readings_last_updated"
        assert sensor._attr_entity_category == "diagnostic"
        assert sensor._attr_entity_registry_enabled_default is False
        assert sensor._attr_device_class == sensor_mod.SensorDeviceClass.TIMESTAMP
        assert sensor.native_value == moment
        assert sensor.extra_state_attributes == {
            "electricity": moment.isoformat(),
            "gas": None,
        }

        bills = OctopusDataLastUpdatedSensor(ACCOUNT, coordinator, "bills")
        assert bills.native_value is None
        assert bills.extra_state_attributes is None

    def test_builder_creates_sensors_for_present_data(self):
        def unique_ids(account_data):
            coordinator = _coordinator(account_data)
            return {
                s._attr_unique_id
                for s in sensor_mod._build_sensors_for_account(
                    ACCOUNT, coordinator, account_data
                )
                if isinstance(s, OctopusDataLastUpdatedSensor)
            }

        prefix = f"octopus_{ACCOUNT}"
        assert unique_ids({}) == {
            f"{prefix}_account_last_updated",
            f"{prefix}_bills_last_updated",
        }
        assert unique_ids(
            {
                "electricity_pod": POD,
                "devices": [{"id": DEVICE, "deviceType": "CHARGE_POINTS"}],
            }
        ) == {
            f"{prefix}_account_last_updated",
            f"{prefix}_bills_last_updated",
            f"{prefix}_readings_last_updated",
            f"{prefix}_charging_sessions_last_updated",
        }


# ---------------------------------------------------------------------------
# Distributor phone number
# ---------------------------------------------------------------------------


def test_distributor_phone_number_is_requested():
    assert "distributorPhoneNumber" in COMPREHENSIVE_QUERY


def test_distributor_phone_number_attribute():
    coordinator = _coordinator(
        {
            "electricity_pod": POD,
            "electricity_supply_status": "ON_SUPPLY",
            "electricity_supply_point": {
                "status": "ON_SUPPLY",
                "distributorPhoneNumber": "800 900 800",
            },
        }
    )
    sensor = OctopusElectricityMeterStatusSensor(ACCOUNT, coordinator)
    attributes = sensor.extra_state_attributes
    assert attributes["distributor_phone_number"] == "800 900 800"
