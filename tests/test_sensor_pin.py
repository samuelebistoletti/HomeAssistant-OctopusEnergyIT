"""Pin the state, availability and attributes of every account sensor.

One realistic account (the one of ``test_account_pipeline``) is put through
every account sensor class, then through the same sensors with the account
data damaged one key at a time (set to None, removed, and one level down),
without data, and after a failed update. What each sensor reports must equal
``tests/fixtures/account_sensors_snapshot.json``, which also lists the
sensors the platform creates in each case.

The snapshot keeps the full report of the intact account and, for every
other case, only what differs from it. After a deliberate change, regenerate
it with ``UPDATE_SNAPSHOT=1 python -m pytest tests/test_sensor_pin.py`` and
review its diff.
"""

from __future__ import annotations

import copy
import inspect
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.octopus_energy_it import sensor as sensor_mod
from custom_components.octopus_energy_it.entity import OctopusCoordinatorEntity
from custom_components.octopus_energy_it.sensor import _build_sensors_for_account

from .conftest import make_coordinator
from .test_account_pipeline import ACCOUNT, DEVICE_ID, NOW, _account_data

SNAPSHOT = Path(__file__).parent / "fixtures" / "account_sensors_snapshot.json"

_STATIC = (
    "_attr_translation_key",
    "_attr_device_class",
    "_attr_native_unit_of_measurement",
    "_attr_state_class",
    "_attr_entity_category",
    "_attr_suggested_display_precision",
    "_attr_entity_registry_enabled_default",
    "_attr_options",
    "_attr_icon",
    "_unrecorded_attributes",
)
_DYNAMIC = (
    "native_value",
    "available",
    "extra_state_attributes",
    "native_unit_of_measurement",
    "translation_placeholders",
)
_MISSING = object()

PUBLIC_PRODUCTS = {
    "electricity": [
        {
            "code": "PUB-FIX",
            "displayName": "Fissa Web",
            "fullName": "Octopus Fissa Web",
            "params": {
                "productType": "FIXED_SINGLE_RATE",
                "consumptionCharge": "0.1100",
                "annualStandingCharge": "90.00",
            },
        }
    ],
    "gas": [
        {
            "code": "PUB-GAS",
            "displayName": "Gas Web",
            "fullName": "Octopus Gas Web",
            "params": {
                "productType": "FIXED",
                "consumptionCharge": "0.4000",
                "annualStandingCharge": "80.00",
            },
        }
    ],
}


def _factories() -> dict:
    """Return {label: factory(coordinator)} for every account sensor class."""
    public = SimpleNamespace(data=PUBLIC_PRODUCTS)
    factories = {
        cls.__name__: cls
        for name, cls in inspect.getmembers(sensor_mod, inspect.isclass)
        if cls.__module__ == sensor_mod.__name__
        and issubclass(cls, OctopusCoordinatorEntity)
        and not name.startswith("_")
        and len(inspect.signature(cls.__init__).parameters) == 3
    }

    def add(cls, *args, label=None):
        name = f"{cls.__name__}({', '.join(map(str, label or args))})"
        factories[name] = lambda account, coordinator: cls(account, coordinator, *args)

    add(sensor_mod.OctopusLedgerBalanceSensor, "IT_TV_FEE")
    add(sensor_mod.OctopusLedgerBalanceSensor, "UNKNOWN_LEDGER")
    add(sensor_mod.OctopusLastChargingSessionSensor, DEVICE_ID, label=["device"])
    add(sensor_mod.OctopusLastChargingSessionSensor, "no-device")
    for kind in ("account", "readings", "bills", "charging_sessions"):
        add(sensor_mod.OctopusLastUpdatedSensor, kind)
    for commodity in ("electricity", "gas"):
        add(
            sensor_mod.OctopusOfferComparisonSensor,
            public,
            commodity,
            label=[commodity],
        )
        add(sensor_mod.OctopusBilledPeriodSensor, commodity, sensor_mod.YEAR_TO_DATE)
        add(sensor_mod.OctopusBilledPeriodSensor, commodity, sensor_mod.LAST_12_MONTHS)
        add(sensor_mod.OctopusLastBillSensor, commodity)
        add(sensor_mod.OctopusAmountToPaySensor, commodity)
    return factories


def _read(sensor, name):
    # getattr with a default would hide an AttributeError raised in a property.
    if inspect.getattr_static(sensor, name, _MISSING) is _MISSING:
        return None
    try:
        return getattr(sensor, name)
    except Exception as err:
        return f"RAISES {type(err).__name__}"


def _report(coordinator) -> dict:
    """Return what every sensor reports, by class and arguments."""
    report = {}
    for label, factory in _factories().items():
        try:
            sensor = factory(ACCOUNT, coordinator)
        except Exception as err:
            report[label] = {"constructor": f"RAISES {type(err).__name__}"}
            continue
        sensor.hass = None  # not added to Home Assistant: no signed PDF link
        entry = {"constructor": "ok", "unique_id": sensor._attr_unique_id}
        entry.update({name: _read(sensor, name) for name in (*_STATIC, *_DYNAMIC)})
        report[label] = entry
    return report


def _created(coordinator) -> list[str] | str:
    """Return the unique_ids of the sensors the platform creates."""
    account_data = (coordinator.data or {}).get(ACCOUNT)
    if not account_data:
        return []
    try:
        sensors = _build_sensors_for_account(
            ACCOUNT,
            coordinator,
            account_data,
            public_products_coordinator=SimpleNamespace(data=PUBLIC_PRODUCTS),
        )
    except Exception as err:
        return f"RAISES {type(err).__name__}"
    return sorted(sensor._attr_unique_id for sensor in sensors)


def _cases(data: dict) -> dict:
    """Return {case name: coordinator} for the account data and its damaged copies."""
    cases = {"intact": make_coordinator(copy.deepcopy(data), account=ACCOUNT)}

    def add(name: str, damaged: dict) -> None:
        cases[name] = make_coordinator(damaged, account=ACCOUNT)

    no_data = make_coordinator({}, account=ACCOUNT)
    no_data.data = None
    cases["no coordinator data"] = no_data
    missing = make_coordinator({}, account=ACCOUNT)
    missing.data = {}
    cases["account not in the data"] = missing
    add("empty account data", {})
    failed = make_coordinator(copy.deepcopy(data), account=ACCOUNT)
    failed.last_update_success = False
    cases["failed update"] = failed

    for key, value in sorted(data.items()):
        damaged = copy.deepcopy(data)
        damaged[key] = None
        add(f"{key} = None", damaged)
        damaged = copy.deepcopy(data)
        del damaged[key]
        add(f"{key} removed", damaged)
        if isinstance(value, (list, dict)) and value:
            damaged = copy.deepcopy(data)
            damaged[key] = type(value)()
            add(f"{key} empty", damaged)
        # One level down: each key of a dict, or of the first dict of a list.
        inner = value[0] if isinstance(value, list) and value else value
        if not isinstance(inner, dict):
            continue
        for inner_key in sorted(inner, key=str):
            damaged = copy.deepcopy(data)
            target = damaged[key][0] if isinstance(value, list) else damaged[key]
            target[inner_key] = None
            add(f"{key}.{inner_key} = None", damaged)

    # What the test account leaves empty, and values a sensor has to parse.
    filled = copy.deepcopy(data)
    filled["electricity_last_reading"].update(
        start="2026-11-28T23:00:00+00:00", value="12.3456", start_register_value=387.7
    )
    filled["gas_contract_end"] = "2027-11-30T23:00:00+00:00"
    filled["gas_contract_days_until_expiry"] = 364
    add("empty values filled", filled)
    for value in ("12.5", "not a number", "", 0, True, [1], {"a": 1}):
        odd = copy.deepcopy(filled)
        for key, current in filled.items():
            if isinstance(current, (int, float, str)) and not isinstance(current, bool):
                odd[key] = value
        for key in ("electricity_last_reading", "gas_last_reading"):
            if isinstance(odd.get(key), dict):
                odd[key] = dict.fromkeys(odd[key], value)
        add(f"every scalar = {value!r}", odd)

    extra = copy.deepcopy(data)
    extra["heat_balance"] = 12.5
    extra["electricity_balance"] = 0
    extra["gas_balance"] = 0.0
    add("heat balance and zero balances", extra)
    return cases


def _json(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    return str(value)


def _plain(value):
    return json.loads(json.dumps(value, default=_json, sort_keys=True))


async def _snapshot() -> dict:
    data = await _account_data()
    local_now = NOW.astimezone(sensor_mod.dt_util.now().tzinfo)
    with (
        patch.object(sensor_mod, "utcnow", return_value=NOW),
        patch.object(sensor_mod.dt_util, "now", return_value=local_now),
    ):
        cases = _cases(data)
        intact = _plain(_report(cases["intact"]))
        intact_created = _plain(_created(cases["intact"]))
        snapshot = {"intact": {"sensors": intact, "created": intact_created}}
        for name, coordinator in cases.items():
            if name == "intact":
                continue
            report = _plain(_report(coordinator))
            differences = {}
            for label, entry in report.items():
                changed = {
                    field: value
                    for field, value in entry.items()
                    if intact[label].get(field) != value
                }
                if changed:
                    differences[label] = changed
            case = {"sensors": differences}
            created = _plain(_created(coordinator))
            if created != intact_created:
                case["created"] = created
            snapshot[name] = case
    return snapshot


def test_every_account_sensor_class_is_pinned():
    classes = {
        cls.__name__
        for name, cls in inspect.getmembers(sensor_mod, inspect.isclass)
        if cls.__module__ == sensor_mod.__name__
        and issubclass(cls, OctopusCoordinatorEntity)
        and not name.startswith("_")
    }
    assert classes == {label.split("(")[0] for label in _factories()}


async def test_account_sensors_match_the_snapshot():
    actual = await _snapshot()
    if os.environ.get("UPDATE_SNAPSHOT"):
        SNAPSHOT.write_text(json.dumps(actual, indent=1, sort_keys=True) + "\n")
    expected = json.loads(SNAPSHOT.read_text())
    assert actual.keys() == expected.keys()
    for name in expected:
        assert actual[name] == expected[name], name
