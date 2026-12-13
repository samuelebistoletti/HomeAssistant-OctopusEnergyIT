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
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.util.dt import as_utc, parse_datetime
import jwt

from .const import (
    LOG_API_RESPONSES,
    LOG_TOKEN_RESPONSES,
    LOGIN_INITIAL_DELAY,
    LOGIN_MAX_DELAY,
    LOGIN_RETRIES,
    TOKEN_AUTO_REFRESH_INTERVAL,
    TOKEN_REFRESH_MARGIN,
)

_LOGGER = logging.getLogger(__name__)

GRAPH_QL_ENDPOINT = "https://api.oeit-kraken.energy/v1/graphql/"
GRAPHQL_REQUEST_TIMEOUT = 30  # seconds, per request
TRANSPORT_ATTEMPTS = 2  # one retry on network/DNS errors
TRANSPORT_RETRY_DELAY = 2  # seconds
# After the API refuses the login with a plain HTTP 4xx (not a GraphQL error),
# do not try to log in again for this long: retrying at every 30-second update
# only adds load while the block lasts.
LOGIN_BLOCKED_COOLDOWN = 5 * 60  # seconds
ELECTRICITY_LEDGER = "ELECTRICITY_LEDGER"

# Global token manager to prevent redundant token requests
# Comprehensive query that gets all data in one go
COMPREHENSIVE_QUERY = """
query ComprehensiveDataQuery($accountNumber: String!) {
  account(accountNumber: $accountNumber) {
    id
    ledgers {
      balanceDetails {
        amountAsMinorUnits
      }
      ledgerType
    }
    properties {
      id
      electricitySupplyPoints {
        id
        pod
        distributorPhoneNumber
        status
        enrolmentStatus
        enrolmentStartDate
        supplyStartDate
        cancellationReason
        isSmartMeter
        product {
          __typename
          ... on ElectricityProductType {
            code
            description
            displayName
            fullName
            termsAndConditionsUrl
            validTo
            params {
              productType
              annualStandingCharge
              consumptionCharge
              consumptionChargeF2
              consumptionChargeF3
            }
            prices {
              productType
              annualStandingCharge
              annualStandingChargeUnits
              consumptionCharge
              consumptionChargeF2
              consumptionChargeF3
              consumptionChargeUnits
            }
          }
        }
        agreements(first: 10) {
          edges {
            node {
              id
              validFrom
              validTo
              agreedAt
              terminatedAt
              isActive
              product {
                __typename
                ... on ElectricityProductType {
                  code
                  description
                  displayName
                  fullName
                  termsAndConditionsUrl
                  validTo
                  params {
                    productType
                    annualStandingCharge
                    consumptionCharge
                    consumptionChargeF2
                    consumptionChargeF3
                  }
                  prices {
                    productType
                    annualStandingCharge
                    annualStandingChargeUnits
                    consumptionCharge
                    consumptionChargeF2
                    consumptionChargeF3
                    consumptionChargeUnits
                  }
                }
              }
            }
          }
        }
      }
      gasSupplyPoints {
        id
        pdr
        status
        enrolmentStatus
        enrolmentStartDate
        supplyStartDate
        cancellationReason
        isSmartMeter
        product {
          __typename
          ... on GasProductType {
            code
            description
            displayName
            fullName
            termsAndConditionsUrl
            validTo
            params {
              productType
              annualStandingCharge
              consumptionCharge
            }
            prices {
              annualStandingCharge
              consumptionCharge
            }
          }
        }
        agreements(first: 10) {
          edges {
            node {
              id
              validFrom
              validTo
              agreedAt
              terminatedAt
              isActive
              product {
                __typename
                ... on GasProductType {
                  code
                  description
                  displayName
                  fullName
                  termsAndConditionsUrl
                  validTo
                  params {
                    productType
                    annualStandingCharge
                    consumptionCharge
                  }
                  prices {
                    annualStandingCharge
                    consumptionCharge
                  }
                }
              }
            }
          }
        }
      }
    }
  }
  devices(accountNumber: $accountNumber) {
    status {
      currentState
      isSuspended
    }
    preferences {
      mode
      schedules {
        dayOfWeek
        max
        min
        time
      }
      targetType
      unit
      gridExport
    }
    preferenceSetting {
      deviceType
      id
      mode
      scheduleSettings {
        id
        max
        min
        step
        timeFrom
        timeStep
        timeTo
      }
      unit
    }
    name
    integrationDeviceId
    id
    deviceType
    alerts {
      message
      publishedAt
    }
    capabilities {
      __typename
    }
    reAuthenticationState {
      isEligible
    }
    ... on SmartFlexVehicle {
      id
      name
      status {
        currentState
        isSuspended
      }
      make
      model
      vehicleBatterySize
      chargePointPowerOutput
    }
  }
}
"""

# Fast-cycle query: only the SmartFlex devices block of COMPREHENSIVE_QUERY.
DEVICES_QUERY = (
    "\nquery DevicesQuery($accountNumber: String!) {\n"
    + COMPREHENSIVE_QUERY[COMPREHENSIVE_QUERY.index("  devices(accountNumber") :]
)

# Two-speed polling: account, balances, tariffs and contracts change rarely,
# so the full query runs at most this often; the other polls only refresh the
# devices (status, preferences) and their planned dispatches.
ACCOUNT_REFRESH = 15 * 60  # seconds
# Kraken allows 5 flexPlannedDispatches requests a minute per user (shared
# with the Octopus app): stay at 4 a minute in total, whatever the devices.
DISPATCH_REQUESTS_PER_MINUTE = 4

# Query to get latest gas meter readings
GAS_METER_READINGS_QUERY = """
query GasMeterReadings(
  $accountNumber: String!
  $pdr: String!
  $dateFrom: Date
  $dateTo: Date
  $first: Int
  $last: Int
) {
  gasMeterReadings(
    accountNumber: $accountNumber
    pdr: $pdr
    dateFrom: $dateFrom
    dateTo: $dateTo
    first: $first
    last: $last
  ) {
    edges {
      node {
        readingDate
        readingType
        readingSource
        consumptionValue
      }
    }
  }
}
"""

# Query to get electricity measurements for a supply point
PROPERTY_ELECTRICITY_MEASUREMENTS_QUERY = """
query ElectricityMeasurements(
  $propertyId: ID!
  $pod: String!
  $startOn: Date
  $endOn: Date
  $first: Int
  $last: Int
) {
  property(id: $propertyId) {
    measurements(
      startOn: $startOn
      endOn: $endOn
      first: $first
      last: $last
      utilityFilters: [
        {
          electricityFilters: {
            marketSupplyPointId: $pod
            readingFrequencyType: POINT_IN_TIME
            readingDirection: CONSUMPTION
          }
        }
      ]
    ) {
      edges {
        node {
          value
          unit
          readAt
          source
          metaData {
            utilityFilters {
              ... on ElectricityFiltersOutput {
                registerId
                readingQuality
                marketSupplyPointId
              }
            }
          }
        }
      }
    }
  }
}
"""

# Daily electricity consumption split into the F1/F2/F3 time bands. Kraken
# Italy supports no finer interval (KT-CT-4710) and publishes a day about two
# days later. A page can hold the whole history; one year is read at a time.
ELECTRICITY_DAILY_QUERY = """
query ElectricityDaily(
  $propertyId: ID!
  $pod: String!
  $startOn: Date
  $first: Int
  $after: String
) {
  property(id: $propertyId) {
    measurements(
      startOn: $startOn
      first: $first
      after: $after
      utilityFilters: [
        {
          electricityFilters: {
            marketSupplyPointId: $pod
            readingFrequencyType: DAY_INTERVAL
            readingDirection: CONSUMPTION
          }
        }
      ]
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      edges {
        node {
          value
          ... on IntervalMeasurementType {
            startAt
            endAt
          }
          metaData {
            statistics {
              label
              value
            }
          }
        }
      }
    }
  }
}
"""
DAILY_PAGE = 366
DAILY_MAX_PAGES = 10
# After the history, each refresh reads only the latest days: a day can be
# published late or corrected.
DAILY_RECENT_DAYS = 14
TIME_BANDS = ("F1", "F2", "F3")


# Query to get vehicle device details with preference settings
VEHICLE_DETAILS_QUERY = """
query Vehicle($accountNumber: String = "") {
  devices(accountNumber: $accountNumber) {
    deviceType
    id
    integrationDeviceId
    name
    preferenceSetting {
      deviceType
      id
      mode
      scheduleSettings {
        id
        max
        min
        step
        timeFrom
        timeStep
        timeTo
      }
      unit
    }
    preferences {
      gridExport
      mode
      targetType
      unit
    }
  }
}
"""

# Simple account discovery query
ACCOUNT_DISCOVERY_QUERY = """
query {
  viewer {
    accounts {
      number
    }
  }
}
"""


SET_DEVICE_PREFERENCES_MUTATION = """
mutation SetDevicePreferences($input: SmartFlexDevicePreferencesInput!) {
  setDevicePreferences(input: $input) {
    id
  }
}
"""

DEVICE_SUSPENSION_MUTATION = """
mutation UpdateDeviceSmartControl($input: SmartControlInput!) {
  updateDeviceSmartControl(input: $input) {
    id
  }
}
"""

FLEX_PLANNED_DISPATCHES_QUERY = """
query FlexPlannedDispatches($deviceId: String!) {
  flexPlannedDispatches(deviceId: $deviceId) {
    end
    energyAddedKwh
    start
    type
  }
}
"""

BOOST_CHARGE_MUTATION = """
mutation updateBoostCharge($input: UpdateBoostChargeInput!) {
  updateBoostCharge(input: $input) {
    id
  }
}
"""


LOGIN_MUTATION = """
mutation krakenTokenAuthentication($email: String!, $password: String!) {
  obtainKrakenToken(input: { email: $email, password: $password }) {
    token
    payload
    refreshToken
    refreshExpiresIn
  }
}
"""

REFRESH_TOKEN_MUTATION = """
mutation krakenTokenRefresh($refreshToken: String!) {
  obtainKrakenToken(input: { refreshToken: $refreshToken }) {
    token
    payload
    refreshToken
    refreshExpiresIn
  }
}
"""


CHARGING_SESSION_FIELDS = """
chargingSessions(last: $last, before: $before) {
  pageInfo {
    hasPreviousPage
  }
  edges {
    node {
      start
      end
      stateOfChargeChange
      stateOfChargeFinal
      energyAdded {
        value
        unit
      }
      cost {
        amountAsMinorUnits
        currencyDetails {
          iso4217CurrencyCode
        }
      }
      ... on SmartFlexChargingSession {
        type
      }
    }
  }
}
"""

CHARGING_SESSIONS_QUERY = f"""
query ChargingSessions(
  $accountNumber: String!, $deviceId: String!, $last: Int!, $before: DateTime
) {{
  devices(accountNumber: $accountNumber, deviceId: $deviceId) {{
    id
    ... on SmartFlexChargePoint {{
      {CHARGING_SESSION_FIELDS}
    }}
    ... on SmartFlexVehicle {{
      {CHARGING_SESSION_FIELDS}
    }}
  }}
}}
"""

# Meter readings change about once a day: refresh them at most this often.
READINGS_REFRESH = 30 * 60  # seconds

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

SUBMIT_GAS_SELF_READING_MUTATION = """
mutation SubmitGasSelfReading($input: SubmitGasSelfReadingInput!) {
  submitGasSelfReading(input: $input) {
    submitted
  }
}
"""

RATE_LIMIT_INFO_QUERY = """
query RateLimitInfo {
  rateLimitInfo {
    pointsAllowanceRateLimit {
      limit
      remainingPoints
      usedPoints
      ttl
      isBlocked
    }
    fieldSpecificRateLimits(first: 50) {
      edges {
        node {
          field
          rate
          ttl
          isBlocked
        }
      }
    }
  }
}
"""


# Bills of an account, newest first. Italian bills are PeriodBasedDocumentType
# (one per supply and month); the other types are read for older accounts.
# ``openingBalance``/``closingBalance`` are left out on purpose: on some
# period-based documents they fail with KT-CT-7899, which nulls the whole bill.
BILL_TRANSACTION_FIELDS = """
__typename
postedDate
title
reasonCode
amounts { net tax gross }
... on BillCharge {
  consumption { startDate endDate quantity unit usageCost supplyCharge }
}
"""

BILLS_QUERY = f"""
query Bills($accountNumber: String!, $first: Int!, $after: String) {{
  account(accountNumber: $accountNumber) {{
    bills(
      first: $first
      after: $after
      orderBy: ISSUED_DATE_DESC
      includeBillsWithoutPDF: true
      includeHistoricStatements: true
      includeInvoices: true
    ) {{
      pageInfo {{ hasNextPage endCursor }}
      edges {{
        node {{
          __typename
          id
          billType
          fromDate
          toDate
          issuedDate
          attachments {{ edges {{ node {{ filename }} }} }}
          ... on PeriodBasedDocumentType {{
            identifier
            isAnnulled
            totalCharges {{ grossTotal taxTotal }}
            totalCredits {{ grossTotal }}
            documentDebtPosition {{ dueDate expectedAmount remainingAmount }}
            transactions(first: 50) {{
              edges {{ node {{ {BILL_TRANSACTION_FIELDS} }} }}
            }}
          }}
          ... on StatementType {{
            paymentDueDate
            totalCharges {{ grossTotal taxTotal }}
            totalCredits {{ grossTotal }}
          }}
          ... on InvoiceType {{
            invoiceIdentifier: identifier
            isAnnulled
            totalCharges {{ grossTotal taxTotal }}
            totalCredits {{ grossTotal }}
          }}
        }}
      }}
    }}
  }}
}}
"""

BILL_ATTACHMENTS_QUERY = """
query BillAttachments($accountNumber: String!, $billId: ID!, $billType: BillTypeEnum) {
  account(accountNumber: $accountNumber) {
    bill(id: $billId, billType: $billType) {
      id
      attachments {
        edges {
          node {
            filename
            temporaryUrl
            temporaryUrlExpiresAt
          }
        }
      }
    }
  }
}
"""

# Bills are monthly: read them again at most this often.
BILLS_REFRESH = 6 * 60 * 60  # seconds
BILLS_PAGE = 20
BILLS_MAX_PAGES = 10


def round_up_to_half_hour(moment: datetime) -> datetime:
    """Round *moment* up to the next :00 or :30 (Kraken rejects other boost end times)."""
    aligned = moment.replace(second=0, microsecond=0)
    if aligned.minute % 30 or aligned != moment:
        aligned += timedelta(minutes=30 - aligned.minute % 30)
    return aligned


def mutation_result(response: dict, field: str) -> dict | None:
    """Return the object a successful mutation answered with, else ``None``.

    Kraken answers a failed mutation with ``data: {field: null}`` and
    ``errors`` (since 2026-09), or with ``data: null``: both mean failure.
    """
    if response.get("errors"):
        return None
    result = (response.get("data") or {}).get(field)
    return result if isinstance(result, dict) else None


def _parse_day(value: str) -> datetime:
    parsed = as_utc(parse_datetime(value)) if value else None
    return parsed or datetime.min.replace(tzinfo=UTC)


class OctopusEnergyITError(Exception):
    """Base error of the Octopus Energy Italy API client."""


class OctopusEnergyITAuthError(OctopusEnergyITError):
    """The API rejected the credentials."""


class OctopusEnergyITConnectionError(OctopusEnergyITError):
    """The API could not be reached or answered unexpectedly."""


class OctopusEnergyITRequestError(OctopusEnergyITError):
    """The API rejected a request; ``code`` holds the Kraken error code."""

    def __init__(self, code: str | None, message: str) -> None:
        """Store the Kraken error *code* next to the message."""
        super().__init__(message)
        self.code = code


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
        token = getattr(self, "_refresh_token", None)
        expiry = getattr(self, "_refresh_expiry", None)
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
        ) as response:
            if response.status != 200:
                # GraphQL servers may answer 4xx with a JSON "errors" payload:
                # hand it to the caller; anything else is a transport error.
                try:
                    payload = await response.json(content_type=None)
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and "errors" in payload:
                    return payload
                response.raise_for_status()
            return await response.json(content_type=None)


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
        # cache key -> (fetched_at timestamp, readings); readings change daily
        self._readings_cache: dict[tuple, tuple[float, list[dict]]] = {}
        # device_id -> last planned dispatches fetched successfully
        self._last_dispatches: dict[str, list[dict]] = {}
        # device_id -> when its planned dispatches were last requested
        self._dispatches_requested_at: dict[str, float] = {}
        # account_number -> (fetched_at, {"account", "products", "gas_products"})
        self._account_cache: dict[str, tuple[float, dict]] = {}
        # device_id -> (fetched_at timestamp, charging sessions, oldest first)
        self._charging_sessions: dict[str, tuple[float, list[dict]]] = {}
        # devices whose whole session history was read in this run
        self._sessions_backfilled: set[str] = set()
        # account_number -> (fetched_at timestamp, raw bills, newest first)
        self._bills: dict[str, tuple[float, list[dict]]] = {}
        # POD -> (fetched_at timestamp, {startAt: day}) of daily band consumption
        self._daily: dict[str, tuple[float, dict[str, dict]]] = {}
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
            _LOGGER.error(
                "Unexpected login response type at attempt %s: %s", attempt, response
            )
            await asyncio.sleep(delay)
            return False, False, next_delay

        if "errors" in response:
            first_error = response["errors"][0]
            error_code = first_error.get("extensions", {}).get("errorCode")
            error_message = first_error.get("message", "Unknown error")

            if error_code == "KT-CT-1138":  # Invalid credentials - no point retrying
                _LOGGER.error(
                    "Login failed: %s (attempt %s/%s). Invalid credentials; aborting.",
                    error_message,
                    attempt,
                    retries,
                )
                self.auth_failed = True
                return False, True, next_delay

            if error_code == "KT-CT-1199":  # Rate limit
                _LOGGER.warning(
                    "Rate limit hit. Retrying in %ss... (attempt %s of %s)",
                    delay,
                    attempt,
                    retries,
                )
            else:
                _LOGGER.error(
                    "Login failed: %s (attempt %s of %s)",
                    error_message,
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
                "Unexpected API response format at attempt %s: %s", attempt, response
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

    async def _refresh_access_token(self) -> bool:
        """Renew the access token with the refresh token (no password sent)."""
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
            if await self._refresh_access_token():
                self.auth_failed = False
                return True
            if self._refused_by_api():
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
                    if abort or self._refused_by_api():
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

    # Consolidated query to get both accounts list and initial data in one API call

    async def fetch_accounts_with_initial_data(self):
        """Fetch accounts and initial data in a single API call."""
        response = await self._execute_graphql(ACCOUNT_DISCOVERY_QUERY)

        if not isinstance(response, dict):
            _LOGGER.error("Unexpected API response structure: %s", response)
            return None

        if "data" in response and "viewer" in response["data"]:
            accounts = response["data"]["viewer"].get("accounts") or []
            if not accounts:
                _LOGGER.error("No accounts found")
                return None
            return accounts

        errors = response.get("errors") if isinstance(response, dict) else None
        if errors:
            _LOGGER.error("GraphQL errors fetching accounts: %s", errors)
        return None

    async def accounts(self):
        """Fetch account numbers."""
        accounts = await self.fetch_accounts_with_initial_data()
        if not accounts:
            _LOGGER.error("Failed to fetch accounts")
            raise ConfigEntryNotReady("Failed to fetch accounts")

        return [account["number"] for account in accounts]

    async def fetch_accounts(self):
        """Fetch accounts data."""
        return await self.fetch_accounts_with_initial_data()

    # Comprehensive data fetch in a single query
    async def fetch_all_data(self, account_number: str):
        """Fetch all data for an account including devices, dispatches and account details.

        This comprehensive query consolidates multiple separate queries into one
        to minimize API calls and improve performance.
        """
        variables = {"accountNumber": account_number}
        now = datetime.now(UTC).timestamp()
        cached_account = self._account_cache.get(account_number)
        devices_only = (
            cached_account is not None and now - cached_account[0] < ACCOUNT_REFRESH
        )

        try:
            _LOGGER.debug(
                "Making API request to fetch_all_data for account %s (%s)",
                account_number,
                "devices only" if devices_only else "full",
            )
            response = await self._execute_graphql(
                DEVICES_QUERY if devices_only else COMPREHENSIVE_QUERY,
                variables=variables,
            )

            if response is None:
                _LOGGER.error("API returned None response")
                return None

            if LOG_API_RESPONSES:
                _LOGGER.info("API Response: %s", json.dumps(response, indent=2))
            else:
                _LOGGER.debug(
                    "API request completed. Set LOG_API_RESPONSES=True for details"
                )

            # Initialize the result structure - note that 'products' is an empty list
            # since we removed that field from the query
            result = {
                "account": {},
                "products": [],  # This will stay empty as we removed the property field
                "completedDispatches": [],
                "devices": [],
                "plannedDispatches": [],
                "gas_products": [],
            }

            # Process the GraphQL response, tolerate partial data when possible
            if "data" in response:
                data = response["data"]

                account_payload = None if devices_only else data.get("account")
                if devices_only or (not account_payload and cached_account):
                    # Reuse the account part of the last full query.
                    result.update(cached_account[1])
                elif account_payload:
                    self.normalise_account_properties(account_payload)
                    result["account"] = account_payload

                    electricity_products = self.extract_electricity_products(
                        account_payload
                    )
                    if electricity_products:
                        result["products"] = electricity_products
                        _LOGGER.debug(
                            "Extracted %d electricity products from account data",
                            len(electricity_products),
                        )
                    gas_products = self.extract_gas_products(account_payload)
                    if gas_products:
                        result["gas_products"] = gas_products
                        _LOGGER.debug(
                            "Extracted %d gas products from account data",
                            len(gas_products),
                        )
                    self._mark_fetched("account", account_number)
                    self._account_cache[account_number] = (
                        now,
                        {
                            "account": result["account"],
                            "products": result["products"],
                            "gas_products": result["gas_products"],
                        },
                    )
                else:
                    _LOGGER.debug("No account payload returned in response")

                result["devices"] = data.get("devices") or []
                result["completedDispatches"] = data.get("completedDispatches") or []

                # Fetch flex planned dispatches for all devices in parallel
                result["plannedDispatches"] = []
                if result["devices"]:
                    device_entries = [
                        (d.get("id"), d.get("name", "Unknown"))
                        for d in result["devices"]
                        if d.get("id")
                    ]
                    _LOGGER.debug(
                        "Fetching flex planned dispatches for %d devices",
                        len(device_entries),
                    )
                    dispatch_results = await asyncio.gather(
                        *[
                            self.fetch_flex_planned_dispatches(
                                did,
                                min_interval=60
                                * len(device_entries)
                                / DISPATCH_REQUESTS_PER_MINUTE,
                            )
                            for did, _ in device_entries
                        ],
                        return_exceptions=True,
                    )
                    for (device_id, device_name), flex_dispatches in zip(
                        device_entries, dispatch_results, strict=True
                    ):
                        if isinstance(flex_dispatches, Exception):
                            _LOGGER.warning(
                                "Failed to fetch flex dispatches for device %s: %s",
                                device_id,
                                flex_dispatches,
                            )
                            continue
                        if not flex_dispatches:
                            continue
                        for dispatch in flex_dispatches:
                            result["plannedDispatches"].append(
                                {
                                    "start": dispatch.get("start"),
                                    "startDt": dispatch.get("start"),
                                    "end": dispatch.get("end"),
                                    "endDt": dispatch.get("end"),
                                    "deltaKwh": dispatch.get("energyAddedKwh"),
                                    "delta": dispatch.get("energyAddedKwh"),
                                    "type": dispatch.get("type", "UNKNOWN"),
                                    "meta": {
                                        "source": "flex_api",
                                        "type": dispatch.get("type", "UNKNOWN"),
                                        "deviceId": device_id,
                                    },
                                }
                            )
                        _LOGGER.debug(
                            "Added %d flex dispatches from device %s (%s)",
                            len(flex_dispatches),
                            device_id,
                            device_name,
                        )
                else:
                    _LOGGER.debug(
                        "No devices found, skipping flex planned dispatches fetch"
                    )

                await self._attach_charging_sessions(account_number, result["devices"])

                # Log errors but don't fail if we got account data
                if "errors" in response and result["account"]:
                    # Filter errors about missing devices/dispatches
                    non_critical_errors = [
                        error
                        for error in response["errors"]
                        if (
                            error.get("path", [])
                            and error.get("path")[0]
                            in ["completedDispatches", "devices"]
                            and error.get("extensions", {}).get("errorCode")
                            == "KT-CT-4301"
                        )
                    ]

                    # Handle other errors that might affect the account data
                    other_errors = [
                        error
                        for error in response["errors"]
                        if error not in non_critical_errors
                    ]

                    if non_critical_errors:
                        if account_number not in self._missing_device_logged_accounts:
                            self._missing_device_logged_accounts.add(account_number)
                            _LOGGER.info(
                                "No devices/dispatches for"
                                " account %s (expected without"
                                " smart devices): %s",
                                account_number,
                                non_critical_errors,
                            )
                        else:
                            _LOGGER.debug(
                                "Still no devices/dispatches for"
                                " account %s (expected without"
                                " smart devices)",
                                account_number,
                            )

                    if other_errors:
                        _LOGGER.error("API returned critical errors: %s", other_errors)

                return result
            if "errors" in response:
                # Handle critical errors that prevent any data from being returned
                # Note: KT-CT-1124 (token expiry) is already retried inside
                # _execute_graphql — no need to handle it here again.
                _LOGGER.error(
                    "API returned critical errors with no data: %s",
                    response.get("errors"),
                )
                return None
        except Exception as e:  # noqa: BLE001 - the coordinator treats None as a failed account
            _LOGGER.error("Error fetching all data: %s", e)
            return None

        _LOGGER.error("API response contains neither data nor errors")
        return None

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

    @staticmethod
    def to_float_or_none(value):
        """Best-effort conversion of API decimal values to floats."""
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        try:
            return float(str(value))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def format_cents_from_eur(amount):
        """Convert an amount in EUR/kWh to a string of cents for legacy consumers."""
        if amount is None:
            return "0"
        try:
            cents = float(amount) * 100.0
        except (TypeError, ValueError):
            return "0"
        return f"{cents:.6f}".rstrip("0").rstrip(".") or "0"

    def build_electricity_product_entry(self, supply_point, agreement):
        """Create a simplified product descriptor for electricity tariffs."""
        product = {}
        valid_from = None
        valid_to = None
        agreement_id = None

        if agreement:
            product = agreement.get("product") or {}
            valid_from = agreement.get("validFrom")
            valid_to = agreement.get("validTo")
            agreement_id = agreement.get("id")
        else:
            product = supply_point.get("product") or {}

        if not product:
            return None

        params = product.get("params") or {}
        prices = product.get("prices") or {}

        def pick_value(key):
            if prices.get(key) is not None:
                return prices.get(key)
            if params.get(key) is not None:
                return params.get(key)
            return None

        base_rate = self.to_float_or_none(pick_value("consumptionCharge"))
        f2_rate = self.to_float_or_none(pick_value("consumptionChargeF2"))
        f3_rate = self.to_float_or_none(pick_value("consumptionChargeF3"))
        annual_charge = self.to_float_or_none(pick_value("annualStandingCharge"))
        units = pick_value("consumptionChargeUnits")
        annual_units = pick_value("annualStandingChargeUnits")

        product_type = params.get("productType") or prices.get("productType") or ""
        normalised_type = product_type.lower() if isinstance(product_type, str) else ""
        is_time_of_use = any(
            rate is not None for rate in (f2_rate, f3_rate)
        ) or normalised_type in {
            "time_of_use",
            "timeofuse",
            "tou",
        }

        entry = {
            "code": product.get("code"),
            "description": product.get("description"),
            "name": product.get("fullName") or product.get("displayName"),
            "displayName": product.get("displayName"),
            "validFrom": valid_from,
            "validTo": valid_to,
            "agreementId": agreement_id,
            "productType": product_type,
            "isTimeOfUse": is_time_of_use,
            "type": "TimeOfUse" if is_time_of_use else "Simple",
            "timeslots": [],
            "termsAndConditionsUrl": product.get("termsAndConditionsUrl"),
            "pricing": {
                "base": base_rate,
                "f2": f2_rate,
                "f3": f3_rate,
                "units": units,
                "annualStandingCharge": annual_charge,
                "annualStandingChargeUnits": annual_units,
            },
            "params": params,
            "rawPrices": prices,
            "supplyPoint": {
                "id": supply_point.get("id"),
                "pod": supply_point.get("pod"),
                "status": supply_point.get("status"),
                "enrolmentStatus": supply_point.get("enrolmentStatus"),
                "enrolmentStartDate": supply_point.get("enrolmentStartDate"),
                "supplyStartDate": supply_point.get("supplyStartDate"),
                "isSmartMeter": supply_point.get("isSmartMeter"),
                "cancellationReason": supply_point.get("cancellationReason"),
            },
            "unitRateForecast": [],
        }

        entry["grossRate"] = self.format_cents_from_eur(base_rate)

        return entry

    def build_gas_product_entry(self, supply_point, agreement):
        """Create a simplified product descriptor for gas tariffs."""
        product = {}
        valid_from = None
        valid_to = None
        agreement_id = None

        if agreement:
            product = agreement.get("product") or {}
            valid_from = agreement.get("validFrom")
            valid_to = agreement.get("validTo")
            agreement_id = agreement.get("id")
        else:
            product = supply_point.get("product") or {}

        if not product:
            return None

        params = product.get("params") or {}
        prices = product.get("prices") or {}

        def pick_value(key):
            if prices.get(key) is not None:
                return prices.get(key)
            if params.get(key) is not None:
                return params.get(key)
            return None

        base_rate = self.to_float_or_none(pick_value("consumptionCharge"))
        annual_charge = self.to_float_or_none(pick_value("annualStandingCharge"))

        entry = {
            "code": product.get("code"),
            "description": product.get("description"),
            "name": product.get("fullName") or product.get("displayName"),
            "displayName": product.get("displayName"),
            "validFrom": valid_from,
            "validTo": valid_to,
            "agreementId": agreement_id,
            "termsAndConditionsUrl": product.get("termsAndConditionsUrl"),
            "pricing": {
                "base": base_rate,
                "units": params.get("consumptionChargeUnits"),
                "annualStandingCharge": annual_charge,
            },
            "params": params,
            "rawPrices": prices,
            "supplyPoint": {
                "id": supply_point.get("id"),
                "pdr": supply_point.get("pdr"),
                "status": supply_point.get("status"),
                "enrolmentStatus": supply_point.get("enrolmentStatus"),
                "enrolmentStartDate": supply_point.get("enrolmentStartDate"),
                "supplyStartDate": supply_point.get("supplyStartDate"),
                "isSmartMeter": supply_point.get("isSmartMeter"),
                "cancellationReason": supply_point.get("cancellationReason"),
            },
        }

        entry["grossRate"] = self.format_cents_from_eur(base_rate)

        return entry

    def extract_gas_products(self, account_data):
        """Collect gas products from the account payload."""
        products = []
        seen_keys = set()

        for property_data in account_data.get("properties") or []:
            for supply_point in property_data.get("gasSupplyPoints") or []:
                agreements = supply_point.get("agreements") or []

                if agreements:
                    for agreement in agreements:
                        entry = self.build_gas_product_entry(supply_point, agreement)
                        if entry:
                            key = (
                                entry.get("code"),
                                entry.get("validFrom"),
                                entry.get("validTo"),
                                entry.get("agreementId"),
                                entry.get("supplyPoint", {}).get("id"),
                            )
                            if key not in seen_keys:
                                seen_keys.add(key)
                                products.append(entry)
                else:
                    entry = self.build_gas_product_entry(supply_point, None)
                    if entry:
                        key = (
                            entry.get("code"),
                            entry.get("validFrom"),
                            entry.get("validTo"),
                            entry.get("agreementId"),
                            entry.get("supplyPoint", {}).get("id"),
                        )
                        if key not in seen_keys:
                            seen_keys.add(key)
                            products.append(entry)

        return products

    def extract_electricity_products(self, account_data):
        """Collect electricity products from the account payload."""
        products = []
        seen_keys = set()

        for property_data in account_data.get("properties") or []:
            for supply_point in property_data.get("electricitySupplyPoints") or []:
                agreements = supply_point.get("agreements") or []

                if agreements:
                    for agreement in agreements:
                        entry = self.build_electricity_product_entry(
                            supply_point, agreement
                        )
                        if entry:
                            key = (
                                entry.get("code"),
                                entry.get("validFrom"),
                                entry.get("validTo"),
                                entry.get("agreementId"),
                                entry.get("supplyPoint", {}).get("id"),
                            )
                            if key not in seen_keys:
                                seen_keys.add(key)
                                products.append(entry)
                else:
                    entry = self.build_electricity_product_entry(supply_point, None)
                    if entry:
                        key = (
                            entry.get("code"),
                            entry.get("validFrom"),
                            entry.get("validTo"),
                            entry.get("agreementId"),
                            entry.get("supplyPoint", {}).get("id"),
                        )
                        if key not in seen_keys:
                            seen_keys.add(key)
                            products.append(entry)

        return products

    async def change_device_suspension(self, device_id: str, action: str):
        """Change device suspension state."""
        payload = {"input": {"deviceId": device_id, "action": action}}
        _LOGGER.debug(
            "Executing change_device_suspension: device_id=%s, action=%s",
            device_id,
            action,
        )

        response = await self._execute_graphql(
            DEVICE_SUSPENSION_MUTATION,
            variables=payload,
        )

        if not isinstance(response, dict):
            _LOGGER.error(
                "Invalid response while changing device suspension: %s", response
            )
            return None

        if errors := response.get("errors"):
            first_error = errors[0] if errors else {}
            error_code = first_error.get("extensions", {}).get("errorCode")
            error_message = first_error.get("message", "Unknown error")
            _LOGGER.error(
                "API returned errors when changing device suspension: %s (code: %s)",
                error_message,
                error_code,
            )
            return None

        result = mutation_result(response, "updateDeviceSmartControl")
        if result is None:
            _LOGGER.error("No result changing device suspension for %s", device_id)
            return None
        return result.get("id")

    async def set_device_preferences(
        self,
        device_id: str,
        target_percentage: float,
        target_time: str,
        time_window: tuple[str, str] = ("04:00", "17:00"),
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

        response = await self._execute_graphql(
            SET_DEVICE_PREFERENCES_MUTATION,
            variables=variables,
        )

        if not isinstance(response, dict):
            _LOGGER.error("Invalid response setting device preferences: %s", response)
            return False

        if errors := response.get("errors"):
            first_error = errors[0] if errors else {}
            error_code = first_error.get("extensions", {}).get("errorCode")
            error_message = first_error.get("message", "Unknown error")
            _LOGGER.error(
                "API error setting device preferences: %s (code: %s)",
                error_message,
                error_code,
            )
            return False

        if mutation_result(response, "setDevicePreferences") is None:
            _LOGGER.error("No result setting device preferences for %s", device_id)
            return False
        return True

    async def get_vehicle_devices(self, account_number: str):
        """Return SmartFlex vehicle devices for a given account."""
        response = await self._execute_graphql(
            VEHICLE_DETAILS_QUERY,
            variables={"accountNumber": account_number},
        )

        if not isinstance(response, dict):
            _LOGGER.error("Invalid response fetching vehicle devices: %s", response)
            return None

        if errors := response.get("errors"):
            _LOGGER.error("GraphQL errors in vehicle devices response: %s", errors)
            return None

        devices = response.get("data", {}).get("devices") or []
        vehicle_devices = [
            device
            for device in devices
            if device.get("deviceType") == "ELECTRIC_VEHICLES"
        ]

        _LOGGER.debug(
            "Found %d vehicle devices for account %s",
            len(vehicle_devices),
            account_number,
        )
        return vehicle_devices

    async def fetch_flex_planned_dispatches(
        self, device_id: str, *, min_interval: float = 0
    ):
        """Fetch planned dispatches for a SmartFlex device.

        Within *min_interval* seconds of the previous request the last known
        dispatches are returned without calling the API.
        """
        now = datetime.now(UTC).timestamp()
        last_request = self._dispatches_requested_at.get(device_id)
        if (
            last_request is not None
            and now - last_request < min_interval
            and device_id in self._last_dispatches
        ):
            return self._last_dispatches[device_id]
        self._dispatches_requested_at[device_id] = now
        response = await self._execute_graphql(
            FLEX_PLANNED_DISPATCHES_QUERY,
            variables={"deviceId": device_id},
        )

        if not isinstance(response, dict) or response.get("errors"):
            # Kraken limits flexPlannedDispatches to 5 requests a minute: on a
            # rate limit (or any error) keep the last known plan instead of
            # reporting that no charge is planned.
            _LOGGER.warning(
                "Could not refresh planned dispatches for %s, keeping the last "
                "known ones: %s",
                device_id,
                response.get("errors") if isinstance(response, dict) else response,
            )
            return self._last_dispatches.get(device_id)

        dispatches = response.get("data", {}).get("flexPlannedDispatches") or []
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
        response = await self._execute_graphql(
            BOOST_CHARGE_MUTATION,
            variables={"input": boost_input},
        )

        if not isinstance(response, dict):
            _LOGGER.error(
                "Invalid response for boost charge %s on %s: %s",
                action,
                device_id,
                response,
            )
            return None

        if errors := response.get("errors"):
            error_messages = [(e.get("message") or "Unknown error") for e in errors]
            reasons = [
                reason
                for e in errors
                for reason in (e.get("extensions") or {}).get(
                    "boostChargeRefusalReasons"
                )
                or []
            ]
            _LOGGER.error(
                "Boost charge %s refused for %s: %s%s",
                action,
                device_id,
                "; ".join(error_messages),
                f" (reasons: {', '.join(map(str, reasons))})" if reasons else "",
            )
            return None

        result = mutation_result(response, "updateBoostCharge")
        if result is None:
            _LOGGER.error("No result from updateBoostCharge for device %s", device_id)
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

    def _cached_readings(self, key: tuple) -> list[dict] | None:
        cached = self._readings_cache.get(key)
        if cached and datetime.now(UTC).timestamp() - cached[0] < READINGS_REFRESH:
            return cached[1]
        return None

    def _store_readings(self, key: tuple, readings: list[dict]) -> list[dict]:
        if readings:  # never cache an empty or failed answer
            self._readings_cache[key] = (datetime.now(UTC).timestamp(), readings)
            self._mark_fetched("readings", key[2])
        return readings

    async def fetch_electricity_daily(self, property_id: str, pod: str) -> list[dict]:
        """Return the daily consumption per time band, oldest first.

        Cached ``READINGS_REFRESH``. The first successful call reads the whole
        history; later calls the last ``DAILY_RECENT_DAYS`` days, merged into
        it. Each day is ``{"start", "end", "total", "bands": {"F1": kWh, ...}}``.
        On an error the days already read are returned.
        """
        now = datetime.now(UTC).timestamp()
        cached = self._daily.get(pod)
        if cached and now - cached[0] < READINGS_REFRESH:
            return list(cached[1].values())

        days = dict(cached[1]) if cached else {}
        start_on = None
        if cached:
            start_on = (
                datetime.now(UTC).date() - timedelta(days=DAILY_RECENT_DAYS)
            ).isoformat()
        after = None
        complete = False
        for _page in range(DAILY_MAX_PAGES if cached is None else 1):
            response = await self._execute_graphql(
                ELECTRICITY_DAILY_QUERY,
                variables={
                    "propertyId": property_id,
                    "pod": pod,
                    "startOn": start_on,
                    "first": DAILY_PAGE,
                    "after": after,
                },
            )
            connection = (
                ((response or {}).get("data") or {}).get("property") or {}
            ).get("measurements")
            if not isinstance(connection, dict) or (response or {}).get("errors"):
                _LOGGER.debug(
                    "No daily consumption for %s: %s",
                    pod,
                    (response or {}).get("errors"),
                )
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
        if complete or cached:
            # A failed history read is retried at the next refresh.
            self._daily[pod] = (now, ordered)
        return list(ordered.values())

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
        if (cached := self._cached_readings(key)) is not None:
            return cached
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
    ) -> list[dict]:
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
            account_number,
            pdr,
            first,
            last,
            date_from,
            date_to,
        )

        response = await self._execute_graphql(
            GAS_METER_READINGS_QUERY,
            variables=variables,
        )

        if not isinstance(response, dict):
            _LOGGER.error(
                "Invalid gas readings response for account %s, PDR %s: %s",
                account_number,
                pdr,
                response,
            )
            return []

        if errors := response.get("errors"):
            _LOGGER.error(
                "GraphQL errors in gas meter readings response: %s",
                errors,
            )
            return []

        readings_data = response.get("data", {}).get("gasMeterReadings")
        if not readings_data:
            _LOGGER.debug(
                "No gas meter readings returned for account %s, PDR %s",
                account_number,
                pdr,
            )
            return []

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
                    "value": self.to_float_or_none(node.get("consumptionValue")),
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
        if (cached := self._cached_readings(key)) is not None:
            return cached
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
    ) -> list[dict]:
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
            pod,
            first,
            last,
            start_on,
            end_on,
        )

        response = await self._execute_graphql(
            PROPERTY_ELECTRICITY_MEASUREMENTS_QUERY,
            variables=variables,
        )

        if not isinstance(response, dict):
            _LOGGER.error(
                "Invalid electricity measurements response for property %s: %s",
                property_id,
                response,
            )
            return []

        if errors := response.get("errors"):
            _LOGGER.error(
                "GraphQL errors in electricity measurements response: %s",
                errors,
            )
            return []

        property_data = response.get("data", {}).get("property") or {}
        measurements_data = property_data.get("measurements") or {}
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
                    "value": self.to_float_or_none(node.get("value")),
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
                pod,
            )

        return measurements

    async def fetch_charging_sessions(
        self, account_number: str, device_id: str
    ) -> list[dict]:
        """Return the charging sessions of a device, oldest first (cached 15 min).

        The first call for a device reads its whole history in pages; later
        calls only the latest ``CHARGING_SESSION_RECENT`` sessions. Each session
        is flattened by ``_flatten_charging_session``. On an error the cached
        sessions are returned.
        """
        now = datetime.now(UTC).timestamp()
        cached = self._charging_sessions.get(device_id)
        if cached and now - cached[0] < CHARGING_SESSION_REFRESH:
            return cached[1]

        backfill = device_id not in self._sessions_backfilled
        nodes: list[dict] = []
        before = None
        for _page in range(CHARGING_SESSION_MAX_PAGES if backfill else 1):
            response = await self._execute_graphql(
                CHARGING_SESSIONS_QUERY,
                variables={
                    "accountNumber": account_number,
                    "deviceId": device_id,
                    "last": CHARGING_SESSION_PAGE
                    if backfill
                    else CHARGING_SESSION_RECENT,
                    "before": before,
                },
            )
            if not isinstance(response, dict) or response.get("errors"):
                _LOGGER.debug(
                    "No charging sessions for device %s: %s", device_id, response
                )
                if not nodes:
                    return cached[1] if cached else []
                backfill = False  # keep what was read, retry the history later
                break
            page, has_previous = self._session_page(response)
            nodes = page + nodes
            if not (backfill and has_previous and page and page[0].get("start")):
                break
            before = page[0]["start"]

        if backfill:
            self._sessions_backfilled.add(device_id)
        sessions = [self._flatten_charging_session(node) for node in nodes]
        self._charging_sessions[device_id] = (now, sessions)
        self._mark_fetched("charging_sessions", account_number)
        return sessions

    @staticmethod
    def _session_page(response: dict) -> tuple[list[dict], bool]:
        """Return the session nodes of a response and whether older ones exist."""
        for device in (response.get("data") or {}).get("devices") or []:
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
            "energy_kwh": cls.to_float_or_none(energy.get("value")),
            "cost": int(minor_units) / 100 if minor_units is not None else None,
            "currency": (cost.get("currencyDetails") or {}).get("iso4217CurrencyCode"),
            "type": node.get("type"),
            "soc_change": cls.to_float_or_none(node.get("stateOfChargeChange")),
            "soc_final": cls.to_float_or_none(node.get("stateOfChargeFinal")),
        }

    async def fetch_bills(self, account_number: str) -> list[dict] | None:
        """Return every bill of an account, newest first (cached ``BILLS_REFRESH``).

        The whole history is read in pages each time: it is a few requests
        every few hours, and Octopus re-bills past months. On an error the
        cached bills are returned (None if there are none) and the request is
        retried after ``READINGS_REFRESH``.
        """
        now = datetime.now(UTC).timestamp()
        cached = self._bills.get(account_number)
        if cached and now - cached[0] < BILLS_REFRESH:
            return cached[1]

        bills: list[dict] = []
        after = None
        for _page in range(BILLS_MAX_PAGES):
            response = await self._execute_graphql(
                BILLS_QUERY,
                variables={
                    "accountNumber": account_number,
                    "first": BILLS_PAGE,
                    "after": after,
                },
            )
            connection = (
                ((response or {}).get("data") or {}).get("account") or {}
            ).get("bills")
            if not isinstance(connection, dict):
                _LOGGER.warning(
                    "Could not read the bills of account %s: %s",
                    account_number,
                    (response or {}).get("errors"),
                )
                retry_at = now - BILLS_REFRESH + READINGS_REFRESH
                if cached:
                    self._bills[account_number] = (retry_at, cached[1])
                    return cached[1]
                return None
            if response.get("errors"):
                # A single malformed bill comes back as null with an error;
                # keep the others.
                _LOGGER.debug(
                    "Partial errors reading bills of %s: %s",
                    account_number,
                    response["errors"][:3],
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

        self._bills[account_number] = (now, bills)
        self._mark_fetched("bills", account_number)
        return bills

    async def fetch_bill_attachment(
        self, account_number: str, bill_id: str, bill_type: str | None = None
    ) -> dict | None:
        """Return the PDF of a bill: ``filename``, ``url`` and ``expires_at``.

        The URL is generated by Octopus at each request and stays valid for a
        short time (about an hour). Returns None when the bill has no PDF.
        """
        response = await self._execute_graphql(
            BILL_ATTACHMENTS_QUERY,
            variables={
                "accountNumber": account_number,
                "billId": bill_id,
                "billType": bill_type or None,
            },
        )
        if not isinstance(response, dict):
            raise OctopusEnergyITConnectionError("Bill could not be read")
        bill = ((response.get("data") or {}).get("account") or {}).get("bill")
        if not bill and response.get("errors"):
            first = response["errors"][0] or {}
            raise OctopusEnergyITRequestError(
                (first.get("extensions") or {}).get("errorCode"),
                first.get("message") or "Bill could not be read",
            )
        for edge in ((bill or {}).get("attachments") or {}).get("edges") or []:
            node = (edge or {}).get("node") or {}
            if node.get("temporaryUrl"):
                return {
                    "filename": node.get("filename"),
                    "url": node["temporaryUrl"],
                    "expires_at": node.get("temporaryUrlExpiresAt"),
                }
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
        response = await self._execute_graphql(
            SUBMIT_GAS_SELF_READING_MUTATION, variables={"input": reading}
        )
        if not isinstance(response, dict):
            raise OctopusEnergyITConnectionError("Gas reading could not be sent")
        if errors := response.get("errors"):
            first = errors[0] or {}
            raise OctopusEnergyITRequestError(
                (first.get("extensions") or {}).get("errorCode"),
                first.get("message") or "Gas reading rejected",
            )
        result = (response.get("data") or {}).get("submitGasSelfReading") or {}
        if not result.get("submitted"):
            raise OctopusEnergyITRequestError(None, "Gas reading not accepted")

    async def fetch_rate_limit_info(self) -> dict | None:
        """Return the hourly points allowance of the logged-in user, if available."""
        response = await self._execute_graphql(RATE_LIMIT_INFO_QUERY)
        if not isinstance(response, dict) or response.get("errors"):
            return None
        info = (response.get("data") or {}).get("rateLimitInfo") or {}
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
