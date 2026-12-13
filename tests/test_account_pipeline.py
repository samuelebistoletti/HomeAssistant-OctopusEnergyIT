"""Snapshot of the account data built from raw GraphQL responses.

One realistic account (electricity, gas, a car with a planned dispatch,
readings, daily consumption, bills) goes through the API client and
``process_api_data``; the result must equal
``tests/fixtures/account_data_snapshot.json``. The sensors, the statistics,
the service actions and the diagnostics all read this structure, so a
refactor of the client or of the processor must leave the snapshot alone.

After a deliberate change of the account data, regenerate the snapshot with
``UPDATE_SNAPSHOT=1 python -m pytest tests/test_account_pipeline.py`` and
review its diff.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

from custom_components.octopus_energy_it import octopus_energy_it as client_mod
from custom_components.octopus_energy_it.data_processor import process_api_data
from custom_components.octopus_energy_it.octopus_energy_it import OctopusEnergyIT

from .test_bills import RAW_BILLS
from .test_charging_sessions import NODE as SESSION_NODE
from .test_daily_consumption import _node as _daily_node

SNAPSHOT = Path(__file__).parent / "fixtures" / "account_data_snapshot.json"
ACCOUNT = "A-1B2C3D4E"
DEVICE_ID = "00000000-0000-0000-0000-000000000001"
POD = "IT001E00000000"
PDR = "00000000000000"
NOW = datetime(2026, 12, 1, 23, 0, tzinfo=UTC)
FAR_FUTURE = 4102444800  # 2100-01-01


def _product(code, name, **prices):
    return {
        "__typename": "ProductType",
        "code": code,
        "description": f"{name} description",
        "displayName": name,
        "fullName": f"Octopus {name}",
        "termsAndConditionsUrl": f"https://example.com/{code}.pdf",
        "validTo": None,
        "params": {"productType": prices.pop("productType"), **prices},
        "prices": prices,
    }


def _agreement(agreement_id, valid_from, valid_to, product, *, active):
    return {
        "node": {
            "id": agreement_id,
            "validFrom": valid_from,
            "validTo": valid_to,
            "agreedAt": valid_from,
            "terminatedAt": None,
            "isActive": active,
            "product": product,
        }
    }


OLD_ELECTRICITY = _product(
    "FIX-24",
    "Fissa 12M",
    productType="FIXED_SINGLE_RATE",
    annualStandingCharge="96.00",
    annualStandingChargeUnits="EUR/year",
    consumptionCharge="0.1300",
    consumptionChargeUnits="EUR/kWh",
)
ELECTRICITY = _product(
    "TOU-25",
    "Intelligent",
    productType="FIXED_TIME_OF_USE",
    annualStandingCharge="108.00",
    annualStandingChargeUnits="EUR/year",
    consumptionCharge="0.1450",
    consumptionChargeF2="0.1350",
    consumptionChargeF3="0.1150",
    consumptionChargeUnits="EUR/kWh",
)
GAS = _product(
    "GAS-25",
    "Fissa Gas",
    productType="FIXED",
    annualStandingCharge="84.00",
    consumptionCharge="0.4500",
    consumptionChargeUnits="EUR/Smc",
)


def _supply_point(point_id, id_key, id_value, product, agreements):
    return {
        "id": point_id,
        id_key: id_value,
        "status": "ON_SUPPLY",
        "enrolmentStatus": "COMPLETED",
        "enrolmentStartDate": "2024-11-20",
        "supplyStartDate": "2024-12-01",
        "cancellationReason": None,
        "isSmartMeter": True,
        "product": product,
        "agreements": {"edges": agreements},
    }


ACCOUNT_PAYLOAD = {
    "id": "1000",
    "ledgers": [
        {
            "ledgerType": "IT_ELECTRICITY_LEDGER",
            "balanceDetails": {"amountAsMinorUnits": -4250},
        },
        {"ledgerType": "IT_GAS_LEDGER", "balanceDetails": {"amountAsMinorUnits": 900}},
        {"ledgerType": "IT_HEAT_LEDGER", "balanceDetails": {"amountAsMinorUnits": 0}},
        {"ledgerType": "IT_TV_FEE", "balanceDetails": {"amountAsMinorUnits": 1800}},
    ],
    "properties": [
        {
            "id": "prop-1",
            "electricitySupplyPoints": [
                _supply_point(
                    "esp-1",
                    "pod",
                    POD,
                    ELECTRICITY,
                    [
                        _agreement(
                            "agr-1",
                            "2024-11-30T23:00:00+00:00",
                            "2025-11-30T23:00:00+00:00",
                            OLD_ELECTRICITY,
                            active=False,
                        ),
                        _agreement(
                            "agr-2",
                            "2025-11-30T23:00:00+00:00",
                            "2027-11-30T23:00:00+00:00",
                            ELECTRICITY,
                            active=True,
                        ),
                    ],
                )
            ],
            "gasSupplyPoints": [
                _supply_point(
                    "gsp-1",
                    "pdr",
                    PDR,
                    GAS,
                    [
                        _agreement(
                            "agr-3",
                            "2024-11-30T23:00:00+00:00",
                            None,
                            GAS,
                            active=True,
                        )
                    ],
                )
            ],
        }
    ],
}

DEVICE = {
    "id": DEVICE_ID,
    "name": "My Car",
    "deviceType": "ELECTRIC_VEHICLES",
    "provider": "TEST",
    "integrationDeviceId": "ext-1",
    "make": "Test",
    "vehicleBatterySize": "75.0",
    "vehicleVariant": {"model": "Model X", "batterySize": "75.0"},
    "status": {
        "current": "LIVE",
        "currentState": "SMART_CONTROL_IN_PROGRESS",
        "isSuspended": False,
    },
    "capabilities": [{"__typename": "FlexTriggerBoostChargeCapability"}],
    "preferences": {
        "mode": "CHARGE",
        "schedules": [
            {"dayOfWeek": "MONDAY", "max": 100, "min": 10, "time": "04:00:00"}
        ],
    },
    "preferenceSetting": {
        "scheduleSettings": [
            {
                "timeFrom": "04:00",
                "timeTo": "17:00",
                "timeStep": 30,
                "min": 10,
                "max": 100,
                "step": 5,
            }
        ]
    },
}

DISPATCHES = [
    {
        "start": "2026-12-02T01:00:00+00:00",
        "end": "2026-12-02T03:00:00+00:00",
        "energyAddedKwh": "12.5",
        "type": "SMART",
    },
    {
        "start": "2026-12-01T22:30:00+00:00",
        "end": "2026-12-01T23:30:00+00:00",
        "energyAddedKwh": "3.0",
        "type": "BOOST",
    },
]


def _measurement(read_at, value, register="R1"):
    return {
        "node": {
            "readAt": read_at,
            "value": value,
            "unit": "kWh",
            "source": "DISTRIBUTOR",
            "metaData": {
                "utilityFilters": {
                    "registerId": register,
                    "readingQuality": "ACTUAL",
                    "marketSupplyPointId": POD,
                }
            },
        }
    }


RESPONSES = {
    "COMPREHENSIVE_QUERY": {"data": {"account": ACCOUNT_PAYLOAD, "devices": [DEVICE]}},
    "FLEX_PLANNED_DISPATCHES_QUERY": {"data": {"flexPlannedDispatches": DISPATCHES}},
    "CHARGING_SESSIONS_QUERY": {
        "data": {
            "devices": [
                {
                    "id": DEVICE_ID,
                    "chargingSessions": {
                        "pageInfo": {"hasPreviousPage": False},
                        "edges": [{"node": SESSION_NODE}],
                    },
                }
            ]
        }
    },
    "BILLS_QUERY": {
        "data": {
            "account": {
                "bills": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [{"node": bill} for bill in RAW_BILLS],
                }
            }
        }
    },
    "PROPERTY_ELECTRICITY_MEASUREMENTS_QUERY": {
        "data": {
            "property": {
                "measurements": {
                    "edges": [
                        _measurement("2026-11-28T23:00:00+00:00", "1200.500"),
                        _measurement("2026-11-29T23:00:00+00:00", "1212.750"),
                        _measurement("2026-11-29T23:00:00+00:00", "400.000", "R2"),
                    ]
                }
            }
        }
    },
    "ELECTRICITY_DAILY_QUERY": {
        "data": {
            "property": {
                "measurements": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "edges": [
                        {"node": _daily_node(2, 1, 0, 2)},
                        {"node": _daily_node(1, 3, 1, 1)},
                    ],
                }
            }
        }
    },
    "GAS_METER_READINGS_QUERY": {
        "data": {
            "gasMeterReadings": {
                "edges": [
                    {
                        "node": {
                            "readingDate": "2026-11-30",
                            "readingType": "ACTUAL",
                            "readingSource": "DISTRIBUTOR",
                            "consumptionValue": "1530.0",
                        }
                    },
                    {
                        "node": {
                            "readingDate": "2026-10-31",
                            "readingType": "ACTUAL",
                            "readingSource": "DISTRIBUTOR",
                            "consumptionValue": "1480.0",
                        }
                    },
                ]
            }
        }
    },
}


async def _respond(query, variables=None, **_kwargs):
    for name, response in RESPONSES.items():
        if query == getattr(client_mod, name):
            return json.loads(json.dumps(response))  # a fresh copy each time
    raise AssertionError(f"unexpected query: {query[:60]}")


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz else NOW.replace(tzinfo=None)


async def _account_data() -> dict:
    api = OctopusEnergyIT("user@example.com", "pw")
    api._token_manager.set_token("tok", expiry=FAR_FUTURE)
    with (
        patch.object(api, "_execute_graphql", new=AsyncMock(side_effect=_respond)),
        patch.object(client_mod, "datetime", _Clock),
        patch(
            "custom_components.octopus_energy_it.data_processor.utcnow",
            return_value=NOW,
        ),
    ):
        data = await api.fetch_all_data(ACCOUNT)
        processed = await process_api_data(data, ACCOUNT, api, {})
    return processed[ACCOUNT]


async def test_account_data_matches_the_snapshot():
    actual = json.loads(json.dumps(await _account_data(), default=str, sort_keys=True))
    if os.environ.get("UPDATE_SNAPSHOT"):
        SNAPSHOT.write_text(json.dumps(actual, indent=1, sort_keys=True) + "\n")
    expected = json.loads(SNAPSHOT.read_text())
    assert actual.keys() == expected.keys()
    for key in expected:
        assert actual[key] == expected[key], key
