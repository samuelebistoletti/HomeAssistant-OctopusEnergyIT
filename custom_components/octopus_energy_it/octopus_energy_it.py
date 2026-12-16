"""Provide the OctopusEnergyIT class for interacting with the Octopus Energy API.

Includes methods for authentication, fetching account details,
managing devices, and retrieving electricity usage and tariff data.
"""

import asyncio
import copy
from datetime import UTC, date, datetime, timedelta
import json
import logging
import time

import aiohttp
import jwt

from .cache import TimedCache
from .const import (
    DEFAULT_TIME_WINDOW,
    LOG_API_RESPONSES,
    LOG_TOKEN_RESPONSES,
    LOGIN_INITIAL_DELAY,
    LOGIN_MAX_DELAY,
    LOGIN_RETRIES,
    TOKEN_AUTO_REFRESH_INTERVAL,
    TOKEN_REFRESH_MARGIN,
)
from .data_processor import ELECTRICITY, GAS, first_supply_point, supply_point_id
from .queries import (
    ACCOUNT_DISCOVERY_QUERY,
    BILL_ATTACHMENTS_QUERY,
    BILLS_QUERY,
    BOOST_CHARGE_MUTATION,
    CHARGING_SESSIONS_QUERY,
    COMPREHENSIVE_QUERY,
    DEVICE_SUSPENSION_MUTATION,
    DEVICES_QUERY,
    ELECTRICITY_DAILY_QUERY,
    FLEX_PLANNED_DISPATCHES_QUERY,
    GAS_METER_READINGS_QUERY,
    LOGIN_MUTATION,
    PROPERTY_ELECTRICITY_MEASUREMENTS_QUERY,
    RATE_LIMIT_INFO_QUERY,
    REFRESH_TOKEN_MUTATION,
    SET_DEVICE_PREFERENCES_MUTATION,
    SUBMIT_GAS_SELF_READING_MUTATION,
)
from .util import mask, parse_utc, read_capped, to_float, web_url

_LOGGER = logging.getLogger(__name__)

GRAPH_QL_ENDPOINT = "https://api.oeit-kraken.energy/v1/graphql/"
GRAPHQL_REQUEST_TIMEOUT = 30  # seconds, per request
TRANSPORT_ATTEMPTS = 2  # one retry on network/DNS errors
TRANSPORT_RETRY_DELAY = 2  # seconds
# After the API refuses the login with a plain HTTP 4xx (not a GraphQL error),
# do not try to log in again for this long: retrying at every 30-second update
# only adds load while the block lasts.
LOGIN_BLOCKED_COOLDOWN = 5 * 60  # seconds
# After a login that got no answer, or a token refresh that Kraken rate
# limited, wait this long: every request of an update would otherwise send
# the refresh token and the password again.
LOGIN_RETRY_WAIT = 60  # seconds
# A failed account query is answered with the last known account, devices and
# dispatches for this long after the last query that worked: a short API
# hiccup must not make every entity unavailable, a real outage must show.
ACCOUNT_OUTAGE_GRACE = 5 * 60  # seconds
# After readings, daily consumption or charging sessions could not be read,
# ask again after this long, not at every 30-second update.
RETRY_AFTER_FAILURE = 5 * 60  # seconds


# Two-speed polling: account, balances, tariffs and contracts change rarely,
# so the full query runs at most this often; the other polls only refresh the
# devices (status, preferences) and their planned dispatches.
ACCOUNT_REFRESH = 15 * 60  # seconds
# Kraken allows 5 flexPlannedDispatches requests a minute per user (shared
# with the Octopus app): stay at 4 a minute in total, whatever the devices.
DISPATCH_REQUESTS_PER_MINUTE = 4


DAILY_PAGE = 366
DAILY_MAX_PAGES = 10
# After the history, each refresh reads only the latest days: a day can be
# published late or corrected.
DAILY_RECENT_DAYS = 14
TIME_BANDS = ("F1", "F2", "F3")


# Meter readings change about once a day: refresh them at most this often.
READINGS_REFRESH = 30 * 60  # seconds
# How many recent POINT_IN_TIME readings to fetch: enough to find two readings
# of the same register when the API returns several registers per day.
ELECTRICITY_READINGS_WINDOW = 10
# Gas readings are sparse (often monthly); a few are enough to bridge gaps.
GAS_READINGS_WINDOW = 5

# Charging sessions change rarely: refresh them at most this often.
CHARGING_SESSION_REFRESH = 15 * 60  # seconds
# Sessions requested on each refresh; a session lasts hours, so a handful is
# enough between two refreshes 15 minutes apart.
CHARGING_SESSION_RECENT = 10
# Once per device and Home Assistant run, the whole history is read in pages
# (``before`` is a DateTime, not a cursor), so the statistics can be backfilled
# after a first install or a long downtime.
CHARGING_SESSION_PAGE = 50
CHARGING_SESSION_MAX_PAGES = 10


# Bills are monthly: read them again at most this often.
BILLS_REFRESH = 6 * 60 * 60  # seconds
# Smart devices used per account: a home has one or two.
MAX_DEVICES = 20
# Planned dispatches used per device: Kraken plans a day or two, a few each.
MAX_PLANNED_DISPATCHES = 100
# The largest answer read: a page of 1000 days of consumption is well under 1 MB.
MAX_ANSWER_BYTES = 10_000_000
# A bill PDF link lives about an hour: one request serves this many seconds,
# when the link then has at least as long again to live.
BILL_PDF_REUSE = 10 * 60
BILL_PDF_MIN_VALIDITY = 2 * BILL_PDF_REUSE
BILLS_PAGE = 20
BILLS_MAX_PAGES = 10


def round_up_to_half_hour(moment: datetime) -> datetime:
    """Round *moment* up to the next :00 or :30 (Kraken rejects other boost end times)."""
    aligned = moment.replace(second=0, microsecond=0)
    if aligned.minute % 30 or aligned != moment:
        aligned += timedelta(minutes=30 - aligned.minute % 30)
    return aligned


def _parse_day(value: str) -> datetime:
    """Return a day's start as an instant; a start that cannot be read sorts first."""
    return parse_utc(value) or datetime.min.replace(tzinfo=UTC)


class OctopusEnergyITError(Exception):
    """Base error of the Octopus Energy Italy API client."""

    # The Kraken error code and the GraphQL errors, when the API gave any.
    code: str | None = None
    errors: tuple[dict, ...] | list[dict] = ()


class OctopusEnergyITAuthError(OctopusEnergyITError):
    """The API rejected the credentials."""


class OctopusEnergyITConnectionError(OctopusEnergyITError):
    """The API could not be reached or answered unexpectedly."""


class OctopusEnergyITRequestError(OctopusEnergyITError):
    """The API rejected a request; ``code`` holds the Kraken error code."""

    def __init__(
        self, code: str | None, message: str, errors: list[dict] | None = None
    ) -> None:
        """Store the Kraken error *code* and the GraphQL *errors* with the message."""
        super().__init__(message)
        self.code = code
        self.errors = errors or []

    @classmethod
    def from_errors(cls, errors: list[dict]) -> "OctopusEnergyITRequestError":
        """Build the error from the ``errors`` of a GraphQL answer."""
        first = errors[0] if errors and isinstance(errors[0], dict) else {}
        extensions = first.get("extensions")
        return cls(
            extensions.get("errorCode") if isinstance(extensions, dict) else None,
            first.get("message") or "Request rejected",
            errors,
        )


class TokenManager:
    """Store and validate auth token details."""

    def __init__(self) -> None:
        """Start without any token."""
        self._token: str | None = None
        self._expiry: float | None = None
        self._refresh_token: str | None = None
        self._refresh_expiry: float | None = None

    @property
    def token(self) -> str | None:
        """Return the current token, if any."""
        return self._token

    @property
    def expiry(self) -> float | None:
        """Return the token expiry timestamp."""
        return self._expiry

    @property
    def is_valid(self) -> bool:
        """Return True when a token exists and is not close to expiry."""
        if not self._token:
            return False

        if self._expiry is None:
            return True

        now = datetime.now(UTC).timestamp()
        if now >= self._expiry - TOKEN_REFRESH_MARGIN:
            _LOGGER.debug(
                "Token validity check: INVALID (expires in %s seconds)",
                int(self._expiry - now),
            )
            return False

        return True

    def set_token(self, token: str, expiry: float | None = None) -> None:
        """Store a new token and calculate its expiry."""
        self._token = token

        if expiry is not None:
            self._expiry = float(expiry)
            return

        try:
            # Signature verification is intentionally skipped: we trust the token
            # because it was obtained over HTTPS from the Kraken API moments ago.
            # We only need the `exp` claim to schedule a proactive refresh.
            decoded = jwt.decode(token, options={"verify_signature": False})
            exp = decoded.get("exp")
            self._expiry = float(exp) if exp is not None else None
        except Exception as exc:  # noqa: BLE001 - any undecodable token: use a fixed lifetime
            now = datetime.now(UTC).timestamp()
            self._expiry = now + TOKEN_AUTO_REFRESH_INTERVAL
            _LOGGER.debug(
                "Unable to decode token expiry (%s). Falling back to %s minutes.",
                exc,
                TOKEN_AUTO_REFRESH_INTERVAL // 60,
            )

    def clear(self) -> None:
        """Forget the current access token (the refresh token is kept)."""
        self._token = None
        self._expiry = None

    # -- refresh token --------------------------------------------------

    def set_refresh_token(
        self, refresh_token: str | None, expires_at: float | None
    ) -> None:
        """Store the refresh token and its expiry (Unix timestamp)."""
        self._refresh_token = refresh_token or None
        self._refresh_expiry = float(expires_at) if expires_at is not None else None

    @property
    def refresh_token(self) -> str | None:
        """Return the refresh token while it is still usable, else None."""
        token = self._refresh_token
        expiry = self._refresh_expiry
        if not token:
            return None
        if (
            expiry is not None
            and datetime.now(UTC).timestamp() >= expiry - TOKEN_REFRESH_MARGIN
        ):
            return None
        return token

    def clear_refresh_token(self) -> None:
        """Forget the refresh token."""
        self._refresh_token = None
        self._refresh_expiry = None


def _is_http_refusal(status: int | None) -> bool:
    """Return True for a 4xx status other than 429 (too many requests)."""
    return status is not None and 400 <= status < 500 and status != 429


class _GraphQLClient:
    """Minimal async GraphQL client backed by aiohttp.

    Dependency-free replacement for the abandoned ``python-graphql-client``
    package (issue #23). It implements only the ``execute_async`` surface this
    integration uses. ``aiohttp`` ships with Home Assistant core, so unlike the
    external package it can never fail to install — which was the cause of the
    "No module named 'python_graphql_client'" error that broke the config flow.
    """

    def __init__(
        self,
        endpoint: str,
        headers: dict | None = None,
        *,
        session: aiohttp.ClientSession | None = None,
        timeout: float = GRAPHQL_REQUEST_TIMEOUT,
    ) -> None:
        """Store the GraphQL *endpoint*, default *headers* and HTTP *session*.

        Pass a long-lived session (the integration creates one per entry):
        opening a new session per request re-resolves DNS and re-does the TLS
        handshake every time, which caused the intermittent "Timeout while
        contacting DNS servers" failures (issue #22). Without a session a
        short-lived one is created per call.
        """
        self.endpoint = endpoint
        self.headers = headers or {}
        self._session = session
        self._timeout = timeout

    async def execute_async(
        self,
        query: str,
        variables: dict | None = None,
        operation_name: str | None = None,
        headers: dict | None = None,
    ) -> dict:
        """Execute a GraphQL request and return the parsed JSON response.

        Raises ``aiohttp.ClientError`` or ``TimeoutError`` on transport
        failures and on HTTP errors whose body is not a GraphQL JSON payload.
        """
        body: dict = {"query": query}
        if variables:
            body["variables"] = variables
        if operation_name:
            body["operationName"] = operation_name

        request_headers = {**self.headers, **(headers or {})}
        if self._session is not None:
            return await self._post(self._session, body, request_headers)
        async with aiohttp.ClientSession() as session:
            return await self._post(session, body, request_headers)

    async def _post(
        self, session: aiohttp.ClientSession, body: dict, headers: dict
    ) -> dict:
        async with session.post(
            self.endpoint,
            json=body,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=self._timeout),
            # The body can hold the email and the password, or the refresh
            # token: a redirect would send it again to wherever it points.
            allow_redirects=False,
        ) as response:
            if 300 <= response.status < 400:
                raise aiohttp.ClientError(
                    f"The API answered with a redirect ({response.status})"
                )
            answer = await read_capped(response, MAX_ANSWER_BYTES)
            if answer is None:
                raise aiohttp.ClientError(
                    f"The API answer is larger than {MAX_ANSWER_BYTES} bytes"
                )
            if response.status != 200:
                # GraphQL servers may answer 4xx with a JSON "errors" payload:
                # hand it to the caller; anything else is a transport error.
                try:
                    payload = json.loads(answer)
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and "errors" in payload:
                    return payload
                response.raise_for_status()
            return json.loads(answer)


class OctopusEnergyIT:
    """Client for the Octopus Energy Italy (Kraken) GraphQL API."""

    def __init__(
        self,
        email: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Initialize the OctopusEnergyIT API client.

        Args:
            email: The email address for the Octopus Energy Italy account
            password: The password for the Octopus Energy Italy account
            session: Long-lived aiohttp session without a cookie jar;
                recommended outside tests

        """
        self._email = email
        self._password = password
        self._session = session
        # True after the API rejected the credentials (KT-CT-1138).
        self.auth_failed = False

        self._token_manager = TokenManager()
        self._login_lock = asyncio.Lock()
        self._missing_device_logged_accounts: set[str] = set()
        # request arguments -> readings; readings change daily
        self._readings_cache = TimedCache(READINGS_REFRESH)
        # device_id -> last planned dispatches fetched successfully
        self._last_dispatches: dict[str, list[dict]] = {}
        # account_number -> smart devices of its last successful devices query
        self._last_devices: dict[str, list[dict]] = {}
        # device_id -> when its planned dispatches were last requested
        self._dispatches_requested_at: dict[str, float] = {}
        # account_number -> account payload of the last full query
        self._account_cache = TimedCache(ACCOUNT_REFRESH)
        # account_number -> time.monotonic() of the last query Kraken answered
        self._account_answered_at: dict[str, float] = {}
        # device_id -> charging sessions, oldest first
        self._charging_sessions = TimedCache(CHARGING_SESSION_REFRESH)
        # devices whose whole session history was read in this run
        self._sessions_backfilled: set[str] = set()
        # account_number -> raw bills, newest first
        self._bills = TimedCache(BILLS_REFRESH)
        # (account_number, bill id) -> PDF link, while Octopus keeps it valid
        self._bill_attachments = TimedCache(BILL_PDF_REUSE)
        # POD -> {startAt: day} of daily band consumption
        self._daily = TimedCache(READINGS_REFRESH)
        # (kind, key) -> time of the last successful fetch, for diagnostics
        self._fetched_at: dict[tuple[str, str], datetime] = {}
        # HTTP status of the last request that failed with a plain 4xx response
        self._last_http_error: int | None = None
        # time.monotonic() before which login() does not contact the API
        self._login_blocked_until = 0.0

    @property
    def _token(self):
        """Get the current token from the token manager."""
        return self._token_manager.token

    def _get_auth_headers(self):
        """Get headers with authorization token."""
        return {"Authorization": self._token} if self._token else {}

    def _get_graphql_client(self, *, use_auth: bool = True, additional_headers=None):
        """Return a GraphQL client configured with optional auth headers."""
        headers = self._get_auth_headers() if use_auth else {}
        if additional_headers:
            headers.update(additional_headers)
        return _GraphQLClient(
            endpoint=GRAPH_QL_ENDPOINT, headers=headers, session=self._session
        )

    async def _execute_graphql(
        self,
        query: str,
        variables: dict | None = None,
        *,
        require_auth: bool = True,
        retry_on_token_error: bool = True,
    ) -> dict | None:
        """Execute a GraphQL request with optional auth and retry handling."""
        if require_auth and not await self.ensure_token():
            _LOGGER.error("Cannot execute GraphQL query without a valid token")
            return None

        token_used = self._token
        client = self._get_graphql_client(use_auth=require_auth)
        response = None
        self._last_http_error = None
        for attempt in range(1, TRANSPORT_ATTEMPTS + 1):
            try:
                response = await client.execute_async(
                    query=query,
                    variables=variables or {},
                )
                break
            except aiohttp.ClientResponseError as exc:
                if _is_http_refusal(exc.status):
                    # A refusal (e.g. 403 from the load balancer) is not a
                    # network blip: retrying at once would only be refused again.
                    self._last_http_error = exc.status
                    _LOGGER.error("GraphQL request refused: HTTP %s", exc.status)
                    return None
                if attempt < TRANSPORT_ATTEMPTS:
                    await asyncio.sleep(TRANSPORT_RETRY_DELAY)
                    continue
                _LOGGER.error("GraphQL request failed: %s", exc)
                return None
            except (aiohttp.ClientError, TimeoutError) as exc:
                if attempt < TRANSPORT_ATTEMPTS:
                    # One quick retry absorbs transient DNS/network blips
                    # (issue #25) instead of failing the whole update cycle.
                    _LOGGER.debug(
                        "GraphQL transport error (%s); retrying in %ss",
                        exc,
                        TRANSPORT_RETRY_DELAY,
                    )
                    await asyncio.sleep(TRANSPORT_RETRY_DELAY)
                    continue
                _LOGGER.error("GraphQL request failed: %s", exc)
                return None
            except Exception as exc:  # noqa: BLE001 - API errors are reported as None
                _LOGGER.error("GraphQL request failed: %s", exc)
                return None

        if (
            require_auth
            and retry_on_token_error
            and isinstance(response, dict)
            and any(
                (error or {}).get("extensions", {}).get("errorCode") == "KT-CT-1124"
                for error in response.get("errors", [])
            )
        ):
            _LOGGER.warning(
                "Token expired during GraphQL request; refreshing and retrying"
            )
            # A request sent in parallel may already have renewed the token:
            # only an answer about the current token invalidates it.
            if self._token == token_used:
                self._token_manager.clear()
            if await self.login():
                return await self._execute_graphql(
                    query,
                    variables,
                    require_auth=require_auth,
                    retry_on_token_error=False,
                )
            return None

        return response

    async def _request_partial(
        self, query: str, variables: dict | None = None
    ) -> tuple[dict | None, list[dict]]:
        """Return the ``data`` and the ``errors`` of a request Kraken answered.

        For the readers that accept data that came with errors. Raises
        ``OctopusEnergyITConnectionError`` when there is no answer at all
        (network, refusal, no valid token).
        """
        if variables is None:
            response = await self._execute_graphql(query)
        else:
            response = await self._execute_graphql(query, variables=variables)
        if not isinstance(response, dict):
            raise OctopusEnergyITConnectionError("No answer from the Octopus API")
        return response.get("data"), response.get("errors") or []

    async def _request(self, query: str, variables: dict | None = None) -> dict:
        """Return the ``data`` of a request, or raise.

        ``OctopusEnergyITConnectionError`` when there is no answer or the
        answer has neither data nor errors, ``OctopusEnergyITRequestError``
        (with the Kraken code) when it carries errors. Each reader decides
        what it falls back to.
        """
        data, errors = await self._request_partial(query, variables)
        if errors:
            raise OctopusEnergyITRequestError.from_errors(errors)
        if not isinstance(data, dict):
            raise OctopusEnergyITConnectionError("Answer without data")
        return data

    async def _mutate(self, query: str, variables: dict, field: str) -> dict:
        """Return the object the mutation *field* answered with, or raise.

        Kraken answers a failed mutation with ``data: {field: null}`` and
        ``errors`` (since 2026-09), or with ``data: null``: both raise.
        """
        result = (await self._request(query, variables)).get(field)
        if not isinstance(result, dict):
            raise OctopusEnergyITRequestError(None, f"No result from {field}")
        return result

    @staticmethod
    def _mask_token_response(response: dict) -> dict:
        """Return a deep copy of *response* with the token value masked for logging."""
        safe = copy.deepcopy(response)
        token_container = (safe.get("data") or {}).get("obtainKrakenToken")
        if isinstance(token_container, dict):
            for key in ("token", "refreshToken"):
                if token_container.get(key):
                    token_container[key] = token_container[key][:8] + "..." + "*" * 12
        return safe

    async def _attempt_login(
        self,
        query: str,
        variables: dict,
        attempt: int,
        retries: int,
        delay: float,
    ) -> tuple[bool, bool, float]:
        """Execute one login attempt.

        Returns ``(success, abort, new_delay)`` where:
        - success: token was stored; caller should return True.
        - abort: unrecoverable error; caller should return False immediately.
        - new_delay: updated exponential-backoff delay for the next attempt.
        """
        _LOGGER.debug("Making login attempt %s of %s", attempt, retries)
        response = await self._execute_graphql(
            query=query,
            variables=variables,
            require_auth=False,
            retry_on_token_error=False,
        )

        if LOG_TOKEN_RESPONSES:
            _LOGGER.info(
                "Token response (partial): %s",
                json.dumps(self._mask_token_response(response), indent=2),
            )

        next_delay = min(delay * 2, LOGIN_MAX_DELAY)

        if not isinstance(response, dict):
            # No answer although the request was already sent twice: trying
            # again here would hold the login lock, and with it the setup and
            # every command, for minutes. The next update logs in again.
            _LOGGER.error("No answer to the login at attempt %s", attempt)
            return False, True, next_delay

        if "errors" in response:
            first_error = response["errors"][0]
            # Only the code is logged: Kraken writes the message, and it
            # answers a request that carried the email and the password.
            error_code = first_error.get("extensions", {}).get("errorCode")

            if error_code == "KT-CT-1138":  # Invalid credentials - no point retrying
                _LOGGER.error(
                    "Login failed with code %s (attempt %s/%s). Invalid credentials;"
                    " aborting.",
                    error_code,
                    attempt,
                    retries,
                )
                self.auth_failed = True
                return False, True, next_delay

            if error_code == "KT-CT-1199":
                # Kraken allows 3 logins a minute: more attempts now would
                # keep the limit up, and the login lock with it.
                _LOGGER.warning("Login rate limited by Octopus; trying again later")
                return False, True, next_delay
            _LOGGER.error(
                "Login failed with code %s (attempt %s of %s)",
                error_code,
                attempt,
                retries,
            )

            await asyncio.sleep(delay)
            return False, False, next_delay

        if isinstance(response.get("data"), dict) and (
            "obtainKrakenToken" in response["data"]
        ):
            if self._store_token_data(response["data"]["obtainKrakenToken"]):
                return True, False, next_delay
            _LOGGER.error(
                "No token in response despite success (attempt %s of %s)",
                attempt,
                retries,
            )
        else:
            _LOGGER.error(
                "Unexpected login response at attempt %s, with the fields %s",
                attempt,
                sorted(response),
            )

        await asyncio.sleep(delay)
        return False, False, next_delay

    def _store_token_data(self, token_data: dict | None) -> bool:
        """Store the access and refresh tokens of an obtainKrakenToken result."""
        if not isinstance(token_data, dict) or not token_data.get("token"):
            return False
        token = token_data["token"]
        payload = token_data.get("payload")
        if isinstance(payload, dict) and "exp" in payload:
            self._token_manager.set_token(token, payload["exp"])
        else:
            self._token_manager.set_token(token)
        if token_data.get("refreshToken"):
            self._token_manager.set_refresh_token(
                token_data["refreshToken"], token_data.get("refreshExpiresIn")
            )
        return True

    async def _refresh_access_token(self) -> bool | None:
        """Renew the access token with the refresh token (no password sent).

        False when there is no refresh token or it did not work, so that the
        password is used; None when Kraken limited the request rate: the
        token is kept and the password, which shares that limit, must wait.
        """
        refresh_token = self._token_manager.refresh_token
        if not refresh_token:
            return False
        response = await self._execute_graphql(
            REFRESH_TOKEN_MUTATION,
            variables={"refreshToken": refresh_token},
            require_auth=False,
            retry_on_token_error=False,
        )
        token_data = ((response or {}).get("data") or {}).get("obtainKrakenToken")
        if isinstance(response, dict) and not response.get("errors"):
            if self._store_token_data(token_data):
                _LOGGER.debug("Access token renewed with the refresh token")
                return True
        if response is None:
            # The request itself failed, so the refresh token was not judged:
            # keep it for the next attempt.
            return False
        if any(
            ((error or {}).get("extensions") or {}).get("errorCode") == "KT-CT-1199"
            for error in response.get("errors") or []
            if isinstance(error, dict)
        ):
            _LOGGER.debug("Token refresh rate limited; trying again later")
            return None
        _LOGGER.debug("Refresh token rejected; falling back to a password login")
        self._token_manager.clear_refresh_token()
        return False

    async def authenticate(self) -> None:
        """Log in, raising a typed error on failure.

        Raises ``OctopusEnergyITAuthError`` for rejected credentials and
        ``OctopusEnergyITConnectionError`` for anything else.
        """
        if await self.login():
            return
        if self.auth_failed:
            raise OctopusEnergyITAuthError("Invalid credentials")
        raise OctopusEnergyITConnectionError("Unable to reach the Octopus API")

    async def login(self) -> bool:
        """Obtain a new access token (refresh token first, then password)."""
        async with self._login_lock:
            if self._token_manager.is_valid:
                _LOGGER.debug("Token still valid after lock, skipping login")
                return True

            if time.monotonic() < self._login_blocked_until:
                _LOGGER.debug("Login refused by the API recently; not retrying yet")
                return False

            self._last_http_error = None
            refreshed = await self._refresh_access_token()
            if refreshed:
                self.auth_failed = False
                return True
            if self._refused_by_api():
                return False
            if refreshed is None:
                self._login_blocked_until = time.monotonic() + LOGIN_RETRY_WAIT
                return False

            self.auth_failed = False
            variables = {"email": self._email, "password": self._password}
            delay = float(LOGIN_INITIAL_DELAY)

            for attempt in range(1, LOGIN_RETRIES + 1):
                try:
                    success, abort, delay = await self._attempt_login(
                        LOGIN_MUTATION, variables, attempt, LOGIN_RETRIES, delay
                    )
                    if success:
                        return True
                    if self._refused_by_api():
                        return False
                    if abort:
                        if not self.auth_failed:
                            # No answer or a rate limit: the credentials
                            # were not judged.
                            self._login_blocked_until = (
                                time.monotonic() + LOGIN_RETRY_WAIT
                            )
                        return False
                except Exception as e:  # noqa: BLE001 - retried with backoff
                    _LOGGER.error("Error during login attempt %s: %s", attempt, e)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, LOGIN_MAX_DELAY)

            _LOGGER.error("All %s login attempts failed.", LOGIN_RETRIES)
            return False

    def _refused_by_api(self) -> bool:
        """Start the login cooldown if the last request got a plain HTTP 4xx."""
        if self._last_http_error is None:
            return False
        _LOGGER.error(
            "Octopus API refused the login (HTTP %s); next attempt in %s minutes",
            self._last_http_error,
            LOGIN_BLOCKED_COOLDOWN // 60,
        )
        self._login_blocked_until = time.monotonic() + LOGIN_BLOCKED_COOLDOWN
        return True

    async def ensure_token(self):
        """Ensure a valid token is available, refreshing if necessary."""
        if not self._token_manager.is_valid:
            _LOGGER.debug("Token invalid or expired, logging in again")
            return await self.login()
        return True

    async def fetch_accounts_with_initial_data(self) -> list[dict]:
        """Return the accounts of the login (an empty list if it has none).

        Raises ``OctopusEnergyITConnectionError`` when the request fails, so a
        failure is never mistaken for a login without accounts.
        """
        try:
            data, errors = await self._request_partial(ACCOUNT_DISCOVERY_QUERY)
        except OctopusEnergyITConnectionError:
            data, errors = None, []

        viewer = (data or {}).get("viewer")
        if not isinstance(viewer, dict):
            _LOGGER.error(
                "Could not fetch the accounts: %s", errors or type(data).__name__
            )
            raise OctopusEnergyITConnectionError("Unable to fetch the accounts")

        accounts = viewer.get("accounts") or []
        if not accounts:
            _LOGGER.error("No accounts found")
        return accounts

    async def fetch_account_bundle(self, account_number: str) -> dict | None:
        """Return the raw data ``process_api_data`` turns into account data.

        ``fetch_all_data`` plus the bills and the readings of the account's
        supply points, each from its own cache, and when each kind of data
        was last read. None when the account query failed.
        """
        bundle = await self.fetch_all_data(account_number)
        if not bundle:
            return None
        account = bundle["account"]
        property_id, electricity = first_supply_point(account, ELECTRICITY)
        pod = supply_point_id(electricity, ELECTRICITY)
        pdr = supply_point_id(first_supply_point(account, GAS)[1], GAS)
        if account:
            bundle["bills"] = await self.fetch_bills(account_number)
            if property_id and pod:
                measurements = await self.fetch_electricity_measurements(
                    property_id, pod, last=ELECTRICITY_READINGS_WINDOW
                )
                bundle["electricity_measurements"] = measurements
                bundle["electricity_daily"] = await self.fetch_electricity_daily(
                    property_id, pod
                )
            if pdr:
                bundle["gas_readings"] = await self.fetch_gas_meter_readings(
                    account_number, pdr, first=GAS_READINGS_WINDOW
                )
        bundle["fetched_at"] = {
            "account": self.last_fetched("account", account_number),
            "readings": self.last_fetched("readings", pod, pdr),
            "bills": self.last_fetched("bills", account_number),
            "charging_sessions": self.last_fetched("charging_sessions", account_number),
        }
        return bundle

    async def fetch_all_data(self, account_number: str) -> dict | None:
        """Return the account, its devices and their planned dispatches.

        ``{"account": ..., "devices": [...], "dispatches": {device id: [...]}}``.
        The account comes from the full query every ``ACCOUNT_REFRESH`` and
        from its cache in between, when only the devices are queried. When
        the query fails, the last known data is returned for
        ``ACCOUNT_OUTAGE_GRACE`` after the last answer, then None.
        """
        variables = {"accountNumber": account_number}
        cached_account = self._account_cache.last(account_number)
        devices_only = self._account_cache.fresh(account_number) is not None

        try:
            _LOGGER.debug(
                "Making API request to fetch_all_data for account %s (%s)",
                mask(account_number),
                "devices only" if devices_only else "full",
            )
            data, errors = await self._request_partial(
                DEVICES_QUERY if devices_only else COMPREHENSIVE_QUERY, variables
            )
            if LOG_API_RESPONSES:
                _LOGGER.info(
                    "API Response: %s",
                    json.dumps({"data": data, "errors": errors}, indent=2),
                )
            if data is None:
                # KT-CT-1124 (token expiry) is already retried inside
                # _execute_graphql: no need to handle it here again.
                _LOGGER.error("API returned critical errors with no data: %s", errors)
                return self._last_known(account_number)

            result = {"account": {}, "devices": [], "dispatches": {}}

            # Partial data is used as far as it goes.
            account_payload = None if devices_only else data.get("account")
            if devices_only or (not account_payload and cached_account):
                # Reuse the account of the last full query.
                result["account"] = cached_account
            elif account_payload:
                self.normalise_account_properties(account_payload)
                result["account"] = account_payload
                self._mark_fetched("account", account_number)
                self._account_cache.store(account_number, account_payload)
            else:
                _LOGGER.debug("No account payload returned in response")

            if data.get("devices") is None and self._devices_query_failed(errors):
                # The query failed (rate limit, backend error): that is not
                # "no smart devices". Keep the last known ones.
                _LOGGER.warning(
                    "Could not refresh the devices of account %s, keeping "
                    "the last known ones",
                    mask(account_number),
                )
                result["devices"] = self._last_devices.get(account_number, [])
            else:
                result["devices"] = self._remember_devices(
                    account_number, data.get("devices")
                )

            # Planned dispatches of every device, in parallel.
            device_ids = [d["id"] for d in result["devices"] if d.get("id")]
            if device_ids:
                # Kraken's limit is per user: the budget is shared by the
                # devices of every account of this login.
                min_interval = (
                    60
                    * sum(len(known) for known in self._last_devices.values())
                    / DISPATCH_REQUESTS_PER_MINUTE
                )
                dispatch_results = await asyncio.gather(
                    *[
                        self.fetch_flex_planned_dispatches(
                            device_id, min_interval=min_interval
                        )
                        for device_id in device_ids
                    ],
                    return_exceptions=True,
                )
                for device_id, dispatches in zip(
                    device_ids, dispatch_results, strict=True
                ):
                    if isinstance(dispatches, Exception):
                        _LOGGER.warning(
                            "Failed to fetch flex dispatches for device %s: %s",
                            device_id,
                            dispatches,
                        )
                    elif dispatches:
                        result["dispatches"][device_id] = dispatches

            await self._attach_charging_sessions(account_number, result["devices"])

            # Errors next to account data are logged, not fatal.
            if errors and result["account"]:
                no_device_errors = [
                    error
                    for error in errors
                    if (
                        error.get("path", [])
                        and error.get("path")[0] == "devices"
                        and error.get("extensions", {}).get("errorCode") == "KT-CT-4301"
                    )
                ]
                other_errors = [
                    error for error in errors if error not in no_device_errors
                ]

                if no_device_errors:
                    if account_number not in self._missing_device_logged_accounts:
                        self._missing_device_logged_accounts.add(account_number)
                        _LOGGER.info(
                            "No devices/dispatches for"
                            " account %s (expected without"
                            " smart devices): %s",
                            mask(account_number),
                            no_device_errors,
                        )
                    else:
                        _LOGGER.debug(
                            "Still no devices/dispatches for"
                            " account %s (expected without"
                            " smart devices)",
                            mask(account_number),
                        )

                if other_errors:
                    _LOGGER.error("API returned critical errors: %s", other_errors)

        except Exception as e:  # noqa: BLE001 - the coordinator treats None as a failed account
            _LOGGER.error("Error fetching all data: %s", e)
            return self._last_known(account_number)
        # Only an answer that was used counts: one that cannot be read must
        # not keep the last known data alive.
        self._account_answered_at[account_number] = time.monotonic()
        return result

    def _last_known(self, account_number: str) -> dict | None:
        """Return the last account, devices and dispatches after a failed query.

        None when nothing is known, when the last answer is older than
        ``ACCOUNT_OUTAGE_GRACE`` or when the credentials were rejected: the
        coordinator then reports the account as failed.
        """
        account = self._account_cache.last(account_number)
        answered_at = self._account_answered_at.get(account_number)
        if (
            not account
            or answered_at is None
            or self.auth_failed
            or time.monotonic() - answered_at > ACCOUNT_OUTAGE_GRACE
        ):
            return None
        _LOGGER.warning(
            "Could not refresh account %s, keeping its last known data",
            mask(account_number),
        )
        # The devices still carry the charging sessions attached to them.
        devices = self._last_devices.get(account_number, [])
        return {
            "account": account,
            "devices": devices,
            "dispatches": {
                device["id"]: self._last_dispatches[device["id"]]
                for device in devices
                if isinstance(device.get("id"), str)
                and self._last_dispatches.get(device["id"])
            },
        }

    def _remember_devices(self, account_number: str, answer: object) -> list[dict]:
        """Store and return the devices of a successful answer, up to ``MAX_DEVICES``.

        Every device costs requests at each update and leaves state behind:
        the list is cut, and the state of a device that no account names any
        more is dropped.
        """
        listed = answer if isinstance(answer, list) else []
        devices = [device for device in listed if isinstance(device, dict)]
        if len(devices) > MAX_DEVICES:
            _LOGGER.warning(
                "Account %s has %d smart devices: only the first %d are used",
                mask(account_number),
                len(devices),
                MAX_DEVICES,
            )
            devices = devices[:MAX_DEVICES]
        self._last_devices[account_number] = devices
        if not devices:
            # "No devices" for one answer: when they are back, their sessions
            # must not be read again from the first page.
            return devices
        known = {
            device["id"]
            for account_devices in self._last_devices.values()
            for device in account_devices
            if isinstance(device.get("id"), str)
        }
        for per_device in (self._last_dispatches, self._dispatches_requested_at):
            for device_id in [key for key in per_device if key not in known]:
                del per_device[device_id]
        self._charging_sessions.forget_all_but(known)
        self._sessions_backfilled &= known
        return devices

    async def _attach_charging_sessions(
        self, account_number: str, devices: list[dict]
    ) -> None:
        """Add ``chargingSessions`` and ``lastChargingSession`` to EVs and chargers."""
        targets = [
            device
            for device in devices
            if device.get("id")
            and device.get("deviceType") in ("ELECTRIC_VEHICLES", "CHARGE_POINTS")
        ]
        results = await asyncio.gather(
            *[
                self.fetch_charging_sessions(account_number, device["id"])
                for device in targets
            ],
            return_exceptions=True,
        )
        for device, sessions in zip(targets, results, strict=True):
            if isinstance(sessions, Exception):
                _LOGGER.warning(
                    "Failed to fetch charging sessions for device %s: %s",
                    device["id"],
                    sessions,
                )
                continue
            device["chargingSessions"] = sessions
            device["lastChargingSession"] = sessions[-1] if sessions else None

    @staticmethod
    def flatten_connection(connection):
        """Convert Relay-style connections to plain lists of nodes."""
        if isinstance(connection, dict):
            edges = connection.get("edges") or []
            return [edge.get("node") for edge in edges if edge and edge.get("node")]
        return connection if isinstance(connection, list) else []

    def normalise_account_properties(self, account_data):
        """Ensure property collections are usable within Home Assistant."""
        properties = account_data.get("properties") or []
        account_data["properties"] = properties

        for property_data in properties:
            for key in ("electricitySupplyPoints", "gasSupplyPoints"):
                supply_points = property_data.get(key) or []
                property_data[key] = supply_points

                for supply_point in supply_points:
                    agreements = supply_point.get("agreements")
                    supply_point["agreements"] = self.flatten_connection(agreements)

    async def change_device_suspension(self, device_id: str, action: str):
        """Change device suspension state."""
        payload = {"input": {"deviceId": device_id, "action": action}}
        _LOGGER.debug(
            "Executing change_device_suspension: device_id=%s, action=%s",
            device_id,
            action,
        )

        try:
            result = await self._mutate(
                DEVICE_SUSPENSION_MUTATION, payload, "updateDeviceSmartControl"
            )
        except OctopusEnergyITError as err:
            _LOGGER.error(
                "Could not change the suspension of device %s: %s (code: %s)",
                device_id,
                err,
                err.code,
            )
            return None
        return result.get("id")

    async def set_device_preferences(
        self,
        device_id: str,
        target_percentage: float,
        target_time: str,
        time_window: tuple[str, str] = DEFAULT_TIME_WINDOW,
    ) -> bool:
        """Set device charging preferences using the SmartFlex API."""
        if not await self.ensure_token():
            _LOGGER.error("Failed to ensure valid token for set_device_preferences")
            return False

        original_percentage = target_percentage
        target_percentage = max(10, min(100, round(target_percentage)))
        if target_percentage != original_percentage:
            _LOGGER.debug(
                "Adjusted target percentage from %s to %s to satisfy API constraints",
                original_percentage,
                target_percentage,
            )

        try:
            formatted_time = self.format_time_to_hh_mm(target_time)
            if not time_window[0] <= formatted_time <= time_window[1]:
                _LOGGER.error(
                    "Invalid target time: %s. Must be between %s and %s.",
                    formatted_time,
                    *time_window,
                )
                return False
        except ValueError as exc:
            _LOGGER.error("Time format validation error: %s", exc)
            return False

        days = [
            "MONDAY",
            "TUESDAY",
            "WEDNESDAY",
            "THURSDAY",
            "FRIDAY",
            "SATURDAY",
            "SUNDAY",
        ]
        schedules = [
            {"dayOfWeek": day, "time": formatted_time, "max": target_percentage}
            for day in days
        ]

        variables = {
            "input": {
                "deviceId": device_id,
                "mode": "CHARGE",
                "unit": "PERCENTAGE",
                "schedules": schedules,
            }
        }

        _LOGGER.debug(
            "Setting device preferences: device=%s, target=%s%%, time=%s",
            device_id,
            target_percentage,
            formatted_time,
        )

        try:
            await self._mutate(
                SET_DEVICE_PREFERENCES_MUTATION, variables, "setDevicePreferences"
            )
        except OctopusEnergyITError as err:
            _LOGGER.error(
                "Could not set the preferences of device %s: %s (code: %s)",
                device_id,
                err,
                err.code,
            )
            return False
        return True

    @staticmethod
    def _devices_query_failed(errors: list[dict]) -> bool:
        """Return True if *errors* carry an error on ``devices``.

        KT-CT-4301 is not a failure: it means the account has no smart device.
        """
        return any(
            (error or {}).get("path", [None])[0] == "devices"
            and ((error or {}).get("extensions") or {}).get("errorCode") != "KT-CT-4301"
            for error in errors
        )

    async def fetch_flex_planned_dispatches(
        self, device_id: str, *, min_interval: float = 0
    ):
        """Fetch planned dispatches for a SmartFlex device.

        Within *min_interval* seconds of the previous request the last known
        dispatches are returned without calling the API.
        """
        now = datetime.now(UTC).timestamp()
        last_request = self._dispatches_requested_at.get(device_id)
        if last_request is not None and now - last_request < min_interval:
            return self._last_dispatches.get(device_id)
        self._dispatches_requested_at[device_id] = now
        try:
            data = await self._request(
                FLEX_PLANNED_DISPATCHES_QUERY, {"deviceId": device_id}
            )
        except OctopusEnergyITError as err:
            # Kraken limits flexPlannedDispatches to 5 requests a minute: on a
            # rate limit (or any error) keep the last known plan instead of
            # reporting that no charge is planned.
            _LOGGER.warning(
                "Could not refresh planned dispatches for %s, keeping the last "
                "known ones: %s",
                device_id,
                err.errors or err,
            )
            return self._last_dispatches.get(device_id)

        planned = data.get("flexPlannedDispatches")
        dispatches = (planned if isinstance(planned, list) else [])[
            :MAX_PLANNED_DISPATCHES
        ]
        self._last_dispatches[device_id] = dispatches
        _LOGGER.debug(
            "Fetched %d flex planned dispatches for device %s",
            len(dispatches),
            device_id,
        )
        return dispatches

    async def update_boost_charge(
        self,
        device_id: str,
        action: str,
        *,
        target_percentage: int | None = None,
        end_time: datetime | None = None,
    ) -> str | None:
        """Trigger or cancel a boost charge for a device.

        *action* should be ``"BOOST"`` or ``"CANCEL"``. A boost can stop at
        *target_percentage* (state of charge) or at *end_time*.
        Returns the device id on success, ``None`` on failure.
        """
        boost_input: dict = {"deviceId": device_id, "action": action}
        if target_percentage is not None:
            boost_input["targetSocPercentage"] = int(target_percentage)
        if end_time is not None:
            boost_input["endTime"] = round_up_to_half_hour(end_time).isoformat()
        try:
            result = await self._mutate(
                BOOST_CHARGE_MUTATION, {"input": boost_input}, "updateBoostCharge"
            )
        except OctopusEnergyITRequestError as err:
            reasons = [
                reason
                for error in err.errors
                for reason in (error.get("extensions") or {}).get(
                    "boostChargeRefusalReasons"
                )
                or []
            ]
            messages = [
                error.get("message") or "Unknown error" for error in err.errors
            ] or [str(err)]
            _LOGGER.error(
                "Boost charge %s refused for %s: %s%s",
                action,
                device_id,
                "; ".join(messages),
                f" (reasons: {', '.join(map(str, reasons))})" if reasons else "",
            )
            return None
        except OctopusEnergyITConnectionError as err:
            _LOGGER.error("Boost charge %s not sent for %s: %s", action, device_id, err)
            return None
        return result.get("id")

    def _mark_fetched(self, kind: str, key: str) -> None:
        self._fetched_at[(kind, key)] = datetime.now(UTC)

    def last_fetched(self, kind: str, *keys: str | None) -> datetime | None:
        """Return the latest successful fetch of *kind* for any of *keys*.

        Kinds: ``account`` and ``bills`` (account number), ``readings`` (POD
        or PDR), ``charging_sessions`` (account number).
        """
        times = [
            self._fetched_at[(kind, key)]
            for key in keys
            if key and (kind, key) in self._fetched_at
        ]
        return max(times, default=None)

    def _store_readings(self, key: tuple, readings: list[dict] | None) -> list[dict]:
        """Cache the *readings* of a request; None is a request that failed.

        A supply without readings is a valid answer, asked again like any
        other. After a failure the readings already known are kept and the
        request is tried again after ``RETRY_AFTER_FAILURE``.
        """
        if readings is None:
            self._readings_cache.keep_for(key, RETRY_AFTER_FAILURE)
            return self._readings_cache.last(key) or []
        self._readings_cache.store(key, readings)
        if readings:
            self._mark_fetched("readings", key[2])
        return readings

    async def fetch_electricity_daily(self, property_id: str, pod: str) -> list[dict]:
        """Return the daily consumption per time band, oldest first.

        Cached ``READINGS_REFRESH``. The first successful call reads the whole
        history; later calls the last ``DAILY_RECENT_DAYS`` days, merged into
        it. Each day is ``{"start", "end", "total", "bands": {"F1": kWh, ...}}``.
        On an error the days already read are returned. A first history that
        could not be read whole gives no days at all, and is read again after
        ``RETRY_AFTER_FAILURE``: the statistics continue from the latest day
        they hold, so part of a history would leave the rest out for good.
        """
        # An empty answer is kept like any other, but the next one reads the
        # whole history again, not only the recent days.
        cached = self._daily.last(pod) or None
        if not self._daily.due(pod):
            return list((cached or {}).values())

        days = dict(cached) if cached else {}
        start_on = None
        if cached is not None:
            start_on = (
                datetime.now(UTC).date() - timedelta(days=DAILY_RECENT_DAYS)
            ).isoformat()
        after = None
        complete = False
        for _page in range(DAILY_MAX_PAGES if cached is None else 1):
            try:
                data = await self._request(
                    ELECTRICITY_DAILY_QUERY,
                    {
                        "propertyId": property_id,
                        "pod": pod,
                        "startOn": start_on,
                        "first": DAILY_PAGE,
                        "after": after,
                    },
                )
            except OctopusEnergyITError as err:
                _LOGGER.debug("No daily consumption for %s: %s", mask(pod), err)
                break
            connection = (data.get("property") or {}).get("measurements")
            if not isinstance(connection, dict):
                _LOGGER.debug("No daily consumption for %s", mask(pod))
                break
            for edge in connection.get("edges") or []:
                if day := self._daily_entry((edge or {}).get("node")):
                    days[day["start"]] = day
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage") or not page.get("endCursor"):
                complete = True
                break
            after = page["endCursor"]

        ordered = dict(sorted(days.items(), key=lambda item: _parse_day(item[0])))
        if complete or cached is not None:
            self._daily.store(pod, ordered)
            return list(ordered.values())
        # Nothing is stored, so the whole history is read again.
        self._daily.keep_for(pod, RETRY_AFTER_FAILURE)
        return []

    @staticmethod
    def _daily_entry(node: dict | None) -> dict | None:
        if not isinstance(node, dict) or not node.get("startAt"):
            return None
        try:
            total = float(node.get("value"))
            bands = {
                stat["label"]: float(stat["value"])
                for stat in (node.get("metaData") or {}).get("statistics") or []
                if stat
                and stat.get("label") in TIME_BANDS
                and stat.get("value") is not None
            }
        except (TypeError, ValueError):
            return None
        return {
            "start": node["startAt"],
            "end": node.get("endAt"),
            "total": total,
            "bands": bands,
        }

    async def fetch_gas_meter_readings(
        self,
        account_number: str,
        pdr: str,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        first: int | None = None,
        last: int | None = None,
    ) -> list[dict]:
        """Fetch gas meter readings for the specified PDR (cached for 30 minutes)."""
        key = ("gas", account_number, pdr, date_from, date_to, first, last)
        if not self._readings_cache.due(key):
            return self._readings_cache.last(key) or []
        return self._store_readings(
            key,
            await self._fetch_gas_meter_readings(
                account_number,
                pdr,
                date_from=date_from,
                date_to=date_to,
                first=first,
                last=last,
            ),
        )

    async def _fetch_gas_meter_readings(
        self,
        account_number: str,
        pdr: str,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        first: int | None = None,
        last: int | None = None,
    ) -> list[dict] | None:
        """Return the gas readings, newest first; None when the request failed."""
        variables = {
            "accountNumber": account_number,
            "pdr": pdr,
            "dateFrom": date_from,
            "dateTo": date_to,
            "first": first,
            "last": last,
        }

        _LOGGER.debug(
            "Fetching gas readings: account=%s,"
            " PDR=%s (first=%s, last=%s,"
            " from=%s, to=%s)",
            mask(account_number),
            mask(pdr),
            first,
            last,
            date_from,
            date_to,
        )

        try:
            data = await self._request(GAS_METER_READINGS_QUERY, variables)
        except OctopusEnergyITError as err:
            _LOGGER.error(
                "Could not read the gas meter readings of account %s, PDR %s: %s",
                mask(account_number),
                mask(pdr),
                err.errors or err,
            )
            return None

        readings_data = data.get("gasMeterReadings")
        if not isinstance(readings_data, dict):
            # Not "no readings", which is an empty list of edges.
            _LOGGER.debug(
                "No gas meter readings returned for account %s, PDR %s",
                mask(account_number),
                mask(pdr),
            )
            return None

        edges = readings_data.get("edges") or []
        readings: list[dict] = []
        for edge in edges:
            node = (edge or {}).get("node") or {}
            if not node:
                continue
            readings.append(
                {
                    "readingDate": node.get("readingDate"),
                    "readingType": node.get("readingType"),
                    "readingSource": node.get("readingSource"),
                    "value": to_float(node.get("consumptionValue")),
                    "unit": "m3",
                    "raw": node,
                }
            )

        if readings:
            latest = readings[0]
            _LOGGER.debug(
                "Fetched gas meter reading: %s on %s (type: %s, source: %s)",
                latest.get("value"),
                latest.get("readingDate"),
                latest.get("readingType"),
                latest.get("readingSource"),
            )

        return readings

    async def fetch_electricity_measurements(
        self,
        property_id: str,
        pod: str,
        *,
        start_on: str | None = None,
        end_on: str | None = None,
        first: int | None = None,
        last: int | None = None,
    ) -> list[dict]:
        """Fetch electricity measurements for the property/POD (cached for 30 minutes)."""
        key = ("electricity", property_id, pod, start_on, end_on, first, last)
        if not self._readings_cache.due(key):
            return self._readings_cache.last(key) or []
        return self._store_readings(
            key,
            await self._fetch_electricity_measurements(
                property_id,
                pod,
                start_on=start_on,
                end_on=end_on,
                first=first,
                last=last,
            ),
        )

    async def _fetch_electricity_measurements(
        self,
        property_id: str,
        pod: str,
        *,
        start_on: str | None = None,
        end_on: str | None = None,
        first: int | None = None,
        last: int | None = None,
    ) -> list[dict] | None:
        """Return the register readings; None when the request failed."""
        variables = {
            "propertyId": property_id,
            "pod": pod,
            "startOn": start_on,
            "endOn": end_on,
            "first": first,
            "last": last,
        }

        _LOGGER.debug(
            "Fetching electricity measurements:"
            " property=%s, POD=%s (first=%s,"
            " last=%s, start=%s, end=%s)",
            property_id,
            mask(pod),
            first,
            last,
            start_on,
            end_on,
        )

        try:
            data = await self._request(
                PROPERTY_ELECTRICITY_MEASUREMENTS_QUERY, variables
            )
        except OctopusEnergyITError as err:
            _LOGGER.error(
                "Could not read the electricity measurements of property %s: %s",
                property_id,
                err.errors or err,
            )
            return None

        measurements_data = (data.get("property") or {}).get("measurements")
        if not isinstance(measurements_data, dict):
            # Not "no readings", which is an empty list of edges.
            _LOGGER.debug("No electricity measurements returned for POD %s", mask(pod))
            return None
        edges = measurements_data.get("edges") or []

        measurements: list[dict] = []
        for edge in edges:
            node = (edge or {}).get("node") or {}
            if not node:
                continue
            unit = node.get("unit") or "kWh"
            if isinstance(unit, str) and unit.lower() == "kwh":
                unit = "kWh"

            filters = (node.get("metaData") or {}).get("utilityFilters") or {}
            measurements.append(
                {
                    "readAt": node.get("readAt"),
                    "value": to_float(node.get("value")),
                    "unit": unit,
                    "source": node.get("source"),
                    "registerId": filters.get("registerId"),
                    "readingQuality": filters.get("readingQuality"),
                    "supplyPointId": filters.get("marketSupplyPointId"),
                    "raw": node,
                }
            )

        if measurements:
            latest = measurements[-1] if last else measurements[0]
            _LOGGER.debug(
                "Fetched electricity measurement: %s %s at %s (source: %s)",
                latest.get("value"),
                latest.get("unit"),
                latest.get("readAt"),
                latest.get("source"),
            )
        else:
            _LOGGER.debug(
                "No electricity measurements found for property %s, POD %s",
                property_id,
                mask(pod),
            )

        return measurements

    async def fetch_charging_sessions(
        self, account_number: str, device_id: str
    ) -> list[dict]:
        """Return the charging sessions of a device, oldest first (cached 15 min).

        The first call for a device reads its whole history in pages; later
        calls only the latest ``CHARGING_SESSION_RECENT`` sessions. Each session
        is flattened by ``_flatten_charging_session``. On an error the cached
        sessions are returned and the request is tried again after
        ``RETRY_AFTER_FAILURE``.
        """
        if not self._charging_sessions.due(device_id):
            return self._charging_sessions.last(device_id) or []

        backfill = device_id not in self._sessions_backfilled
        nodes: list[dict] = []
        before = None
        for _page in range(CHARGING_SESSION_MAX_PAGES if backfill else 1):
            try:
                data = await self._request(
                    CHARGING_SESSIONS_QUERY,
                    {
                        "accountNumber": account_number,
                        "deviceId": device_id,
                        "last": CHARGING_SESSION_PAGE
                        if backfill
                        else CHARGING_SESSION_RECENT,
                        "before": before,
                    },
                )
            except OctopusEnergyITError as err:
                _LOGGER.debug("No charging sessions for device %s: %s", device_id, err)
                if not nodes:
                    self._charging_sessions.keep_for(device_id, RETRY_AFTER_FAILURE)
                    return self._charging_sessions.last(device_id) or []
                backfill = False  # keep what was read, retry the history later
                break
            page, has_previous = self._session_page(data)
            nodes = page + nodes
            if not (backfill and has_previous and page and page[0].get("start")):
                break
            before = page[0]["start"]

        if backfill:
            self._sessions_backfilled.add(device_id)
        sessions = [self._flatten_charging_session(node) for node in nodes]
        self._charging_sessions.store(device_id, sessions)
        self._mark_fetched("charging_sessions", account_number)
        return sessions

    @staticmethod
    def _session_page(data: dict) -> tuple[list[dict], bool]:
        """Return the session nodes of an answer and whether older ones exist."""
        for device in data.get("devices") or []:
            connection = (device or {}).get("chargingSessions") or {}
            edges = connection.get("edges") or []
            nodes = [edge["node"] for edge in edges if edge and edge.get("node")]
            if nodes:
                has_previous = bool(
                    (connection.get("pageInfo") or {}).get("hasPreviousPage")
                )
                return nodes, has_previous
        return [], False

    @classmethod
    def _flatten_charging_session(cls, node: dict) -> dict:
        energy = node.get("energyAdded") or {}
        cost = node.get("cost") or {}
        minor_units = cost.get("amountAsMinorUnits")
        return {
            "start": node.get("start"),
            "end": node.get("end"),
            "energy_kwh": to_float(energy.get("value")),
            "cost": int(minor_units) / 100 if minor_units is not None else None,
            "currency": (cost.get("currencyDetails") or {}).get("iso4217CurrencyCode"),
            "type": node.get("type"),
            "soc_change": to_float(node.get("stateOfChargeChange")),
            "soc_final": to_float(node.get("stateOfChargeFinal")),
        }

    async def fetch_bills(self, account_number: str) -> list[dict] | None:
        """Return every bill of an account, newest first (cached ``BILLS_REFRESH``).

        The whole history is read in pages each time: it is a few requests
        every few hours, and Octopus re-bills past months. On an error the
        cached bills are returned (None if there are none) and the request is
        retried after ``READINGS_REFRESH``, or ``RETRY_AFTER_FAILURE`` when no
        bill was read yet.
        """
        if not self._bills.due(account_number):
            return self._bills.last(account_number)

        bills: list[dict] = []
        after = None
        for _page in range(BILLS_MAX_PAGES):
            try:
                data, errors = await self._request_partial(
                    BILLS_QUERY,
                    {
                        "accountNumber": account_number,
                        "first": BILLS_PAGE,
                        "after": after,
                    },
                )
            except OctopusEnergyITConnectionError:
                data, errors = None, []
            connection = ((data or {}).get("account") or {}).get("bills")
            if not isinstance(connection, dict):
                _LOGGER.warning(
                    "Could not read the bills of account %s: %s",
                    mask(account_number),
                    errors or None,
                )
                # Keep the bills already read and try again sooner than a
                # whole BILLS_REFRESH; sooner still when there are none yet.
                known = self._bills.last(account_number)
                self._bills.keep_for(
                    account_number,
                    RETRY_AFTER_FAILURE if known is None else READINGS_REFRESH,
                )
                return known
            if errors:
                # A single malformed bill comes back as null with an error;
                # keep the others.
                _LOGGER.debug(
                    "Partial errors reading bills of %s: %s",
                    mask(account_number),
                    errors[:3],
                )
            bills.extend(
                edge["node"]
                for edge in connection.get("edges") or []
                if edge and edge.get("node")
            )
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage") or not page.get("endCursor"):
                break
            after = page["endCursor"]

        self._bills.store(account_number, bills)
        self._mark_fetched("bills", account_number)
        return bills

    async def fetch_bill_attachment(
        self, account_number: str, bill_id: str, bill_type: str | None = None
    ) -> dict | None:
        """Return the PDF of a bill: ``filename``, ``url`` and ``expires_at``.

        The URL is generated by Octopus at each request and stays valid for a
        short time (about an hour). Returns None when the bill has no PDF.

        The answer is reused for ``BILL_PDF_REUSE`` seconds: a link when it
        is valid for ``BILL_PDF_MIN_VALIDITY`` at least, and the absence of a
        PDF. The PDF view is reachable with a signed link alone and must not
        turn every request into a Kraken request. A URL that is not https is
        not passed on: the view redirects to it.
        """
        key = (account_number, bill_id)
        if (cached := self._bill_attachments.fresh(key)) is not None:
            return cached or None
        data, errors = await self._request_partial(
            BILL_ATTACHMENTS_QUERY,
            {
                "accountNumber": account_number,
                "billId": bill_id,
                "billType": bill_type or None,
            },
        )
        bill = ((data or {}).get("account") or {}).get("bill")
        if not bill and errors:
            raise OctopusEnergyITRequestError.from_errors(errors)
        for edge in ((bill or {}).get("attachments") or {}).get("edges") or []:
            node = (edge or {}).get("node") or {}
            if not node.get("temporaryUrl"):
                continue
            url = web_url(node["temporaryUrl"])
            if url is None:
                _LOGGER.warning(
                    "The PDF link of a bill of account %s is not an https address:"
                    " it is ignored",
                    mask(account_number),
                )
                continue
            attachment = {
                "filename": node.get("filename"),
                "url": url,
                "expires_at": node.get("temporaryUrlExpiresAt"),
            }
            expires = parse_utc(attachment["expires_at"])
            if expires is not None and expires - datetime.now(UTC) >= timedelta(
                seconds=BILL_PDF_MIN_VALIDITY
            ):
                self._bill_attachments.store(key, attachment)
            return attachment
        # An empty value stands for "no PDF": None is not a value of the cache.
        self._bill_attachments.store(key, {})
        return None

    async def submit_gas_self_reading(
        self, pdr: str, consumption_value: int, reading_date: date | None = None
    ) -> None:
        """Submit a gas meter self-reading (cubic metres) for *pdr*.

        Raises ``OctopusEnergyITRequestError`` when Kraken rejects the reading
        (for example ``KT-IT-6410`` invalid value, ``KT-IT-6411`` reading not
        needed) and ``OctopusEnergyITConnectionError`` when it cannot be sent.
        """
        reading: dict = {"pdr": pdr, "consumptionValue": int(consumption_value)}
        if reading_date is not None:
            reading["readingDate"] = reading_date.isoformat()
        data, errors = await self._request_partial(
            SUBMIT_GAS_SELF_READING_MUTATION, {"input": reading}
        )
        if errors:
            raise OctopusEnergyITRequestError.from_errors(errors)
        # An answer without the result is a reading Kraken did not take.
        result = (data or {}).get("submitGasSelfReading") or {}
        if not result.get("submitted"):
            raise OctopusEnergyITRequestError(None, "Gas reading not accepted")
        # The refresh that follows must read the new reading, not the cache.
        self._readings_cache.expire_all()

    async def fetch_rate_limit_info(self) -> dict | None:
        """Return the hourly points allowance of the logged-in user, if available."""
        try:
            data = await self._request(RATE_LIMIT_INFO_QUERY)
        except OctopusEnergyITError:
            return None
        info = data.get("rateLimitInfo") or {}
        result = dict(info.get("pointsAllowanceRateLimit") or {})
        result["field_limits"] = [
            edge["node"]
            for edge in (info.get("fieldSpecificRateLimits") or {}).get("edges") or []
            if edge and edge.get("node")
        ]
        return result

    @staticmethod
    def format_time_to_hh_mm(time_str: str | float) -> str:
        """Normalise user-provided time values to HH:MM format.

        Raises ``ValueError`` for values that are not a time of day.
        """
        if isinstance(time_str, bool) or not isinstance(time_str, (str, int, float)):
            msg = f"Unsupported time value type: {type(time_str).__name__}"
            raise ValueError(msg)  # noqa: TRY004 - ValueError is the documented contract

        if isinstance(time_str, (int, float)):
            if not 0 <= time_str <= 23:
                msg = "Numeric hour values must be between 0 and 23"
                raise ValueError(msg)
            return f"{int(time_str):02d}:00"

        stripped = time_str.strip()
        if stripped.isdigit() and len(stripped) <= 2:
            hour = int(stripped)
            if not 0 <= hour <= 23:
                msg = "Hour component must be between 0 and 23"
                raise ValueError(msg)
            return f"{hour:02d}:00"

        for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p"):
            try:
                parsed = datetime.strptime(stripped, fmt)
            except ValueError:
                continue
            return f"{parsed.hour:02d}:{parsed.minute:02d}"

        msg = f"Could not parse time: '{time_str}'. Use HH:MM format (e.g. '05:00')"
        raise ValueError(msg)
