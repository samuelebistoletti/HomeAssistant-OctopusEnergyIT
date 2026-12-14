"""Module stubs and shared builders for the OctopusEnergyIT tests.

This is the only place that stubs Home Assistant: the stub block runs before
any test module is collected, so ``homeassistant`` and the third-party
dependencies resolve without a real installation. Test modules import from
``homeassistant`` and the integration directly and never touch ``sys.modules``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date as _date_type, datetime
import os
import sys
import types
from unittest.mock import AsyncMock, MagicMock

# Ensure the project root is on sys.path so that
# `custom_components.octopus_energy_it.*` can be imported as real packages.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


# ---------------------------------------------------------------------------
# Module stubs — injected before any integration code is imported
# ---------------------------------------------------------------------------


def _stub(dotted_name: str) -> types.ModuleType:
    """Return (and register) a minimal stub module (idempotent)."""
    if dotted_name not in sys.modules:
        mod = types.ModuleType(dotted_name)
        # Wire up attribute on parent so `from parent import child` works.
        parts = dotted_name.rsplit(".", 1)
        if len(parts) == 2:
            parent = sys.modules.get(parts[0])
            if parent is not None:
                setattr(parent, parts[1], mod)
        sys.modules[dotted_name] = mod
    return sys.modules[dotted_name]


class AbortFlow(Exception):
    """Stand-in for homeassistant.data_entry_flow.AbortFlow."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _install_config_flow_stub(ce) -> None:
    """Install a minimal ConfigFlow that records results as plain dicts.

    Flow steps return dicts shaped like Home Assistant's FlowResult; the
    ``hass`` attribute is expected to provide ``config_entries`` with
    ``async_entries(domain)`` and ``async_get_entry(entry_id)``.
    """

    class ConfigFlow:
        def __init_subclass__(cls, domain=None, **kwargs):
            super().__init_subclass__(**kwargs)
            cls.DOMAIN = domain

        def __init__(self) -> None:
            self.context: dict = {}
            self.unique_id = None
            self.hass = None
            self.updated: dict | None = None

        async def async_set_unique_id(self, unique_id=None, **_kw):
            self.unique_id = unique_id

        def _abort_if_unique_id_configured(self):
            for entry in self.hass.config_entries.async_entries(self.DOMAIN):
                if entry.unique_id == self.unique_id:
                    raise AbortFlow("already_configured")

        def _abort_if_unique_id_mismatch(self, *, reason="unique_id_mismatch"):
            entry = self._get_entry_from_context()
            if entry.unique_id is not None and entry.unique_id != self.unique_id:
                raise AbortFlow(reason)

        def _get_entry_from_context(self):
            return self.hass.config_entries.async_get_entry(self.context["entry_id"])

        _get_reauth_entry = _get_entry_from_context
        _get_reconfigure_entry = _get_entry_from_context

        def async_show_form(
            self,
            *,
            step_id,
            data_schema=None,
            errors=None,
            description_placeholders=None,
        ):
            return {
                "type": "form",
                "step_id": step_id,
                "errors": errors or {},
                "description_placeholders": description_placeholders,
            }

        def async_create_entry(self, *, title, data):
            return {"type": "create_entry", "title": title, "data": data}

        def async_abort(self, *, reason):
            return {"type": "abort", "reason": reason}

        def async_update_reload_and_abort(
            self,
            entry,
            *,
            data=None,
            title=None,
            reason="reconfigure_successful",
            **_kw,
        ):
            self.updated = {"entry": entry, "data": data, "title": title}
            return {"type": "abort", "reason": reason}

    ce.ConfigFlow = ConfigFlow
    ce.ConfigFlowResult = dict
    ce.SOURCE_REAUTH = "reauth"
    ce.SOURCE_RECONFIGURE = "reconfigure"


def _install_stubs() -> None:
    """Install all required stubs (safe to call multiple times)."""

    # ---- custom_components package (must be a proper package with __path__) ----
    _cc_path = os.path.join(_REPO_ROOT, "custom_components")
    _oeit_path = os.path.join(_cc_path, "octopus_energy_it")

    if "custom_components" not in sys.modules:
        _cc = types.ModuleType("custom_components")
        _cc.__path__ = [_cc_path]
        _cc.__package__ = "custom_components"
        sys.modules["custom_components"] = _cc

    if "custom_components.octopus_energy_it" not in sys.modules:
        _oeit = types.ModuleType("custom_components.octopus_energy_it")
        _oeit.__path__ = [_oeit_path]
        _oeit.__package__ = "custom_components.octopus_energy_it"
        sys.modules["custom_components.octopus_energy_it"] = _oeit
        sys.modules["custom_components"].octopus_energy_it = _oeit

    # ---- third-party ----
    _aiohttp = _stub("aiohttp")
    if not hasattr(_aiohttp, "ClientSession"):
        _aiohttp.ClientSession = object

        # Mirror aiohttp's exception hierarchy so code can tell transport
        # errors apart from other failures.
        class _ClientError(Exception):
            pass

        class _ClientResponseError(_ClientError):
            def __init__(self, request_info=None, history=(), status=None, **kw):
                self.status = status
                super().__init__(f"HTTP {status}")

        class _ClientConnectionError(_ClientError):
            pass

        _aiohttp.ClientError = _ClientError
        _aiohttp.ClientResponseError = _ClientResponseError
        _aiohttp.ClientConnectionError = _ClientConnectionError

        class _DummyCookieJar:
            """Stand-in for aiohttp's cookie jar that stores nothing."""

        _aiohttp.DummyCookieJar = _DummyCookieJar

        class _ClientTimeout:
            def __init__(
                self, *, total=None, connect=None, sock_read=None, sock_connect=None
            ):
                self.total = total

        _aiohttp.ClientTimeout = _ClientTimeout

    _jwt = _stub("jwt")
    if not hasattr(_jwt, "decode"):
        _jwt.decode = MagicMock(return_value={})
        _jwt.PyJWTError = Exception

    # ---- homeassistant hierarchy ----
    _stub("homeassistant")
    _stub("homeassistant.components")
    _stub("homeassistant.helpers")
    _stub("homeassistant.util")

    _const = _stub("homeassistant.const")
    if not hasattr(_const, "UnitOfTime"):
        _const.UnitOfTime = types.SimpleNamespace(DAYS="d", HOURS="h", MINUTES="min")
    if not hasattr(_const, "EntityCategory"):
        _const.EntityCategory = types.SimpleNamespace(
            CONFIG="config", DIAGNOSTIC="diagnostic"
        )
    if not hasattr(_const, "Platform"):
        _const.Platform = types.SimpleNamespace(
            BINARY_SENSOR="binary_sensor",
            SENSOR="sensor",
            SWITCH="switch",
            NUMBER="number",
            SELECT="select",
            EVENT="event",
        )

    _core = _stub("homeassistant.core")
    if not hasattr(_core, "HomeAssistant"):
        _core.HomeAssistant = type("HomeAssistant", (), {})
        _core.ServiceCall = type("ServiceCall", (), {})
        _core.callback = lambda f: f
    if not hasattr(_core, "SupportsResponse"):
        _core.SupportsResponse = types.SimpleNamespace(
            NONE="none", OPTIONAL="optional", ONLY="only"
        )
        _core.ServiceResponse = dict

    _exc = _stub("homeassistant.exceptions")
    if not hasattr(_exc, "HomeAssistantError"):
        # Mirror Home Assistant's exception hierarchy.
        class _HomeAssistantError(Exception):
            def __init__(
                self,
                *args,
                translation_domain=None,
                translation_key=None,
                translation_placeholders=None,
            ):
                super().__init__(*args)
                self.translation_domain = translation_domain
                self.translation_key = translation_key
                self.translation_placeholders = translation_placeholders

        _exc.HomeAssistantError = _HomeAssistantError
        _exc.ServiceValidationError = type(
            "ServiceValidationError", (_HomeAssistantError,), {}
        )
        _exc.ConfigEntryError = type("ConfigEntryError", (_HomeAssistantError,), {})
        _exc.ConfigEntryNotReady = type(
            "ConfigEntryNotReady", (_HomeAssistantError,), {}
        )
        _exc.ConfigEntryAuthFailed = type(
            "ConfigEntryAuthFailed", (_exc.ConfigEntryError,), {}
        )

    _ce = _stub("homeassistant.config_entries")
    if not hasattr(_ce, "ConfigEntry"):

        class _ConfigEntry:
            data: dict = {}

            def __class_getitem__(cls, _item):
                return cls

        _ce.ConfigEntry = _ConfigEntry
        _ce.ConfigEntryState = types.SimpleNamespace(
            LOADED="loaded", NOT_LOADED="not_loaded", SETUP_RETRY="setup_retry"
        )
        _install_config_flow_stub(_ce)

    _cv = _stub("homeassistant.helpers.config_validation")
    if not hasattr(_cv, "string"):
        _cv.string = str
        _cv.date = lambda value: (
            value if isinstance(value, _date_type) else _date_type.fromisoformat(value)
        )
        _cv.datetime = lambda value: (
            value if isinstance(value, datetime) else datetime.fromisoformat(value)
        )
        _cv.config_entry_only_config_schema = lambda domain: None
    sys.modules["homeassistant.helpers"].config_validation = _cv

    _typing = _stub("homeassistant.helpers.typing")
    if not hasattr(_typing, "ConfigType"):
        _typing.ConfigType = dict

    _dt = _stub("homeassistant.util.dt")
    if not hasattr(_dt, "utcnow"):
        from datetime import date as _date, time as _time
        from zoneinfo import ZoneInfo

        _local_tz = ZoneInfo("Europe/Rome")  # DEFAULT_TIME_ZONE in the tests

        # These mirror homeassistant.util.dt: a non-string or None argument
        # raises as it does in Home Assistant, and a naive datetime is local
        # time, so code that skips a None check fails here too.
        def _parse_dt(value):
            if not isinstance(value, str):
                raise TypeError(f"parse_datetime expects a string, got {value!r}")
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                return None

        def _as_utc(dt_obj):
            if dt_obj.tzinfo is None:
                dt_obj = dt_obj.replace(tzinfo=_local_tz)
            return dt_obj.astimezone(UTC)

        def _as_local(dt_obj):
            if dt_obj.tzinfo is None:
                dt_obj = dt_obj.replace(tzinfo=_local_tz)
            return dt_obj.astimezone(_local_tz)

        def _start_of_local_day(day=None):
            if day is None:
                day = datetime.now(_local_tz).date()
            elif isinstance(day, datetime):
                day = _as_local(day).date()
            return datetime.combine(day, _time(), tzinfo=_local_tz)

        def _parse_date(value):
            try:
                return _date.fromisoformat(value)
            except ValueError:
                return None

        _dt.utcnow = lambda: datetime.now(tz=UTC)
        _dt.now = lambda: datetime.now(_local_tz)
        _dt.parse_datetime = _parse_dt
        _dt.parse_date = _parse_date
        _dt.as_utc = _as_utc
        _dt.as_local = _as_local
        _dt.start_of_local_day = _start_of_local_day
        _dt.utc_from_timestamp = lambda ts: datetime.fromtimestamp(ts, tz=UTC)
        _dt.DEFAULT_TIME_ZONE = _local_tz
    sys.modules["homeassistant.util"].dt = _dt

    _coord = _stub("homeassistant.helpers.update_coordinator")
    if not hasattr(_coord, "CoordinatorEntity"):

        class _CoordinatorEntity:
            def __init__(self, coordinator):
                self.coordinator = coordinator

            @property
            def available(self):
                # Mirrors CoordinatorEntity: unavailable after a failed update.
                return (
                    getattr(self.coordinator, "last_update_success", True) is not False
                )

            async def async_update(self):
                pass

        class _DataUpdateCoordinator:
            """Minimal generic DataUpdateCoordinator."""

            def __class_getitem__(cls, _item):
                return cls

            def __init__(
                self,
                hass=None,
                logger=None,
                *,
                config_entry=None,
                name=None,
                update_interval=None,
                update_method=None,
                **_kwargs,
            ):
                self.hass = hass
                self.logger = logger
                self.config_entry = config_entry
                self.name = name
                self.update_interval = update_interval
                self.update_method = update_method
                self.data = None
                self.last_update_success = True

            async def async_refresh(self):
                method = self.update_method or self._async_update_data
                self.data = await method()

            async_request_refresh = async_refresh
            async_config_entry_first_refresh = async_refresh

            def async_set_updated_data(self, data):
                self.data = data

        _coord.CoordinatorEntity = _CoordinatorEntity
        _coord.DataUpdateCoordinator = _DataUpdateCoordinator
        _coord.UpdateFailed = type(
            "UpdateFailed",
            (sys.modules["homeassistant.exceptions"].HomeAssistantError,),
            {},
        )

    _dr = _stub("homeassistant.helpers.device_registry")
    if not hasattr(_dr, "DeviceInfo"):
        _dr.DeviceInfo = dict
        _dr.DeviceEntry = types.SimpleNamespace

    _ir = _stub("homeassistant.helpers.issue_registry")
    if not hasattr(_ir, "async_create_issue"):
        _ir.async_create_issue = MagicMock()
        _ir.async_delete_issue = MagicMock()
        _ir.IssueSeverity = types.SimpleNamespace(
            CRITICAL="critical", ERROR="error", WARNING="warning"
        )

    _service = _stub("homeassistant.helpers.service")

    def _register_admin_service(
        hass, domain, service, service_func, schema=None, supports_response=None
    ):
        # Home Assistant wraps the handler to refuse a user who is not an
        # administrator; here the registration is enough.
        hass.services.async_register(
            domain, service, service_func, schema, supports_response
        )

    _service.async_register_admin_service = MagicMock(
        side_effect=_register_admin_service
    )

    _ep = _stub("homeassistant.helpers.entity_platform")
    if not hasattr(_ep, "AddEntitiesCallback"):
        _ep.AddEntitiesCallback = type("AddEntitiesCallback", (), {})

    _ac = _stub("homeassistant.helpers.aiohttp_client")
    if not hasattr(_ac, "async_get_clientsession"):
        _ac.async_get_clientsession = MagicMock(return_value=None)
    if not hasattr(_ac, "async_create_clientsession"):
        _ac.async_create_clientsession = MagicMock(return_value=None)

    _diag = _stub("homeassistant.components.diagnostics")
    if not hasattr(_diag, "async_redact_data"):

        def _redact(data, to_redact):
            if isinstance(data, list):
                return [_redact(item, to_redact) for item in data]
            if not isinstance(data, dict):
                return data
            return {
                key: "**REDACTED**" if key in to_redact else _redact(value, to_redact)
                for key, value in data.items()
            }

        _diag.async_redact_data = _redact

    _rec = _stub("homeassistant.components.recorder")
    if not hasattr(_rec, "get_instance"):
        _rec.get_instance = MagicMock()
        _rec_models = _stub("homeassistant.components.recorder.models")
        _rec_models.StatisticData = dict
        _rec_models.StatisticMetaData = dict
        _rec_models.StatisticMeanType = types.SimpleNamespace(NONE=0, ARITHMETIC=1)
        _rec_stats = _stub("homeassistant.components.recorder.statistics")
        _rec_stats.async_add_external_statistics = MagicMock()
        _rec_stats.get_last_statistics = MagicMock(return_value={})
        _rec_stats.statistics_during_period = MagicMock(return_value={})

    _sensor = _stub("homeassistant.components.sensor")
    if not hasattr(_sensor, "SensorEntity"):
        _sensor.SensorEntity = type("SensorEntity", (), {})
        _sensor.SensorDeviceClass = types.SimpleNamespace(
            TIMESTAMP="timestamp",
            ENERGY="energy",
            MONETARY="monetary",
            POWER="power",
            GAS="gas",
            DATA_RATE="data_rate",
            DURATION="duration",
            ENERGY_STORAGE="energy_storage",
        )
        _sensor.SensorStateClass = types.SimpleNamespace(
            MEASUREMENT="measurement",
            TOTAL_INCREASING="total_increasing",
            TOTAL="total",
        )

    _bs = _stub("homeassistant.components.binary_sensor")
    if not hasattr(_bs, "BinarySensorEntity"):
        _bs.BinarySensorEntity = type("BinarySensorEntity", (), {})

    _sw = _stub("homeassistant.components.switch")
    if not hasattr(_sw, "SwitchEntity"):
        _sw.SwitchEntity = type("SwitchEntity", (), {})

    _num = _stub("homeassistant.components.number")
    if not hasattr(_num, "NumberEntity"):
        _num.NumberEntity = type("NumberEntity", (), {})
        _num.NumberMode = types.SimpleNamespace(SLIDER="slider", BOX="box")
        _num.RestoreNumber = type("RestoreNumber", (), {})

    _sel = _stub("homeassistant.components.select")
    if not hasattr(_sel, "SelectEntity"):
        _sel.SelectEntity = type("SelectEntity", (), {})

    _event = _stub("homeassistant.components.event")
    if not hasattr(_event, "EventEntity"):

        class _EventEntity:
            """Records the triggered events like Home Assistant's EventEntity."""

            def _trigger_event(self, event_type, event_attributes=None):
                self.__dict__.setdefault("triggered", []).append(
                    (event_type, event_attributes)
                )

            async def async_get_last_state(self):
                return None

        _event.EventEntity = _EventEntity

    _storage = _stub("homeassistant.helpers.storage")
    if not hasattr(_storage, "Store"):

        class _Store:
            """In-memory Store: ``saved`` holds what async_delay_save would write."""

            def __init__(self, hass, version, key, **_kw):
                self.key = key
                self.loaded = None
                self.saved = None
                self.removed = False

            async def async_load(self):
                return self.loaded

            def async_delay_save(self, data_func, delay=0):
                self.saved = data_func()

            async def async_save(self, data):
                self.saved = data

            async def async_remove(self):
                self.removed = True

        _storage.Store = _Store

    _http = _stub("homeassistant.components.http")
    if not hasattr(_http, "HomeAssistantView"):

        class _HomeAssistantView:
            @staticmethod
            def json_message(message, status_code=200):
                return {"message": message, "status": status_code}

        _http.HomeAssistantView = _HomeAssistantView
        _http.KEY_HASS = "hass"

        @dataclass(frozen=True)
        class _StaticPathConfig:
            url_path: str
            path: str
            cache_headers: bool = True

        _http.StaticPathConfig = _StaticPathConfig
        _frontend = _stub("homeassistant.components.frontend")
        _frontend.add_extra_js_url = MagicMock()
        _http_auth = _stub("homeassistant.components.http.auth")
        _http_auth.async_sign_path = MagicMock(
            side_effect=lambda _hass, path, _expires, **_kw: f"{path}?authSig=x"
        )

    _web = _stub("aiohttp.web")
    if not hasattr(_web, "HTTPFound"):

        class _HTTPFound(Exception):
            def __init__(self, location):
                super().__init__(location)
                self.location = location

        _web.HTTPFound = _HTTPFound
        _web.Request = object
        _web.StreamResponse = object


_install_stubs()

# ---------------------------------------------------------------------------
# Shared builders
# ---------------------------------------------------------------------------

ACCOUNT_NUMBER = "A-TEST1234"


def make_coordinator(account_data=None, *, account: str = ACCOUNT_NUMBER) -> MagicMock:
    """Return a coordinator double holding *account_data* for *account*.

    Entities are built on it with their real constructor, for example
    ``OctopusElectricityPriceSensor(account, make_coordinator(data))``: the
    stubbed ``CoordinatorEntity`` only stores the coordinator.
    """
    coordinator = MagicMock()
    coordinator.data = {account: account_data if account_data is not None else {}}
    coordinator.last_update_success = True
    coordinator.async_request_refresh = AsyncMock()
    from custom_components.octopus_energy_it.memory import EntryMemory

    coordinator.memory = EntryMemory(None, "test")
    return coordinator
