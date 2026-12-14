"""Regression tests for the findings of the security audit (#63).

Each test names the issue it closes. Most of them feed the integration an
answer that the Kraken API or the tariff page would not normally give: the
integration must stay up, and keep what it knows to itself.
"""

from __future__ import annotations

import pytest

from custom_components.octopus_energy_it.data_processor import _balances
from custom_components.octopus_energy_it.sensor import (
    OctopusEVChargeStatusSensor,
    _build_sensors_for_account,
)

from .conftest import ACCOUNT_NUMBER, make_coordinator

# ---------------------------------------------------------------------------
# #64: a null device status or ledger type must not stop the sensor platform
# ---------------------------------------------------------------------------


def test_charge_status_sensor_accepts_a_null_device_status():
    """``device.get("status", {})`` gave None for ``"status": null``: the constructor raised."""
    account = {"devices": [{"id": "dev-1", "name": "Car", "status": None}]}
    sensor = OctopusEVChargeStatusSensor(ACCOUNT_NUMBER, make_coordinator(account))

    assert sensor.native_value == "unknown"
    assert sensor.extra_state_attributes["status_is_suspended"] is False


def test_sensors_are_built_for_a_device_with_a_null_status():
    """The raise left ``_build_sensors_for_account``: the entry got no sensor at all."""
    account = {"devices": [{"id": "dev-1", "status": None}]}

    sensors = _build_sensors_for_account(
        ACCOUNT_NUMBER, make_coordinator(account), account
    )

    assert any(isinstance(sensor, OctopusEVChargeStatusSensor) for sensor in sensors)


@pytest.mark.parametrize("ledger_type", [None, "", 5, ["X"], {"a": 1}])
def test_a_ledger_without_a_readable_type_gets_no_balance(ledger_type):
    """A null type became the key None of ``other_ledgers``; its sensor raised on ``.lower()``."""
    balances = _balances(
        [
            None,
            {"ledgerType": ledger_type, "balanceDetails": {"amountAsMinorUnits": 500}},
            {"ledgerType": "WATER_LEDGER", "balanceDetails": {"amountAsMinorUnits": 1}},
        ]
    )

    assert balances["other_ledgers"] == {"WATER_LEDGER": 0.01}
