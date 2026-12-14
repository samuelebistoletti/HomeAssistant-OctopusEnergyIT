"""Diagnostic "last updated" sensors and the distributor phone number."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

from custom_components.octopus_energy_it.octopus_energy_it import OctopusEnergyIT
from custom_components.octopus_energy_it.sensor import (
    OctopusElectricityMeterStatusSensor,
    OctopusLastUpdatedSensor,
    _build_sensors_for_account,
    _last_updated_kinds,
)

from .conftest import make_coordinator

ACCOUNT = "A-1B2C3D4E"
POD = "IT001E00000000"
PDR = "00000000000000"


def _api() -> OctopusEnergyIT:
    api = OctopusEnergyIT("a@example.com", "pw")
    api._token_manager.set_token("tok", expiry=4102444800)
    return api


def _bills_page(nodes):
    return {
        "data": {
            "account": {
                "bills": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [{"node": node} for node in nodes],
                }
            }
        }
    }


class TestLastFetched:
    async def test_nothing_fetched_yet(self):
        assert _api().last_fetched("bills", ACCOUNT) is None

    async def test_successful_bills_fetch_is_recorded(self):
        api = _api()
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=_bills_page([]))
        ):
            await api.fetch_bills(ACCOUNT)
        fetched = api.last_fetched("bills", ACCOUNT)
        assert fetched is not None
        assert (datetime.now(UTC) - fetched).total_seconds() < 5

    async def test_failed_bills_fetch_keeps_the_previous_time(self):
        api = _api()
        before = datetime(2026, 1, 1, tzinfo=UTC)
        api._fetched_at[("bills", ACCOUNT)] = before
        api._bills.store(ACCOUNT, [])
        api._bills.expire(ACCOUNT)
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value={"errors": [{}]})
        ):
            await api.fetch_bills(ACCOUNT)
        assert api.last_fetched("bills", ACCOUNT) == before

    def test_readings_recorded_only_when_not_empty(self):
        api = _api()
        api._store_readings(("gas", ACCOUNT, PDR, None, None, 5, None), [])
        api._store_readings(("gas", ACCOUNT, PDR, None, None, 5, None), None)
        assert api.last_fetched("readings", PDR) is None
        api._store_readings(
            ("gas", ACCOUNT, PDR, None, None, 5, None), [{"readingValue": 1}]
        )
        assert api.last_fetched("readings", PDR) is not None

    def test_latest_of_several_keys(self):
        api = _api()
        older = datetime(2026, 1, 1, tzinfo=UTC)
        newer = datetime(2026, 2, 1, tzinfo=UTC)
        api._fetched_at[("readings", POD)] = older
        api._fetched_at[("readings", PDR)] = newer
        assert api.last_fetched("readings", POD, PDR, None) == newer
        assert api.last_fetched("readings", None) is None


def _coordinator(account_data):
    return make_coordinator(account_data, account=ACCOUNT)


class TestLastUpdatedSensors:
    def test_kinds_follow_the_account(self):
        assert _last_updated_kinds({}) == ["account", "bills"]
        assert _last_updated_kinds(
            {
                "gas_pdr": PDR,
                "devices": [{"id": "d1", "deviceType": "ELECTRIC_VEHICLES"}],
            }
        ) == ["account", "bills", "readings", "charging_sessions"]
        assert "charging_sessions" not in _last_updated_kinds(
            {"devices": [{"id": "d1", "deviceType": "BATTERIES"}]}
        )

    def test_sensor_value_and_metadata(self):
        stamp = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
        coordinator = _coordinator({"last_updated": {"bills": stamp}})
        sensor = OctopusLastUpdatedSensor(ACCOUNT, coordinator, "bills")
        assert sensor.native_value == stamp
        assert sensor._attr_translation_key == "bills_last_updated"
        assert sensor._attr_unique_id == f"octopus_{ACCOUNT}_bills_last_updated"
        assert sensor._attr_entity_category == "diagnostic"
        assert sensor._attr_entity_registry_enabled_default is False
        assert (
            OctopusLastUpdatedSensor(ACCOUNT, coordinator, "account").native_value
            is None
        )

    def test_built_for_every_account(self):
        coordinator = _coordinator({})
        sensors = _build_sensors_for_account(ACCOUNT, coordinator, {})
        kinds = sorted(
            s._kind for s in sensors if isinstance(s, OctopusLastUpdatedSensor)
        )
        assert kinds == ["account", "bills"]


def test_distributor_phone_number_attribute():
    supply_point = {
        "id": "sp-1",
        "status": "ON_SUPPLY",
        "distributorPhoneNumber": "800 000 000",
    }
    coordinator = _coordinator(
        {"electricity_supply_point": supply_point, "electricity_pod": POD}
    )
    sensor = OctopusElectricityMeterStatusSensor(ACCOUNT, coordinator)
    assert sensor.extra_state_attributes["distributor_phone_number"] == "800 000 000"
