"""Tests for setup/unload, the account coordinator and the service actions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest

from custom_components.octopus_energy_it import (
    coordinator as coord_mod,
    services as services_mod,
)
import custom_components.octopus_energy_it.__init__ as init_mod
from custom_components.octopus_energy_it.const import DOMAIN
from custom_components.octopus_energy_it.coordinator import (
    OctopusEnergyITDataUpdateCoordinator,
    OctopusEnergyITRuntimeData,
)
from custom_components.octopus_energy_it.octopus_energy_it import (
    OctopusEnergyITAuthError,
    OctopusEnergyITConnectionError,
)

ACCOUNT = "A-1234ABCD"
DEVICE_ID = "device-1"


def _api(**overrides):
    api = MagicMock()
    api.auth_failed = False
    api.authenticate = AsyncMock()
    api.fetch_account_bundle = AsyncMock(return_value={"account": {"id": "1"}})
    api.fetch_accounts_with_initial_data = AsyncMock(return_value=[{"number": ACCOUNT}])
    api.set_device_preferences = AsyncMock(return_value=True)
    api.format_time_to_hh_mm = MagicMock(side_effect=lambda value: value[:5])
    for key, value in overrides.items():
        setattr(api, key, value)
    return api


def _public_coordinator(data=None):
    return SimpleNamespace(data=data or {}, async_request_refresh=AsyncMock())


def _coordinator(api, accounts=(ACCOUNT,)):
    return OctopusEnergyITDataUpdateCoordinator(
        MagicMock(), MagicMock(), api, list(accounts), _public_coordinator()
    )


def _processed(account, has_tariff=True):
    def _process(_bundle, _account_number, _now, **_options):
        return {"has_electricity_tariff": has_tariff}

    return _process


# ---------------------------------------------------------------------------
# OctopusEnergyITDataUpdateCoordinator
# ---------------------------------------------------------------------------


class TestAccountCoordinator:
    async def test_returns_processed_data_for_every_account(self):
        api = _api()
        coordinator = _coordinator(api, accounts=("A-1", "A-2"))
        with patch.object(coord_mod, "process_api_data", new=_processed(None)):
            data = await coordinator._async_update_data()

        assert set(data) == {"A-1", "A-2"}

    async def test_failing_account_is_skipped(self):
        api = _api()
        api.fetch_account_bundle = AsyncMock(
            side_effect=[RuntimeError("boom"), {"x": 1}]
        )
        coordinator = _coordinator(api, accounts=("A-1", "A-2"))
        with patch.object(coord_mod, "process_api_data", new=_processed(None)):
            data = await coordinator._async_update_data()

        assert set(data) == {"A-2"}

    async def test_no_data_for_any_account_raises_update_failed(self):
        api = _api(fetch_account_bundle=AsyncMock(return_value=None))
        with pytest.raises(UpdateFailed):
            await _coordinator(api)._async_update_data()

    async def test_rejected_credentials_raise_auth_failed(self):
        api = _api(fetch_account_bundle=AsyncMock(return_value=None))
        api.auth_failed = True
        with pytest.raises(ConfigEntryAuthFailed):
            await _coordinator(api)._async_update_data()

    async def test_missing_tariff_raises_repair_issue(self):
        api = _api()
        coordinator = _coordinator(api)
        with (
            patch.object(
                coord_mod, "process_api_data", new=_processed(None, has_tariff=False)
            ),
            patch.object(coord_mod, "update_electricity_tariff_issue") as issue,
        ):
            await coordinator._async_update_data()

        issue.assert_called_once_with(coordinator.hass, ACCOUNT, False)

    async def test_every_dispatch_reaches_the_history_and_the_minimum_the_processor(
        self,
    ):
        # Relative to now: the history drops what ended more than a week ago.
        start = datetime.now(UTC) + timedelta(hours=1)

        def _dispatch(first_minute, minutes):
            return {
                "start": (start + timedelta(minutes=first_minute)).isoformat(),
                "end": (start + timedelta(minutes=first_minute + minutes)).isoformat(),
            }

        bundle = {
            "account": {"id": "1"},
            "dispatches": {DEVICE_ID: [_dispatch(0, 5), _dispatch(60, 60)]},
        }
        api = _api(fetch_account_bundle=AsyncMock(return_value=bundle))
        entry = MagicMock()
        entry.options = {"min_dispatch_minutes": 15}
        coordinator = OctopusEnergyITDataUpdateCoordinator(
            MagicMock(), entry, api, [ACCOUNT], _public_coordinator()
        )
        seen = {}

        def _process(processed_bundle, account_number, now, *, min_dispatch_duration):
            seen.update(bundle=processed_bundle, minimum=min_dispatch_duration)
            return {"has_electricity_tariff": True}

        with patch.object(coord_mod, "process_api_data", new=_process):
            await coordinator._async_update_data()

        # The history keeps the short dispatch too; the processor leaves out
        # those under the minimum (see the data processor tests).
        assert len(coordinator.dispatch_history._dispatches) == 2
        assert seen == {"bundle": bundle, "minimum": timedelta(minutes=15)}

    async def test_account_data_is_what_the_real_processor_returns(self):
        bundle = {
            "account": {"id": "1", "ledgers": [], "properties": []},
            "devices": [],
            "dispatches": {},
        }
        api = _api(fetch_account_bundle=AsyncMock(return_value=bundle))
        coordinator = _coordinator(api)
        coordinator.statistics = MagicMock(async_import_account=AsyncMock())
        data = await coordinator._async_update_data()
        assert data[ACCOUNT]["account_number"] == ACCOUNT
        assert data[ACCOUNT]["account"] == bundle["account"]
        assert data[ACCOUNT]["has_electricity_tariff"] is False

    async def test_statistics_failure_does_not_fail_the_update(self):
        api = _api()
        coordinator = _coordinator(api)
        coordinator.statistics = MagicMock(
            async_import_account=AsyncMock(side_effect=RuntimeError("recorder down"))
        )
        with patch.object(coord_mod, "process_api_data", new=_processed(None)):
            data = await coordinator._async_update_data()

        assert ACCOUNT in data
        coordinator.statistics.async_import_account.assert_awaited_once()

    async def test_missing_public_tariffs_are_not_asked_at_every_update(self):
        """#55: with the website down they were requested every 30 seconds.

        The public-tariffs coordinator retries by itself after
        ``PUBLIC_PRODUCTS_RETRY_DELAY``.
        """
        api = _api()
        coordinator = _coordinator(api)
        coordinator.public_products_coordinator.data = None
        with patch.object(coord_mod, "process_api_data", new=_processed(None)):
            await coordinator._async_update_data()

        coordinator.public_products_coordinator.async_request_refresh.assert_not_awaited()


# ---------------------------------------------------------------------------
# async_setup_entry / async_unload_entry
# ---------------------------------------------------------------------------


def _hass(entries=()):
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_entries = MagicMock(return_value=list(entries))
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    return hass


def _entry(entry_id="entry-1", data=None, state=ConfigEntryState.LOADED):
    return SimpleNamespace(
        entry_id=entry_id,
        state=state,
        data=data
        or {"email": "a@example.com", "password": "pw", "account_numbers": [ACCOUNT]},
        runtime_data=None,
    )


@pytest.fixture
def setup_patches():
    api = _api()
    public = _public_coordinator()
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
        yield api, public


class TestSetupEntry:
    async def test_success_stores_runtime_data_and_forwards_platforms(
        self, setup_patches
    ):
        api, public = setup_patches
        hass, entry = _hass(), _entry()

        assert await init_mod.async_setup_entry(hass, entry) is True

        runtime = entry.runtime_data
        assert isinstance(runtime, OctopusEnergyITRuntimeData)
        assert runtime.api is api
        assert runtime.account_numbers == [ACCOUNT]
        assert runtime.public_products_coordinator is public
        assert runtime.owns_public_products is True
        hass.config_entries.async_forward_entry_setups.assert_awaited_once()

    async def test_rejected_credentials_raise_auth_failed(self, setup_patches):
        api, _ = setup_patches
        api.authenticate.side_effect = OctopusEnergyITAuthError()
        with pytest.raises(ConfigEntryAuthFailed):
            await init_mod.async_setup_entry(_hass(), _entry())

    async def test_connection_error_raises_not_ready(self, setup_patches):
        api, _ = setup_patches
        api.authenticate.side_effect = OctopusEnergyITConnectionError()
        with pytest.raises(ConfigEntryNotReady):
            await init_mod.async_setup_entry(_hass(), _entry())

    async def test_accounts_discovered_and_saved_when_missing(self, setup_patches):
        hass = _hass()
        entry = _entry(data={"email": "a@example.com", "password": "pw"})

        await init_mod.async_setup_entry(hass, entry)

        saved = hass.config_entries.async_update_entry.call_args.kwargs["data"]
        assert saved["account_numbers"] == [ACCOUNT]
        assert saved["account_number"] == ACCOUNT

    async def test_an_account_added_to_the_login_is_found_at_the_next_setup(
        self, setup_patches
    ):
        """#55: the accounts were those of the first setup for good."""
        api, _ = setup_patches
        api.fetch_accounts_with_initial_data.return_value = [
            {"number": ACCOUNT},
            {"number": "A-NEW00001"},
        ]
        hass, entry = _hass(), _entry()

        await init_mod.async_setup_entry(hass, entry)

        assert entry.runtime_data.account_numbers == [ACCOUNT, "A-NEW00001"]
        saved = hass.config_entries.async_update_entry.call_args.kwargs["data"]
        assert saved["account_numbers"] == [ACCOUNT, "A-NEW00001"]
        assert saved["account_number"] == ACCOUNT

    async def test_unchanged_accounts_do_not_rewrite_the_entry(self, setup_patches):
        hass, entry = _hass(), _entry()

        await init_mod.async_setup_entry(hass, entry)

        hass.config_entries.async_update_entry.assert_not_called()

    @pytest.mark.parametrize(
        "answer",
        [OctopusEnergyITConnectionError(), [], [{"number": None}, "x", {}]],
    )
    async def test_stored_accounts_are_used_when_the_login_names_none(
        self, setup_patches, answer
    ):
        api, _ = setup_patches
        if isinstance(answer, Exception):
            api.fetch_accounts_with_initial_data.side_effect = answer
        else:
            api.fetch_accounts_with_initial_data.return_value = answer
        hass, entry = _hass(), _entry()

        await init_mod.async_setup_entry(hass, entry)

        assert entry.runtime_data.account_numbers == [ACCOUNT]
        hass.config_entries.async_update_entry.assert_not_called()

    async def test_an_answer_in_part_or_in_another_order_keeps_the_stored_accounts(
        self, setup_patches
    ):
        api, _ = setup_patches
        api.fetch_accounts_with_initial_data.return_value = [
            {"number": "A-NEW00001"},
            {"number": "A-NEW00001"},
            {"number": "x" * 40},
            {"number": "A-1<script>"},
        ]
        hass, entry = _hass(), _entry()

        await init_mod.async_setup_entry(hass, entry)

        assert entry.runtime_data.account_numbers == [ACCOUNT, "A-NEW00001"]
        saved = hass.config_entries.async_update_entry.call_args.kwargs["data"]
        assert saved["account_number"] == ACCOUNT

    async def test_the_accounts_of_an_answer_are_cut(self, setup_patches):
        api, _ = setup_patches
        api.fetch_accounts_with_initial_data.return_value = [
            {"number": f"A-{n:08d}"} for n in range(init_mod.MAX_ACCOUNTS + 5)
        ]
        hass, entry = _hass(), _entry()

        await init_mod.async_setup_entry(hass, entry)

        assert len(entry.runtime_data.account_numbers) == init_mod.MAX_ACCOUNTS

    async def test_no_accounts_raises_not_ready(self, setup_patches):
        api, _ = setup_patches
        api.fetch_accounts_with_initial_data.return_value = []
        entry = _entry(data={"email": "a@example.com", "password": "pw"})
        with pytest.raises(ConfigEntryNotReady):
            await init_mod.async_setup_entry(_hass(), entry)

    async def test_second_entry_does_not_own_public_products(self, setup_patches):
        hass = _hass()
        hass.data[DOMAIN] = {"public_owner": "entry-0"}
        entry = _entry()

        await init_mod.async_setup_entry(hass, entry)

        assert entry.runtime_data.owns_public_products is False


class TestRemoveAccountDevice:
    """#77: the device of an account that left the login could not be removed."""

    GONE = "A-GONE0001"

    def _entry(self, login_accounts, accounts=None):
        entry = _entry(
            data={
                "email": "a@example.com",
                "password": "pw",
                "account_numbers": accounts or [self.GONE, ACCOUNT],
                "account_number": self.GONE,
            }
        )
        api = MagicMock()
        if login_accounts is None:
            api.fetch_accounts_with_initial_data = AsyncMock(
                side_effect=OctopusEnergyITConnectionError("down")
            )
        else:
            api.fetch_accounts_with_initial_data = AsyncMock(
                return_value=[{"number": number} for number in login_accounts]
            )
        entry.runtime_data = SimpleNamespace(api=api)
        return entry

    @staticmethod
    def _device(identifier):
        return SimpleNamespace(identifiers={(DOMAIN, identifier)})

    async def test_an_account_the_login_no_longer_names_is_removed(self):
        hass, entry = _hass(), self._entry(frozenset({ACCOUNT}))

        assert await init_mod.async_remove_config_entry_device(
            hass, entry, self._device(self.GONE)
        )

        saved = hass.config_entries.async_update_entry.call_args.kwargs["data"]
        assert saved["account_numbers"] == [ACCOUNT]
        assert saved["account_number"] == ACCOUNT
        assert saved["email"] == "a@example.com"
        hass.config_entries.async_schedule_reload.assert_called_once_with("entry-1")

    @pytest.mark.parametrize(
        ("login_accounts", "identifier", "accounts"),
        [
            (frozenset({ACCOUNT, GONE}), GONE, None),  # the login still has it
            (None, GONE, None),  # the login does not answer
            (frozenset(), GONE, None),  # an answer without accounts
            (frozenset({ACCOUNT}), "public_tariffs", None),  # not an account
            (frozenset({ACCOUNT}), "A-OTHER001", None),  # not of this entry
            (frozenset(), GONE, [GONE]),  # the last account of the entry
        ],
    )
    async def test_any_other_device_stays(self, login_accounts, identifier, accounts):
        hass, entry = _hass(), self._entry(login_accounts, accounts)

        assert not await init_mod.async_remove_config_entry_device(
            hass, entry, self._device(identifier)
        )

        hass.config_entries.async_update_entry.assert_not_called()

    async def test_an_entry_that_is_not_set_up_removes_nothing(self):
        entry = self._entry(None)
        entry.runtime_data = None
        assert not await init_mod.async_remove_config_entry_device(
            _hass(), entry, self._device(self.GONE)
        )


class TestRemoveEntry:
    async def test_the_stored_files_are_removed(self):
        removed = []

        class _Store:
            def __init__(self, hass, version, key, **_kw):
                self.key = key

            async def async_remove(self):
                removed.append(self.key)

        with (
            patch("custom_components.octopus_energy_it.dispatch_history.Store", _Store),
            patch("custom_components.octopus_energy_it.memory.Store", _Store),
        ):
            await init_mod.async_remove_entry(_hass(), _entry())

        assert removed == [
            "octopus_energy_it.entry-1.dispatches",
            "octopus_energy_it.entry-1.memory",
        ]


class TestUnloadEntry:
    def _loaded(self, entry_id="entry-1"):
        entry = _entry(entry_id)
        coordinator = MagicMock()
        coordinator.memory.async_save = AsyncMock()
        coordinator.dispatch_history.async_save = AsyncMock()
        entry.runtime_data = SimpleNamespace(
            account_numbers=[ACCOUNT], coordinator=coordinator
        )
        return entry

    async def test_last_entry_releases_public_products(self):
        entry = self._loaded()
        hass = _hass(entries=[entry])
        hass.data[DOMAIN] = {
            "public_owner": entry.entry_id,
            "public_products_coordinator": object(),
            "public_products_cache": {},
        }

        assert await init_mod.async_unload_entry(hass, entry) is True
        assert hass.data[DOMAIN] == {}

    async def test_owner_unload_frees_ownership_and_reloads_another_entry(self):
        entry, other = self._loaded(), self._loaded("entry-2")
        hass = _hass(entries=[entry, other])
        hass.data[DOMAIN] = {"public_owner": entry.entry_id}

        await init_mod.async_unload_entry(hass, entry)

        assert "public_owner" not in hass.data[DOMAIN]
        hass.config_entries.async_schedule_reload.assert_called_once_with("entry-2")

    async def test_unload_clears_the_coordinator_repairs(self):
        entry = self._loaded()
        hass = _hass(entries=[entry])

        await init_mod.async_unload_entry(hass, entry)

        entry.runtime_data.coordinator.async_clear_repairs.assert_called_once()

    async def test_unload_saves_what_was_waiting_to_be_saved(self):
        """A delayed save would write the files again after their removal."""
        entry = self._loaded()
        coordinator = entry.runtime_data.coordinator

        await init_mod.async_unload_entry(_hass([entry]), entry)

        coordinator.memory.async_save.assert_awaited_once_with()
        coordinator.dispatch_history.async_save.assert_awaited_once_with()

    async def test_failed_platform_unload_keeps_state(self):
        entry = self._loaded()
        hass = _hass(entries=[entry])
        hass.config_entries.async_unload_platforms.return_value = False
        hass.data[DOMAIN] = {"public_owner": entry.entry_id}

        assert await init_mod.async_unload_entry(hass, entry) is False
        assert hass.data[DOMAIN] == {"public_owner": entry.entry_id}


# ---------------------------------------------------------------------------
# set_device_preferences service
# ---------------------------------------------------------------------------


def _service_hass(api, *, state=ConfigEntryState.LOADED, devices=None):
    runtime = SimpleNamespace(
        api=api,
        coordinator=SimpleNamespace(
            data={ACCOUNT: {"devices": devices or [{"id": DEVICE_ID}]}},
            async_request_refresh=AsyncMock(),
        ),
    )
    entry = SimpleNamespace(state=state, runtime_data=runtime)
    hass = MagicMock()
    hass.config_entries.async_entries = MagicMock(return_value=[entry])
    return hass, runtime


def _call(hass, **data):
    payload = {"device_id": DEVICE_ID, "target_percentage": 80, "target_time": "07:00"}
    payload.update(data)
    return SimpleNamespace(hass=hass, data=payload)


class TestSetDevicePreferencesService:
    def test_schema_coerces_percentage(self):
        data = services_mod.SET_DEVICE_PREFERENCES_SCHEMA(
            {"device_id": DEVICE_ID, "target_percentage": "75", "target_time": "06:00"}
        )
        assert data["target_percentage"] == 75.0

    async def test_success_calls_api_and_refreshes(self):
        api = _api()
        hass, runtime = _service_hass(api)

        await services_mod._async_set_device_preferences(_call(hass))

        api.set_device_preferences.assert_awaited_once_with(
            DEVICE_ID, 80, "07:00", time_window=("04:00", "17:00")
        )
        runtime.coordinator.async_request_refresh.assert_awaited_once()

    async def test_percentage_is_left_to_the_client_to_clamp(self):
        """The client is the one place that clamps the target to 10-100."""
        api = _api()
        hass, _ = _service_hass(api)

        await services_mod._async_set_device_preferences(
            _call(hass, target_percentage=150)
        )

        assert api.set_device_preferences.await_args.args[1] == 150

    async def test_unknown_device_raises_validation_error(self):
        hass, _ = _service_hass(_api())
        with pytest.raises(ServiceValidationError) as err:
            await services_mod._async_set_device_preferences(
                _call(hass, device_id="nope")
            )
        assert err.value.translation_key == "device_not_found"

    async def test_device_of_unloaded_entry_is_not_found(self):
        hass, _ = _service_hass(_api(), state=ConfigEntryState.NOT_LOADED)
        with pytest.raises(ServiceValidationError):
            await services_mod._async_set_device_preferences(_call(hass))

    @pytest.mark.parametrize("value", ["22:00", "03:59"])
    async def test_time_outside_window_raises_validation_error(self, value):
        hass, _ = _service_hass(_api())
        with pytest.raises(ServiceValidationError) as err:
            await services_mod._async_set_device_preferences(
                _call(hass, target_time=value)
            )
        assert err.value.translation_key == "invalid_target_time"

    async def test_unparsable_time_raises_validation_error(self):
        api = _api(format_time_to_hh_mm=MagicMock(side_effect=ValueError("bad")))
        hass, _ = _service_hass(api)
        with pytest.raises(ServiceValidationError):
            await services_mod._async_set_device_preferences(
                _call(hass, target_time="soon")
            )

    async def test_api_failure_raises_home_assistant_error(self):
        api = _api(set_device_preferences=AsyncMock(return_value=False))
        hass, _ = _service_hass(api)
        with pytest.raises(HomeAssistantError) as err:
            await services_mod._async_set_device_preferences(_call(hass))
        assert err.value.translation_key == "set_preferences_failed"
        assert not isinstance(err.value, ServiceValidationError)


class TestDeviceTimeWindow:
    def _device(self, time_to="11:00:00"):
        return [
            {
                "id": DEVICE_ID,
                "preferenceSetting": {
                    "scheduleSettings": [{"timeFrom": "04:00:00", "timeTo": time_to}]
                },
            }
        ]

    async def test_device_window_is_enforced(self):
        hass, _ = _service_hass(_api(), devices=self._device())
        with pytest.raises(ServiceValidationError) as err:
            await services_mod._async_set_device_preferences(
                _call(hass, target_time="12:00")
            )
        assert err.value.translation_placeholders["end"] == "11:00"

    async def test_time_inside_device_window_is_sent_with_window(self):
        api = _api()
        hass, _ = _service_hass(api, devices=self._device())
        await services_mod._async_set_device_preferences(
            _call(hass, target_time="10:30")
        )
        assert api.set_device_preferences.await_args.kwargs["time_window"] == (
            "04:00",
            "11:00",
        )


class TestDeviceReauthIssues:
    NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)

    @staticmethod
    def _device(device_id, state, eligible=None, name=None):
        device = {"id": device_id, "status": {"currentState": state}}
        if eligible is not None:
            device["reAuthenticationState"] = {"isEligible": eligible}
        if name:
            device["name"] = name
        return device

    def _run(self, devices, lost_since=None, now=NOW):
        lost_since = {} if lost_since is None else lost_since
        with (
            patch.object(coord_mod.ir, "async_create_issue") as create,
            patch.object(coord_mod.ir, "async_delete_issue") as delete,
        ):
            coord_mod.update_device_reauth_issues("hass", devices, lost_since, now)
        created = {
            c.args[2]: c.kwargs["translation_key"] for c in create.call_args_list
        }
        deleted = [c.args[2] for c in delete.call_args_list]
        return created, deleted, lost_since

    def test_working_device_eligible_for_reauth_raises_nothing(self):
        # isEligible only says re-authentication is supported (#37).
        created, deleted, _ = self._run(
            [
                self._device("d1", "SMART_CONTROL_CAPABLE", eligible=True),
                self._device("d2", "SMART_CONTROL_NOT_AVAILABLE", eligible=True),
                {"id": "d3"},
            ]
        )
        assert created == {}
        assert deleted == [
            "device_reauthentication_d1",
            "device_reauthentication_d2",
            "device_reauthentication_d3",
        ]

    def test_authentication_failed_advice_follows_eligibility(self):
        created, _, _ = self._run(
            [
                self._device("d1", "AUTHENTICATION_FAILED", True, name="Wallbox"),
                self._device("d2", "AUTHENTICATION_FAILED", eligible=False),
                self._device("d3", "AUTHENTICATION_FAILED"),
            ]
        )
        assert created == {
            "device_reauthentication_d1": "device_reauthentication_required",
            "device_reauthentication_d2": "device_readd_required",
            "device_reauthentication_d3": "device_readd_required",
        }

    def test_retired_devices_must_be_added_again(self):
        created, _, _ = self._run(
            [
                self._device("d1", "PENDING_RETIREMENT", eligible=True),
                self._device("d2", "RETIRED"),
            ]
        )
        assert created == {
            "device_reauthentication_d1": "device_retired",
            "device_reauthentication_d2": "device_retired",
        }

    def test_placeholder_uses_name_or_id(self):
        with patch.object(coord_mod.ir, "async_create_issue") as create:
            coord_mod.update_device_reauth_issues(
                "hass",
                [self._device("d1", "RETIRED", name="Wallbox")],
                {},
                self.NOW,
            )
        assert create.call_args.kwargs["translation_placeholders"] == {
            "device": "Wallbox"
        }

    def test_lost_connection_waits_for_grace_period(self):
        device = self._device("d1", "LOST_CONNECTION", eligible=True)
        created, deleted, lost_since = self._run([device])
        assert created == {}
        assert deleted == ["device_reauthentication_d1"]
        assert lost_since == {"d1": self.NOW}

        later = self.NOW + coord_mod.LOST_CONNECTION_GRACE - timedelta(minutes=1)
        created, _, _ = self._run([device], lost_since, later)
        assert created == {}

        later = self.NOW + coord_mod.LOST_CONNECTION_GRACE
        created, _, lost_since = self._run([device], lost_since, later)
        assert created == {
            "device_reauthentication_d1": "device_reauthentication_required"
        }
        assert lost_since == {"d1": self.NOW}

    def test_reconnection_resets_grace_period(self):
        lost_since = {"d1": self.NOW - timedelta(hours=5)}
        created, deleted, lost_since = self._run(
            [self._device("d1", "SMART_CONTROL_CAPABLE")], lost_since
        )
        assert created == {}
        assert deleted == ["device_reauthentication_d1"]
        assert lost_since == {}


class TestBoostChargeService:
    def _call(self, hass, **data):
        return SimpleNamespace(hass=hass, data={"device_id": DEVICE_ID, **data})

    async def test_boost_with_target_and_end_time(self):
        from datetime import UTC, datetime, timedelta

        api = _api(update_boost_charge=AsyncMock(return_value=DEVICE_ID))
        hass, runtime = _service_hass(api)
        end = datetime.now(UTC) + timedelta(hours=2)

        await services_mod._async_boost_charge(
            self._call(hass, target_percentage=80, end_time=end)
        )

        api.update_boost_charge.assert_awaited_once_with(
            DEVICE_ID, "BOOST", target_percentage=80, end_time=end
        )
        runtime.coordinator.async_request_refresh.assert_awaited_once()

    async def test_end_time_in_the_past_is_rejected(self):
        from datetime import UTC, datetime, timedelta

        api = _api(update_boost_charge=AsyncMock(return_value=DEVICE_ID))
        hass, _ = _service_hass(api)
        with pytest.raises(ServiceValidationError) as err:
            await services_mod._async_boost_charge(
                self._call(hass, end_time=datetime.now(UTC) - timedelta(minutes=1))
            )
        assert err.value.translation_key == "boost_end_in_past"
        api.update_boost_charge.assert_not_awaited()

    async def test_rejected_boost_raises(self):
        api = _api(update_boost_charge=AsyncMock(return_value=None))
        hass, _ = _service_hass(api)
        with pytest.raises(HomeAssistantError) as err:
            await services_mod._async_boost_charge(self._call(hass))
        assert err.value.translation_key == "boost_charge_failed"

    def test_schema_bounds_target(self):
        import voluptuous as vol

        with pytest.raises(vol.Invalid):
            services_mod.BOOST_CHARGE_SCHEMA(
                {"device_id": DEVICE_ID, "target_percentage": 5}
            )


class TestSetupEntrySession:
    """The API client gets its own cookie-less session (production outage)."""

    async def test_api_session_has_no_cookie_jar_and_tariffs_use_shared(
        self, setup_patches
    ):
        own_session, shared_session = object(), object()
        with (
            patch.object(
                init_mod, "async_create_clientsession", return_value=own_session
            ) as create,
            patch.object(
                init_mod, "async_get_clientsession", return_value=shared_session
            ),
        ):
            await init_mod.async_setup_entry(_hass(), _entry())

        cookie_jar = create.call_args.kwargs["cookie_jar"]
        assert isinstance(cookie_jar, init_mod.aiohttp.DummyCookieJar)
        assert init_mod.OctopusEnergyIT.call_args.args[2] is own_session
        public_call = init_mod.async_get_public_products_coordinator.call_args
        assert public_call.args[1] is shared_session
