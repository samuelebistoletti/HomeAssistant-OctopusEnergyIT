"""Every entity of the integration shows an icon."""

from __future__ import annotations

import importlib
import inspect

import pytest

from custom_components.octopus_energy_it.sensor import OctopusLastUpdatedSensor

PLATFORMS = ("sensor", "binary_sensor", "switch", "number", "select", "event")


def _entity_classes():
    for platform in PLATFORMS:
        module = importlib.import_module(
            f"custom_components.octopus_energy_it.{platform}"
        )
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == module.__name__ and name.startswith("Octopus"):
                yield pytest.param(cls, id=f"{platform}.{name}")


@pytest.mark.parametrize("cls", list(_entity_classes()))
def test_entity_class_sets_an_icon(cls):
    """A static icon, or one set per instance in __init__."""
    if getattr(cls, "_attr_icon", None):
        return
    sources = [
        inspect.getsource(klass)
        for klass in cls.__mro__
        if klass.__module__ == cls.__module__
    ]
    assert any("_attr_icon" in source or "def icon" in source for source in sources), (
        f"{cls.__name__} has no icon"
    )


@pytest.mark.parametrize("kind", ["account", "bills", "readings", "charging_sessions"])
def test_last_updated_sensors_have_an_icon(kind):
    sensor = OctopusLastUpdatedSensor("A-1B2C3D4E", object(), kind)
    assert sensor._attr_icon.startswith("mdi:")


def test_billed_period_sensors_have_an_icon_per_period():
    from custom_components.octopus_energy_it.bills import LAST_12_MONTHS, YEAR_TO_DATE
    from custom_components.octopus_energy_it.sensor import OctopusBilledPeriodSensor

    icons = {
        period: OctopusBilledPeriodSensor(
            "A-1B2C3D4E", object(), "electricity", period
        )._attr_icon
        for period in (YEAR_TO_DATE, LAST_12_MONTHS)
    }
    assert icons == {
        YEAR_TO_DATE: "mdi:calendar-start",
        LAST_12_MONTHS: "mdi:calendar-range",
    }
