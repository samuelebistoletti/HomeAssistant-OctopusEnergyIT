"""Regression tests for the API client, coordinator, setup/unload and config flow.

Each docstring describes the defect as it was before the fix.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState

from custom_components.octopus_energy_it import (
    config_flow,
    coordinator as coord_mod,
    octopus_energy_it as client_mod,
)
import custom_components.octopus_energy_it.__init__ as init_mod
from custom_components.octopus_energy_it.const import DOMAIN
from custom_components.octopus_energy_it.coordinator import (
    OctopusEnergyITDataUpdateCoordinator,
    OctopusEnergyITRuntimeData,
)
from custom_components.octopus_energy_it.octopus_energy_it import OctopusEnergyIT

ACCOUNT = "A-1234ABCD"
FAR_FUTURE = 4102444800  # 2100-01-01
KRAKEN_DISPATCH_LIMIT = 5  # flexPlannedDispatches requests a minute per user


def _api() -> OctopusEnergyIT:
    api = OctopusEnergyIT("a@example.com", "pw")
    api._token_manager.set_token("tok", expiry=FAR_FUTURE)
    return api


class _Clock(datetime):
    """``datetime`` whose ``now()`` is set by the test."""

    current = 1_800_000_000.0

    @classmethod
    def now(cls, tz=None):
        return datetime.fromtimestamp(cls.current, tz)


def _error(code: str, message: str = "Error", path: list | None = None) -> dict:
    error: dict = {"message": message, "extensions": {"errorCode": code}}
    if path:
        error["path"] = path
    return error


# ---------------------------------------------------------------------------
# Planned-dispatch request budget (DISPATCH_REQUESTS_PER_MINUTE)
# ---------------------------------------------------------------------------


async def _dispatch_requests_in_a_minute(accounts: dict[str, int]) -> int:
    """Poll every 30 s and count the dispatch requests of one steady minute.

    *accounts* maps an account number to its number of smart devices; all
    accounts belong to the same login, as in one config entry.
    """
    api = _api()
    requested_at: list[float] = []

    async def execute(query, variables=None, **_kwargs):
        if query == client_mod.FLEX_PLANNED_DISPATCHES_QUERY:
            requested_at.append(_Clock.current)
            return {"data": {"flexPlannedDispatches": []}}
        account = variables["accountNumber"]
        devices = [
            {"id": f"{account}-dev{n}", "deviceType": "ELECTRIC_VEHICLES"}
            for n in range(accounts[account])
        ]
        data: dict = {"devices": devices}
        if query == client_mod.COMPREHENSIVE_QUERY:
            data["account"] = {"id": account, "ledgers": [], "properties": []}
        return {"data": data}

    start = _Clock.current
    with (
        patch.object(client_mod, "datetime", _Clock),
        patch.object(api, "_execute_graphql", new=execute),
        patch.object(api, "_attach_charging_sessions", new=AsyncMock()),
    ):
        try:
            for tick in range(3):  # polls at 0 s, 30 s and 60 s
                _Clock.current = start + 30 * tick
                for account in accounts:
                    assert await api.fetch_all_data(account) is not None
        finally:
            _Clock.current = start
    return sum(1 for moment in requested_at if start < moment <= start + 60)


async def test_dispatch_budget_is_shared_by_all_accounts_of_a_login():
    """Bug: the dispatch throttle is computed per account, not per login.

    Kraken's limit (5 requests a minute) is per user. One account with two
    devices stays at 4 a minute; two accounts with two devices each make 8.
    """
    # Control: a single account respects the budget.
    assert (
        await _dispatch_requests_in_a_minute({"A-1": 2})
        <= client_mod.DISPATCH_REQUESTS_PER_MINUTE
    )

    requests = await _dispatch_requests_in_a_minute({"A-1": 2, "A-2": 2})

    assert requests <= client_mod.DISPATCH_REQUESTS_PER_MINUTE, (
        f"{requests} flexPlannedDispatches requests in a minute; "
        f"Kraken allows {KRAKEN_DISPATCH_LIMIT} per user"
    )


async def test_dispatch_throttle_also_applies_to_a_device_without_a_plan():
    """Bug: a device whose dispatches never load is requested at every poll.

    ``min_interval`` is ignored until a first successful answer exists, so a
    device that keeps failing (KT-CT-4340, or the rate limit itself) spends a
    request every 30 s on top of the budget planned for the other devices.
    """
    api = _api()
    execute = AsyncMock(
        return_value={
            "errors": [_error("KT-CT-4340", "Unable to fetch planned dispatches.")]
        }
    )
    with patch.object(api, "_execute_graphql", new=execute):
        await api.fetch_flex_planned_dispatches("dev", min_interval=60)
        await api.fetch_flex_planned_dispatches("dev", min_interval=60)

    assert execute.await_count == 1, (
        f"{execute.await_count} requests within min_interval for a failing device"
    )


# ---------------------------------------------------------------------------
# Devices query failure
# ---------------------------------------------------------------------------


async def test_failed_devices_query_is_not_reported_as_no_devices():
    """Bug: an error on ``devices`` is returned as a valid "no devices" answer.

    ``devices`` is a nullable field: Kraken answers a failed resolver with
    ``data: {devices: null}`` plus ``errors``. ``fetch_all_data`` then returns
    fresh data without devices and without planned dispatches, so for one poll
    every device entity loses its device and the dispatching sensors report
    that nothing is planned. Only KT-CT-4301 means "no smart devices".
    """
    api = _api()
    device = {
        "id": "dev",
        "deviceType": "ELECTRIC_VEHICLES",
        "status": {"currentState": "SMART_CONTROL_CAPABLE"},
    }
    plan = [
        {
            "start": "2026-12-13T22:00:00+00:00",
            "end": "2026-12-14T03:00:00+00:00",
            "energyAddedKwh": 20,
            "type": "SMART",
        }
    ]
    answers = {
        client_mod.COMPREHENSIVE_QUERY: {
            "data": {
                "account": {"id": "1", "ledgers": [], "properties": []},
                "devices": [device],
            }
        },
        client_mod.FLEX_PLANNED_DISPATCHES_QUERY: {
            "data": {"flexPlannedDispatches": plan}
        },
        client_mod.DEVICES_QUERY: {
            "data": {"devices": None},
            "errors": [_error("KT-CT-1199", "Too many requests.", ["devices"])],
        },
    }

    async def execute(query, variables=None, **_kwargs):
        return answers[query]

    with (
        patch.object(api, "_execute_graphql", new=execute),
        patch.object(api, "_attach_charging_sessions", new=AsyncMock()),
    ):
        first = await api.fetch_all_data(ACCOUNT)
        assert len(first["devices"]) == 1
        assert first["dispatches"] == {"dev": plan}

        second = await api.fetch_all_data(ACCOUNT)  # devices-only poll, failing

    # Either the poll is reported as failed, or the last devices are kept.
    assert second is None or (second["devices"] and second["dispatches"]), (
        "a failed devices query was returned as fresh data with "
        f"devices={second['devices']} dispatches={second['dispatches']}"
    )


# ---------------------------------------------------------------------------
# Token refresh race
# ---------------------------------------------------------------------------


async def test_concurrent_expired_token_answers_log_in_only_once():
    """Bug: a late KT-CT-1124 answer throws away the token just renewed.

    Two requests are sent with the same token. The first is answered "JWT
    expired", logs in and gets a new token. When the second "expired" answer
    arrives after that, it clears the *new* token and logs in again:
    ``obtainKrakenToken`` is limited to 3 requests a minute.
    """
    api = _api()
    expired = {"errors": [_error("KT-CT-1124", "JWT has expired")]}
    renewed = asyncio.Event()
    logins = 0

    async def refresh() -> bool:
        nonlocal logins
        logins += 1
        api._token_manager.set_token(f"new-{logins}", expiry=FAR_FUTURE)
        renewed.set()
        return True

    class _Client:
        def __init__(self, token: str, slow: bool) -> None:
            self.token = token
            self.slow = slow

        async def execute_async(self, query, variables=None, **_kwargs):
            await asyncio.sleep(0)  # let the other request be sent too
            if self.token != "tok":
                return {"data": {"ok": True}}
            if self.slow:
                await renewed.wait()  # answered after the other one logged in
            return expired

    clients: list[_Client] = []

    def get_client(*, use_auth=True, additional_headers=None):
        client = _Client(api._token, slow=bool(clients))
        clients.append(client)
        return client

    with (
        patch.object(api, "_get_graphql_client", new=get_client),
        patch.object(api, "_refresh_access_token", new=refresh),
    ):
        results = await asyncio.gather(
            api._execute_graphql("query A { a }"),
            api._execute_graphql("query B { b }"),
        )

    assert results == [{"data": {"ok": True}}, {"data": {"ok": True}}]
    assert [client.token for client in clients[:2]] == ["tok", "tok"]
    assert logins == 1, f"{logins} logins for one expired token"


# ---------------------------------------------------------------------------
# Device repairs
# ---------------------------------------------------------------------------


def _coordinator(devices_per_poll: list[list[dict]]):
    api = MagicMock()
    api.auth_failed = False
    api.fetch_account_bundle = AsyncMock(return_value={"account": {"id": "1"}})
    coordinator = OctopusEnergyITDataUpdateCoordinator(
        MagicMock(),
        MagicMock(),
        api,
        [ACCOUNT],
        SimpleNamespace(data={}, async_request_refresh=AsyncMock()),
    )
    coordinator.statistics = MagicMock(async_import_account=AsyncMock())
    polls = iter(devices_per_poll)

    def process(_bundle, _account_number, _now, **_options):
        return {"has_electricity_tariff": True, "devices": next(polls)}

    return coordinator, process


def _issue_ids(mock) -> list[str]:
    return [call.args[2] for call in mock.call_args_list]


FAILED_DEVICE = {
    "id": "old-ev",
    "name": "Old EV",
    "status": {"currentState": "AUTHENTICATION_FAILED"},
    "reAuthenticationState": {"isEligible": False},
}
NEW_DEVICE = {"id": "new-ev", "status": {"currentState": "SMART_CONTROL_CAPABLE"}}


async def test_repair_is_cleared_when_the_device_is_removed_and_added_again():
    """Bug: the repair of a device that left the account is never cleared.

    The ``device_readd_required`` repair tells the user to remove the device
    and add it again. Doing so gives the device a new ID: the old ID is no
    longer in ``devices``, so its repair stays until Home Assistant restarts.
    """
    coordinator, process = _coordinator([[FAILED_DEVICE], [NEW_DEVICE]])
    with (
        patch.object(coord_mod, "process_api_data", new=process),
        patch.object(coord_mod.ir, "async_create_issue") as create,
        patch.object(coord_mod.ir, "async_delete_issue") as delete,
    ):
        await coordinator._async_update_data()
        assert _issue_ids(create) == ["device_reauthentication_old-ev"]
        delete.reset_mock()

        await coordinator._async_update_data()

    assert "device_reauthentication_old-ev" in _issue_ids(delete), (
        f"issues cleared after the device was replaced: {_issue_ids(delete)}"
    )


async def test_unload_clears_the_device_repairs():
    """Bug: unloading (or removing) the entry leaves its device repairs behind.

    ``async_unload_entry`` deletes the ``no_electricity_tariff_*`` repairs but
    not the ``device_reauthentication_*`` ones the coordinator raised.
    """
    coordinator, process = _coordinator([[FAILED_DEVICE]])
    entry = SimpleNamespace(
        entry_id="entry-1", state=ConfigEntryState.LOADED, data={}, runtime_data=None
    )
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_entries = MagicMock(return_value=[entry])
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

    with (
        patch.object(coord_mod, "process_api_data", new=process),
        patch.object(coord_mod.ir, "async_create_issue") as create,
        patch.object(coord_mod.ir, "async_delete_issue") as delete,
    ):
        coordinator.data = await coordinator._async_update_data()
        assert _issue_ids(create) == ["device_reauthentication_old-ev"]
        entry.runtime_data = OctopusEnergyITRuntimeData(
            api=coordinator.api,
            coordinator=coordinator,
            account_number=ACCOUNT,
            account_numbers=[ACCOUNT],
            public_products_coordinator=coordinator.public_products_coordinator,
        )
        delete.reset_mock()

        assert await init_mod.async_unload_entry(hass, entry) is True

    assert f"no_electricity_tariff_{ACCOUNT}" in _issue_ids(delete)  # control
    assert "device_reauthentication_old-ev" in _issue_ids(delete), (
        f"issues cleared on unload: {_issue_ids(delete)}"
    )


# ---------------------------------------------------------------------------
# Public-tariffs ownership with two config entries
# ---------------------------------------------------------------------------


async def test_public_tariffs_keep_an_owner_when_the_owner_entry_reloads():
    """Bug: reloading the owner entry leaves no entry with the public tariffs.

    With two logins, unloading the owner hands ``public_owner`` to the other
    entry, whose ``owns_public_products`` stays False until it is reloaded
    itself. When the first entry is set up again (reload, reauth, reconfigure)
    it is no longer the owner either: the public-tariff sensors are created by
    nobody until Home Assistant restarts.
    """

    def _entry(entry_id):
        return SimpleNamespace(
            entry_id=entry_id,
            state=ConfigEntryState.LOADED,
            data={
                "email": f"{entry_id}@example.com",
                "password": "pw",
                "account_numbers": [ACCOUNT],
            },
            runtime_data=None,
        )

    first, second = _entry("entry-1"), _entry("entry-2")
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_entries = MagicMock(return_value=[first, second])
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

    api = MagicMock()
    api.auth_failed = False
    api.authenticate = AsyncMock()
    api.fetch_accounts_with_initial_data = AsyncMock(return_value=[])
    public = SimpleNamespace(data={}, async_request_refresh=AsyncMock())
    with (
        patch.object(init_mod, "OctopusEnergyIT", return_value=api),
        patch.object(
            init_mod,
            "async_get_public_products_coordinator",
            new=AsyncMock(return_value=public),
        ),
        patch.object(
            OctopusEnergyITDataUpdateCoordinator,
            "async_config_entry_first_refresh",
            new=AsyncMock(),
        ),
    ):
        await init_mod.async_setup_entry(hass, first)
        await init_mod.async_setup_entry(hass, second)
        assert first.runtime_data.owns_public_products is True
        assert second.runtime_data.owns_public_products is False

        # Reload of the owner entry: unload, then set up again.
        assert await init_mod.async_unload_entry(hass, first) is True
        await init_mod.async_setup_entry(hass, first)

    owners = [
        entry.entry_id
        for entry in (first, second)
        if entry.runtime_data.owns_public_products
    ]
    # A fix may also reload the entry that takes the tariffs over.
    takeover_reload = (
        hass.config_entries.async_schedule_reload.called
        or hass.config_entries.async_reload.called
    )
    assert owners or takeover_reload, (
        f"public_owner={hass.data[DOMAIN].get('public_owner')!r} but no loaded "
        "entry creates the public-tariff sensors"
    )


# ---------------------------------------------------------------------------
# Config flow
# ---------------------------------------------------------------------------


async def test_failed_account_request_is_not_reported_as_no_accounts():
    """Bug: a network failure after the login is shown as "no accounts".

    ``fetch_accounts_with_initial_data`` returns None both when the login has
    no account and when the request failed, and the flow maps both to
    ``no_accounts``.
    """
    api = _api()  # logged in: authenticate() succeeds without a request
    with (
        patch.object(config_flow, "OctopusEnergyIT", return_value=api),
        patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)),
    ):
        valid, error, _account = await config_flow.validate_credentials(
            MagicMock(), "a@example.com", "pw"
        )

    assert valid is False
    assert error == "cannot_connect", f"a failed request is reported as {error!r}"
