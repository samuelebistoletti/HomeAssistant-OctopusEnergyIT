"""
Tests for the OctopusEnergyIT API client (octopus_energy_it.py).

All HomeAssistant dependencies are mocked so these tests can run without
a Home Assistant installation.
"""

from datetime import UTC, datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.octopus_energy_it import octopus_energy_it as _mod

OctopusEnergyIT = _mod.OctopusEnergyIT
TokenManager = _mod.TokenManager
_GraphQLClient = _mod._GraphQLClient

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ACCOUNT_NUMBER = "A-TEST1234"
DEVICE_ID = "krakenflex-device-test-001"

# A minimal valid-looking JWT whose payload has an "exp" field set in the far
# future.  We use PyJWT to produce a real token rather than crafting raw bytes
# so that TokenManager.set_token() can decode it correctly.
try:
    import jwt as _pyjwt

    _FUTURE_EXP = int(datetime(2099, 1, 1, tzinfo=UTC).timestamp())
    _VALID_TOKEN = _pyjwt.encode(
        {"sub": "test", "exp": _FUTURE_EXP}, "secret", algorithm="HS256"
    )
    # pyjwt >=2 returns str; <2 returns bytes
    if isinstance(_VALID_TOKEN, bytes):
        _VALID_TOKEN = _VALID_TOKEN.decode()
except Exception:
    # Fallback: a token that will fail JWT decode — set_token will use the
    # auto-refresh interval instead.
    _VALID_TOKEN = "fallback.token.value"
    _FUTURE_EXP = None


def _make_api() -> OctopusEnergyIT:
    """Return a fresh API client instance."""
    return OctopusEnergyIT(email="test@example.com", password="s3cr3t")


def _success_login_response(token=_VALID_TOKEN, exp=_FUTURE_EXP):
    """Build a successful obtainKrakenToken GraphQL response."""
    payload = {"exp": exp} if exp is not None else {}
    return {
        "data": {
            "obtainKrakenToken": {
                "token": token,
                "payload": payload,
            }
        }
    }


def _error_response(error_code: str, message: str = "Error"):
    """Build a GraphQL error response with an extension errorCode."""
    return {
        "errors": [
            {
                "message": message,
                "extensions": {"errorCode": error_code},
            }
        ]
    }


# ---------------------------------------------------------------------------
# TokenManager unit tests
# ---------------------------------------------------------------------------


class TestTokenManager:
    def test_new_manager_has_no_token(self):
        tm = TokenManager()
        assert tm.token is None
        assert tm.expiry is None
        assert not tm.is_valid

    def test_set_token_stores_token(self):
        tm = TokenManager()
        tm.set_token("abc", expiry=_FUTURE_EXP)
        assert tm.token == "abc"

    def test_token_with_future_expiry_is_valid(self):
        tm = TokenManager()
        tm.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)
        assert tm.is_valid

    def test_token_with_past_expiry_is_invalid(self):
        tm = TokenManager()
        past = datetime(2000, 1, 1, tzinfo=UTC).timestamp()
        tm.set_token("oldtoken", expiry=past)
        assert not tm.is_valid

    def test_token_near_expiry_is_invalid(self):
        """A token expiring within TOKEN_REFRESH_MARGIN seconds is invalid."""
        tm = TokenManager()
        # 100 seconds in the future — inside the 300 s margin
        near_exp = datetime.now(UTC).timestamp() + 100
        tm.set_token("neartoken", expiry=near_exp)
        assert not tm.is_valid

    def test_clear_removes_token(self):
        tm = TokenManager()
        tm.set_token("abc", expiry=_FUTURE_EXP)
        tm.clear()
        assert tm.token is None
        assert tm.expiry is None
        assert not tm.is_valid

    def test_set_token_decodes_jwt_expiry(self):
        """set_token without an explicit expiry falls back to JWT decode."""
        tm = TokenManager()
        tm.set_token(_VALID_TOKEN)
        # If pyjwt decoded successfully we should have a future expiry
        if _FUTURE_EXP is not None:
            assert tm.expiry == float(_FUTURE_EXP)
            assert tm.is_valid

    def test_set_token_undecipherable_jwt_uses_auto_interval(self):
        """An opaque token that cannot be decoded gets a fallback expiry."""
        tm = TokenManager()
        before = datetime.now(UTC).timestamp()
        with patch(f"{_mod.__name__}.jwt.decode", side_effect=Exception("bad token")):
            tm.set_token("not.a.jwt")
        after = datetime.now(UTC).timestamp()
        # Expiry should be roughly TOKEN_AUTO_REFRESH_INTERVAL seconds away
        assert tm.expiry is not None
        assert before + 2900 <= tm.expiry <= after + 3100


# ---------------------------------------------------------------------------
# login() tests
# ---------------------------------------------------------------------------


class TestLogin:
    async def test_login_success_stores_token(self):
        api = _make_api()
        with patch.object(
            api,
            "_execute_graphql",
            new=AsyncMock(return_value=_success_login_response()),
        ):
            result = await api.login()

        assert result is True
        assert api._token_manager.token == _VALID_TOKEN

    async def test_login_success_with_payload_exp_sets_expiry(self):
        api = _make_api()
        with patch.object(
            api,
            "_execute_graphql",
            new=AsyncMock(return_value=_success_login_response()),
        ):
            await api.login()

        if _FUTURE_EXP is not None:
            assert api._token_manager.expiry == float(_FUTURE_EXP)

    async def test_login_invalid_credentials_returns_false_immediately(self):
        """KT-CT-1138 must abort without retrying."""
        api = _make_api()
        responses = [_error_response("KT-CT-1138", "Invalid credentials")]
        call_count = 0

        async def _mock_execute(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return responses[0]

        with patch.object(api, "_execute_graphql", new=_mock_execute):
            result = await api.login()

        assert result is False
        assert call_count == 1  # Must not retry

    async def test_login_rate_limit_retries_with_backoff(self):
        """KT-CT-1199 should trigger retries until attempts are exhausted."""
        api = _make_api()
        call_count = 0

        async def _mock_execute(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return _error_response("KT-CT-1199", "Too many requests")

        with (
            patch.object(api, "_execute_graphql", new=_mock_execute),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            result = await api.login()

        assert result is False
        # 5 retries configured in the real implementation
        assert call_count == 5

    async def test_login_rate_limit_succeeds_on_later_attempt(self):
        """After rate limit errors the client should succeed when a good response arrives."""
        api = _make_api()
        attempts = [
            _error_response("KT-CT-1199", "Too many requests"),
            _error_response("KT-CT-1199", "Too many requests"),
            _success_login_response(),
        ]
        call_count = 0

        async def _mock_execute(*args, **kwargs):
            nonlocal call_count
            resp = attempts[min(call_count, len(attempts) - 1)]
            call_count += 1
            return resp

        with (
            patch.object(api, "_execute_graphql", new=_mock_execute),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            result = await api.login()

        assert result is True
        assert call_count == 3

    async def test_login_network_error_returns_false(self):
        """A raised exception during the GraphQL call should result in False."""
        api = _make_api()

        async def _mock_execute(*args, **kwargs):
            raise ConnectionError("Network failure")

        with (
            patch.object(api, "_execute_graphql", new=_mock_execute),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            result = await api.login()

        assert result is False

    async def test_login_skips_when_token_already_valid(self):
        """If the token is still valid, login() should return True without a request."""
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)

        execute_mock = AsyncMock(return_value=_success_login_response())
        with patch.object(api, "_execute_graphql", new=execute_mock):
            result = await api.login()

        assert result is True
        execute_mock.assert_not_called()

    async def test_login_without_an_answer_gives_up_at_once(self):
        """#55: five attempts of a minute each held the login lock for minutes.

        The request seam already sent it twice; the next update tries again.
        """
        api = _make_api()
        execute = AsyncMock(return_value=None)
        sleep = AsyncMock()
        with (
            patch.object(api, "_execute_graphql", new=execute),
            patch("asyncio.sleep", new=sleep),
        ):
            result = await api.login()

        assert result is False
        execute.assert_awaited_once()
        sleep.assert_not_awaited()
        assert api.auth_failed is False

        # Every request of an update would otherwise send the password again.
        with patch.object(api, "_execute_graphql", new=execute):
            assert await api.login() is False
        execute.assert_awaited_once()

    async def test_login_refused_with_http_4xx_still_starts_the_cooldown(self):
        api = _make_api()

        async def _refused(*args, **kwargs):
            api._last_http_error = 403

        with patch.object(api, "_execute_graphql", new=_refused):
            assert await api.login() is False

        assert api._login_blocked_until > 0


# ---------------------------------------------------------------------------
# Refresh token and typed authentication errors
# ---------------------------------------------------------------------------

_REFRESH_EXP = int(datetime(2099, 6, 1, tzinfo=UTC).timestamp())


def _login_response_with_refresh(token=_VALID_TOKEN, refresh="refresh-1"):
    response = _success_login_response(token)
    response["data"]["obtainKrakenToken"].update(
        {"refreshToken": refresh, "refreshExpiresIn": _REFRESH_EXP}
    )
    return response


class TestRefreshToken:
    def test_refresh_token_expired_is_not_returned(self):
        tm = TokenManager()
        tm.set_refresh_token("r", datetime(2000, 1, 1, tzinfo=UTC).timestamp())
        assert tm.refresh_token is None

    def test_clear_keeps_refresh_token(self):
        tm = TokenManager()
        tm.set_token("abc", expiry=_FUTURE_EXP)
        tm.set_refresh_token("r", _REFRESH_EXP)
        tm.clear()
        assert tm.refresh_token == "r"

    async def test_password_login_stores_refresh_token(self):
        api = _make_api()
        with patch.object(
            api,
            "_execute_graphql",
            new=AsyncMock(return_value=_login_response_with_refresh()),
        ):
            assert await api.login() is True

        assert api._token_manager.refresh_token == "refresh-1"

    async def test_login_prefers_refresh_token_over_password(self):
        api = _make_api()
        api._token_manager.set_refresh_token("refresh-1", _REFRESH_EXP)
        execute = AsyncMock(return_value=_login_response_with_refresh(refresh="r2"))

        with patch.object(api, "_execute_graphql", new=execute):
            assert await api.login() is True

        execute.assert_awaited_once()
        assert execute.await_args.args[0] == _mod.REFRESH_TOKEN_MUTATION
        assert execute.await_args.kwargs["variables"] == {"refreshToken": "refresh-1"}
        assert "s3cr3t" not in str(execute.await_args)
        assert api._token_manager.refresh_token == "r2"

    async def test_rejected_refresh_token_falls_back_to_password(self):
        api = _make_api()
        api._token_manager.set_refresh_token("stale", _REFRESH_EXP)
        execute = AsyncMock(
            side_effect=[_error_response("KT-CT-1135"), _login_response_with_refresh()]
        )

        with patch.object(api, "_execute_graphql", new=execute):
            assert await api.login() is True

        assert execute.await_args_list[1].kwargs["query"] == _mod.LOGIN_MUTATION
        assert api._token_manager.refresh_token == "refresh-1"

    async def test_rate_limited_refresh_keeps_the_token_and_the_password(self):
        """#55: a rate limit dropped the refresh token and sent the password."""
        api = _make_api()
        api._token_manager.set_refresh_token("refresh-1", _REFRESH_EXP)
        execute = AsyncMock(return_value=_error_response("KT-CT-1199"))
        with patch.object(api, "_execute_graphql", new=execute):
            assert await api.login() is False

        execute.assert_awaited_once()
        assert execute.await_args.kwargs["variables"] == {"refreshToken": "refresh-1"}
        assert api._token_manager.refresh_token == "refresh-1"
        assert api.auth_failed is False
        assert api._login_blocked_until > 0

    def test_mask_token_response_masks_refresh_token(self):
        masked = OctopusEnergyIT._mask_token_response(
            _login_response_with_refresh(refresh="supersecretrefresh")
        )
        assert "supersecretrefresh" not in str(masked)


class TestAuthenticate:
    async def test_invalid_credentials_raise_auth_error(self):
        api = _make_api()
        with (
            patch.object(
                api,
                "_execute_graphql",
                new=AsyncMock(return_value=_error_response("KT-CT-1138")),
            ),
            pytest.raises(_mod.OctopusEnergyITAuthError),
        ):
            await api.authenticate()
        assert api.auth_failed is True

    async def test_network_failure_raises_connection_error(self):
        api = _make_api()
        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)),
            patch("asyncio.sleep", new=AsyncMock()),
            pytest.raises(_mod.OctopusEnergyITConnectionError),
        ):
            await api.authenticate()
        assert api.auth_failed is False

    async def test_success_clears_previous_auth_failure(self):
        api = _make_api()
        api.auth_failed = True
        with patch.object(
            api,
            "_execute_graphql",
            new=AsyncMock(return_value=_success_login_response()),
        ):
            await api.authenticate()
        assert api.auth_failed is False


# ---------------------------------------------------------------------------
# _GraphQLClient — the aiohttp-backed replacement for python-graphql-client
# (regression coverage for issue #23)
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status
        self._body = (
            b"<html>not json</html>"
            if isinstance(payload, Exception)
            else json.dumps(payload).encode()
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def content(self):
        """Stream the payload as JSON, or a body that is not JSON for an exception."""

        async def read(size: int = -1) -> bytes:
            chunk, self._body = self._body[:size], self._body[size:]
            return chunk

        return SimpleNamespace(read=read)

    def raise_for_status(self):
        if self.status >= 400:
            raise _mod.aiohttp.ClientResponseError(status=self.status)


class _FakeSession:
    """Records the POST call and returns a canned JSON payload."""

    def __init__(self, payload, recorder, status=200):
        self._payload = payload
        self._recorder = recorder
        self._status = status
        self.closed_by_client = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed_by_client = True
        return False

    def post(self, url, json=None, headers=None, timeout=None, **options):
        self._recorder.update(
            url=url, json=json, headers=headers, timeout=timeout, **options
        )
        return _FakeResponse(self._payload, self._status)


class TestGraphQLClientSessionHandling:
    """Shared-session, timeout and HTTP status handling (issues #22 and #25)."""

    async def test_uses_injected_session_without_creating_one(self):
        rec = {}
        shared = _FakeSession({"data": {"ok": 1}}, rec)
        client = _GraphQLClient("https://api.example/graphql/", session=shared)
        with patch.object(
            _mod.aiohttp, "ClientSession", side_effect=AssertionError("new session")
        ):
            result = await client.execute_async("query { ok }")

        assert result == {"data": {"ok": 1}}
        # The shared session belongs to Home Assistant and must stay open.
        assert shared.closed_by_client is False

    async def test_request_has_a_total_timeout(self):
        rec = {}
        client = _GraphQLClient(
            "https://api.example/graphql/",
            session=_FakeSession({"data": {}}, rec),
            timeout=12,
        )
        await client.execute_async("query { ok }")

        assert rec["timeout"].total == 12

    async def test_http_error_with_graphql_errors_payload_is_returned(self):
        payload = {"errors": [{"message": "bad", "extensions": {"errorCode": "X"}}]}
        client = _GraphQLClient(
            "https://api.example/graphql/",
            session=_FakeSession(payload, {}, status=400),
        )

        assert await client.execute_async("query { ok }") == payload

    async def test_http_error_without_json_raises_client_error(self):
        client = _GraphQLClient(
            "https://api.example/graphql/",
            session=_FakeSession(ValueError("not json"), {}, status=502),
        )

        with pytest.raises(_mod.aiohttp.ClientResponseError):
            await client.execute_async("query { ok }")

    async def test_api_client_passes_its_session_to_graphql_client(self):
        shared = object()
        api = OctopusEnergyIT("a@example.com", "pw", session=shared)

        assert api._get_graphql_client(use_auth=False)._session is shared


class TestExecuteGraphqlTransportRetry:
    async def test_transient_transport_error_is_retried_once(self):
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)
        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(
            side_effect=[
                _mod.aiohttp.ClientConnectionError("DNS timeout"),
                {"data": {"ok": 1}},
            ]
        )

        with (
            patch.object(api, "_get_graphql_client", return_value=mock_client),
            patch.object(_mod.asyncio, "sleep", new=AsyncMock()) as sleep,
        ):
            result = await api._execute_graphql("query { ok }")

        assert result == {"data": {"ok": 1}}
        assert mock_client.execute_async.await_count == 2
        sleep.assert_awaited_once_with(_mod.TRANSPORT_RETRY_DELAY)

    async def test_persistent_transport_error_returns_none(self):
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)
        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(side_effect=TimeoutError())

        with (
            patch.object(api, "_get_graphql_client", return_value=mock_client),
            patch.object(_mod.asyncio, "sleep", new=AsyncMock()),
        ):
            result = await api._execute_graphql("query { ok }")

        assert result is None
        assert mock_client.execute_async.await_count == _mod.TRANSPORT_ATTEMPTS

    async def test_non_transport_error_is_not_retried(self):
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)
        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(side_effect=RuntimeError("boom"))

        with patch.object(api, "_get_graphql_client", return_value=mock_client):
            result = await api._execute_graphql("query { ok }")

        assert result is None
        assert mock_client.execute_async.await_count == 1


class TestHttpRefusal:
    """A plain HTTP 4xx (e.g. 403 from the load balancer) is not retried."""

    @staticmethod
    def _refusing_client(status=403):
        client = MagicMock()
        client.execute_async = AsyncMock(
            side_effect=_mod.aiohttp.ClientResponseError(status=status)
        )
        return client

    async def test_refused_request_is_not_retried(self):
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)
        client = self._refusing_client()

        with patch.object(api, "_get_graphql_client", return_value=client):
            assert await api._execute_graphql("query { ok }") is None

        assert client.execute_async.await_count == 1
        assert api._last_http_error == 403

    async def test_too_many_requests_is_retried(self):
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)
        client = self._refusing_client(status=429)

        with (
            patch.object(api, "_get_graphql_client", return_value=client),
            patch.object(_mod.asyncio, "sleep", new=AsyncMock()),
        ):
            assert await api._execute_graphql("query { ok }") is None

        assert client.execute_async.await_count == _mod.TRANSPORT_ATTEMPTS
        assert api._last_http_error is None

    async def test_refused_login_stops_and_cools_down(self):
        api = _make_api()
        client = self._refusing_client()

        with (
            patch.object(api, "_get_graphql_client", return_value=client),
            patch.object(_mod.asyncio, "sleep", new=AsyncMock()),
        ):
            assert await api.login() is False
            # Within the cooldown the API is not contacted again.
            assert await api.login() is False

        assert client.execute_async.await_count == 1

    async def test_login_retried_after_cooldown(self):
        api = _make_api()
        client = self._refusing_client()

        with (
            patch.object(api, "_get_graphql_client", return_value=client),
            patch.object(_mod.asyncio, "sleep", new=AsyncMock()),
        ):
            await api.login()
            api._login_blocked_until = 0.0
            await api.login()

        assert client.execute_async.await_count == 2

    async def test_refused_refresh_keeps_token_and_skips_password(self):
        api = _make_api()
        api._token_manager.set_refresh_token("refresh-1", _REFRESH_EXP)
        client = self._refusing_client()

        with patch.object(api, "_get_graphql_client", return_value=client):
            assert await api.login() is False

        assert client.execute_async.await_count == 1
        assert api._token_manager.refresh_token == "refresh-1"


class TestGraphQLClient:
    async def test_execute_async_posts_query_and_parses_json(self):
        rec = {}
        client = _GraphQLClient(
            "https://api.example/graphql/", headers={"Authorization": "tok"}
        )
        with patch.object(
            _mod.aiohttp,
            "ClientSession",
            return_value=_FakeSession({"data": {"ok": 1}}, rec),
        ):
            result = await client.execute_async(
                "query { ok }", variables={"accountNumber": "A-1"}
            )

        assert result == {"data": {"ok": 1}}
        assert rec["url"] == "https://api.example/graphql/"
        assert rec["json"] == {
            "query": "query { ok }",
            "variables": {"accountNumber": "A-1"},
        }
        assert rec["headers"]["Authorization"] == "tok"

    async def test_execute_async_omits_empty_variables(self):
        """Empty variables are omitted, matching python-graphql-client behaviour."""
        rec = {}
        client = _GraphQLClient("https://api.example/graphql/")
        with patch.object(
            _mod.aiohttp,
            "ClientSession",
            return_value=_FakeSession({"data": {}}, rec),
        ):
            await client.execute_async("query { ping }", variables={})

        assert rec["json"] == {"query": "query { ping }"}

    async def test_execute_async_merges_per_request_headers(self):
        rec = {}
        client = _GraphQLClient(
            "https://api.example/graphql/", headers={"Authorization": "tok"}
        )
        with patch.object(
            _mod.aiohttp,
            "ClientSession",
            return_value=_FakeSession({"data": {}}, rec),
        ):
            await client.execute_async("query { ok }", headers={"X-Extra": "1"})

        assert rec["headers"] == {"Authorization": "tok", "X-Extra": "1"}


# ---------------------------------------------------------------------------
# _execute_graphql() / token-refresh tests
# ---------------------------------------------------------------------------


class TestExecuteGraphql:
    async def test_fresh_token_makes_request_without_refresh(self):
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)

        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(return_value={"data": {"hello": "world"}})

        with patch.object(api, "_get_graphql_client", return_value=mock_client):
            result = await api._execute_graphql("query { hello }")

        assert result == {"data": {"hello": "world"}}
        mock_client.execute_async.assert_called_once()

    async def test_expired_token_triggers_ensure_token_before_request(self):
        """When the token is invalid, ensure_token (login) is called first."""
        api = _make_api()
        # Do NOT set a token — token manager reports invalid

        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(return_value={"data": {"hello": "world"}})

        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_get_graphql_client", return_value=mock_client),
        ):
            result = await api._execute_graphql("query { hello }")

        assert result is not None

    async def test_ensure_token_failure_returns_none(self):
        """If ensure_token fails, _execute_graphql returns None without a request."""
        api = _make_api()

        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(return_value={"data": {}})

        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=False)),
            patch.object(api, "_get_graphql_client", return_value=mock_client),
        ):
            result = await api._execute_graphql("query { hello }")

        assert result is None
        mock_client.execute_async.assert_not_called()

    async def test_kt_ct_1124_refreshes_token_and_retries(self):
        """KT-CT-1124 (expired JWT) should trigger a token refresh and retry."""
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)

        call_count = 0

        async def _mock_execute_async(query, variables=None):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _error_response("KT-CT-1124", "JWT has expired")
            return {"data": {"result": "ok"}}

        mock_client = MagicMock()
        mock_client.execute_async = _mock_execute_async

        with (
            patch.object(api, "_get_graphql_client", return_value=mock_client),
            patch.object(api, "login", new=AsyncMock(return_value=True)),
        ):
            result = await api._execute_graphql(
                "query { hello }", retry_on_token_error=True
            )

        # The second call should return the good response
        assert result == {"data": {"result": "ok"}}

    async def test_kt_ct_1124_on_retry_raises_none(self):
        """If the retry after KT-CT-1124 also fails login, return None."""
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)

        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(
            return_value=_error_response("KT-CT-1124", "JWT has expired")
        )

        with (
            patch.object(api, "_get_graphql_client", return_value=mock_client),
            patch.object(api, "login", new=AsyncMock(return_value=False)),
        ):
            result = await api._execute_graphql(
                "query { hello }", retry_on_token_error=True
            )

        assert result is None

    async def test_network_exception_returns_none(self):
        """A raised exception inside execute_async should return None."""
        api = _make_api()
        api._token_manager.set_token(_VALID_TOKEN, expiry=_FUTURE_EXP)

        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(side_effect=OSError("connection refused"))

        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_get_graphql_client", return_value=mock_client),
        ):
            result = await api._execute_graphql("query { hello }")

        assert result is None

    async def test_require_auth_false_skips_ensure_token(self):
        """When require_auth=False the client skips the token check."""
        api = _make_api()

        mock_client = MagicMock()
        mock_client.execute_async = AsyncMock(return_value={"data": {}})
        ensure_token_mock = AsyncMock(return_value=True)

        with (
            patch.object(api, "ensure_token", new=ensure_token_mock),
            patch.object(api, "_get_graphql_client", return_value=mock_client),
        ):
            await api._execute_graphql("query { hello }", require_auth=False)

        ensure_token_mock.assert_not_called()


# ---------------------------------------------------------------------------
# update_boost_charge() tests
# ---------------------------------------------------------------------------


class TestUpdateBoostCharge:
    async def test_boost_action_returns_device_id(self):
        api = _make_api()
        response = {"data": {"updateBoostCharge": {"id": DEVICE_ID}}}
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            result = await api.update_boost_charge(DEVICE_ID, "BOOST")

        assert result == DEVICE_ID

    async def test_cancel_action_returns_device_id(self):
        api = _make_api()
        response = {"data": {"updateBoostCharge": {"id": DEVICE_ID}}}
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            result = await api.update_boost_charge(DEVICE_ID, "CANCEL")

        assert result == DEVICE_ID

    async def test_graphql_error_returns_none(self):
        api = _make_api()
        response = _error_response("KT-BOOST-001", "Device not found")
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            result = await api.update_boost_charge(DEVICE_ID, "BOOST")

        assert result is None

    async def test_non_dict_response_returns_none(self):
        api = _make_api()
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)):
            result = await api.update_boost_charge(DEVICE_ID, "BOOST")

        assert result is None

    async def test_missing_data_key_returns_none(self):
        """If updateBoostCharge key is absent, return None."""
        api = _make_api()
        response = {"data": {}}
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            result = await api.update_boost_charge(DEVICE_ID, "BOOST")

        assert result is None

    async def test_passes_correct_variables(self):
        """Verify that the correct variables dict is forwarded to _execute_graphql."""
        api = _make_api()
        execute_mock = AsyncMock(
            return_value={"data": {"updateBoostCharge": {"id": DEVICE_ID}}}
        )
        with patch.object(api, "_execute_graphql", new=execute_mock):
            await api.update_boost_charge(DEVICE_ID, "BOOST")

        _, kwargs = execute_mock.call_args
        variables = (
            execute_mock.call_args[0][1]
            if execute_mock.call_args[0][1:]
            else kwargs.get("variables")
        )
        assert variables == {"input": {"deviceId": DEVICE_ID, "action": "BOOST"}}


# ---------------------------------------------------------------------------
# set_device_preferences() tests
# ---------------------------------------------------------------------------


class TestSetDevicePreferences:
    async def test_valid_inputs_returns_true(self):
        api = _make_api()
        response = {"data": {"setDevicePreferences": {"id": DEVICE_ID}}}
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=response)),
        ):
            result = await api.set_device_preferences(DEVICE_ID, 80, "07:00")

        assert result is True

    async def test_percentage_clamps_below_10(self):
        """Values below 10 are clamped to 10 — does not raise, still returns True."""
        api = _make_api()
        response = {"data": {"setDevicePreferences": {"id": DEVICE_ID}}}
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=response)),
        ):
            result = await api.set_device_preferences(DEVICE_ID, 5, "07:00")

        assert result is True

    async def test_percentage_clamps_above_100(self):
        """Values above 100 are clamped to 100 — does not raise, still returns True."""
        api = _make_api()
        response = {"data": {"setDevicePreferences": {"id": DEVICE_ID}}}
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=response)),
        ):
            result = await api.set_device_preferences(DEVICE_ID, 150, "07:00")

        assert result is True

    async def test_invalid_time_outside_range_returns_false(self):
        """A time outside 04:00-17:00 should return False."""
        api = _make_api()
        with patch.object(api, "ensure_token", new=AsyncMock(return_value=True)):
            result = await api.set_device_preferences(DEVICE_ID, 80, "22:00")

        assert result is False

    async def test_custom_time_window_is_enforced(self):
        """A device window of 04:00-11:00 rejects 12:00 without calling the API."""
        api = _make_api()
        execute = AsyncMock(return_value={"data": {"setDevicePreferences": {}}})
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=execute),
        ):
            rejected = await api.set_device_preferences(
                DEVICE_ID, 80, "12:00", time_window=("04:00", "11:00")
            )
            accepted = await api.set_device_preferences(
                DEVICE_ID, 80, "11:00", time_window=("04:00", "11:00")
            )

        assert rejected is False
        assert accepted is True
        execute.assert_awaited_once()

    async def test_unparseable_time_returns_false(self):
        """A completely invalid time string should return False."""
        api = _make_api()
        with patch.object(api, "ensure_token", new=AsyncMock(return_value=True)):
            result = await api.set_device_preferences(DEVICE_ID, 80, "not-a-time")

        assert result is False

    async def test_graphql_error_returns_false(self):
        api = _make_api()
        response = _error_response("KT-PREF-001", "Preference update failed")
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=response)),
        ):
            result = await api.set_device_preferences(DEVICE_ID, 80, "07:00")

        assert result is False

    async def test_non_dict_response_returns_false(self):
        api = _make_api()
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)),
        ):
            result = await api.set_device_preferences(DEVICE_ID, 80, "07:00")

        assert result is False

    async def test_ensure_token_failure_returns_false(self):
        api = _make_api()
        with patch.object(api, "ensure_token", new=AsyncMock(return_value=False)):
            result = await api.set_device_preferences(DEVICE_ID, 80, "07:00")

        assert result is False

    async def test_schedules_cover_all_seven_days(self):
        """The mutation variables should include a schedule for every day of the week."""
        api = _make_api()
        execute_mock = AsyncMock(
            return_value={"data": {"setDevicePreferences": {"id": DEVICE_ID}}}
        )
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=execute_mock),
        ):
            await api.set_device_preferences(DEVICE_ID, 80, "07:00")

        # _execute_graphql is called as (query, variables=...) — variables may be
        # a positional or keyword argument depending on the call site.
        args, kwargs = execute_mock.call_args
        call_variables = args[1] if len(args) > 1 else kwargs.get("variables", {})
        schedules = call_variables["input"]["schedules"]
        days = {s["dayOfWeek"] for s in schedules}
        assert days == {
            "MONDAY",
            "TUESDAY",
            "WEDNESDAY",
            "THURSDAY",
            "FRIDAY",
            "SATURDAY",
            "SUNDAY",
        }


# ---------------------------------------------------------------------------
# fetch_all_data() tests
# ---------------------------------------------------------------------------


class TestFetchAllData:
    def _minimal_graphql_response(self, devices=None):
        """Build a realistic COMPREHENSIVE_QUERY response."""
        return {
            "data": {
                "account": {
                    "id": "acc-001",
                    "ledgers": [
                        {
                            "balanceDetails": {"amountAsMinorUnits": 1000},
                            "ledgerType": "ELECTRICITY_LEDGER",
                        }
                    ],
                    "properties": [],
                },
                "devices": devices if devices is not None else [],
            }
        }

    async def test_returns_structured_dict_with_required_keys(self):
        api = _make_api()
        raw = self._minimal_graphql_response()

        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)),
            patch.object(
                api, "fetch_flex_planned_dispatches", new=AsyncMock(return_value=[])
            ),
        ):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert isinstance(result, dict)
        assert result == {
            "account": raw["data"]["account"],
            "devices": [],
            "dispatches": {},
        }

    async def test_devices_populated_from_response(self):
        api = _make_api()
        device = {
            "id": DEVICE_ID,
            "name": "Test EV",
            "deviceType": "ELECTRIC_VEHICLES",
        }
        raw = self._minimal_graphql_response(devices=[device])

        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)),
            patch.object(
                api, "fetch_flex_planned_dispatches", new=AsyncMock(return_value=[])
            ),
        ):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert len(result["devices"]) == 1
        assert result["devices"][0]["id"] == DEVICE_ID

    async def test_planned_dispatches_fetched_per_device(self):
        """For each device, fetch_flex_planned_dispatches must be called once."""
        api = _make_api()
        device = {"id": DEVICE_ID, "name": "Test EV", "deviceType": "ELECTRIC_VEHICLES"}
        raw = self._minimal_graphql_response(devices=[device])

        flex_mock = AsyncMock(
            return_value=[
                {
                    "start": "2024-01-16T05:00:00Z",
                    "end": "2024-01-16T07:00:00Z",
                    "energyAddedKwh": 10.0,
                    "type": "SMART",
                }
            ]
        )

        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)),
            patch.object(api, "fetch_flex_planned_dispatches", new=flex_mock),
        ):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        flex_mock.assert_called_once_with(DEVICE_ID, min_interval=15.0)
        # The dispatches are handed over as Kraken returned them, per device.
        assert result["dispatches"] == {DEVICE_ID: flex_mock.return_value}

    async def test_returns_none_on_network_error(self):
        api = _make_api()

        with patch.object(
            api,
            "_execute_graphql",
            new=AsyncMock(side_effect=OSError("network error")),
        ):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert result is None

    async def test_returns_none_when_graphql_returns_none(self):
        api = _make_api()

        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert result is None

    async def test_handles_response_without_devices_key(self):
        """Missing 'devices' in the GraphQL data should produce an empty list."""
        api = _make_api()
        raw = {
            "data": {
                "account": {
                    "id": "acc-001",
                    "ledgers": [],
                    "properties": [],
                },
                # no 'devices' key
            }
        }

        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert result is not None
        assert result["devices"] == []

    async def test_handles_critical_graphql_errors_returns_none(self):
        """A response with only top-level errors and no data should return None."""
        api = _make_api()
        raw = {
            "errors": [
                {
                    "message": "Unauthorized",
                    "extensions": {"errorCode": "KT-CT-9999"},
                }
            ]
        }

        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert result is None

    async def test_non_critical_device_errors_do_not_block_account_data(self):
        """KT-CT-4301 errors on devices/dispatches paths should not nullify the result."""
        api = _make_api()
        raw = {
            "data": {
                "account": {
                    "id": "acc-001",
                    "ledgers": [],
                    "properties": [],
                },
                "devices": [],
            },
            "errors": [
                {
                    "message": "No device found",
                    "path": ["devices"],
                    "extensions": {"errorCode": "KT-CT-4301"},
                }
            ],
        }

        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert result is not None
        assert result["account"]["id"] == "acc-001"

    async def test_flex_dispatch_exception_does_not_abort_fetch(self):
        """If fetch_flex_planned_dispatches raises, fetch_all_data should still return data."""
        api = _make_api()
        device = {"id": DEVICE_ID, "name": "Test EV", "deviceType": "ELECTRIC_VEHICLES"}
        raw = self._minimal_graphql_response(devices=[device])

        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)),
            patch.object(
                api,
                "fetch_flex_planned_dispatches",
                new=AsyncMock(side_effect=RuntimeError("dispatch API error")),
            ),
        ):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)

        assert result is not None
        assert result["dispatches"] == {}


class TestFetchAccountBundle:
    """The raw bundle the data processor turns into account data."""

    _ACCOUNT = {
        "id": "acc-001",
        "properties": [
            {
                "id": "prop-1",
                "electricitySupplyPoints": [{"id": "esp-1", "pod": "POD-1"}],
                "gasSupplyPoints": [{"id": "gsp-1", "pdr": "PDR-1"}],
            }
        ],
    }

    @staticmethod
    def _api_with(base, **returns):
        api = _make_api()
        api.fetch_all_data = AsyncMock(return_value=base)
        for name in (
            "fetch_bills",
            "fetch_electricity_measurements",
            "fetch_electricity_daily",
            "fetch_gas_meter_readings",
        ):
            setattr(api, name, AsyncMock(return_value=returns.get(name, [name])))
        return api

    async def test_gathers_bills_and_the_readings_of_both_supply_points(self):
        base = {"account": self._ACCOUNT, "devices": [], "dispatches": {}}
        api = self._api_with(base)
        stamp = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
        api.last_fetched = MagicMock(
            side_effect=lambda kind, *keys: stamp if kind == "readings" else None
        )

        bundle = await api.fetch_account_bundle(ACCOUNT_NUMBER)

        assert bundle == {
            **base,
            "bills": ["fetch_bills"],
            "electricity_measurements": ["fetch_electricity_measurements"],
            "electricity_daily": ["fetch_electricity_daily"],
            "gas_readings": ["fetch_gas_meter_readings"],
            "fetched_at": {
                "account": None,
                "readings": stamp,
                "bills": None,
                "charging_sessions": None,
            },
        }
        api.fetch_bills.assert_awaited_once_with(ACCOUNT_NUMBER)
        api.fetch_electricity_measurements.assert_awaited_once_with(
            "prop-1", "POD-1", last=_mod.ELECTRICITY_READINGS_WINDOW
        )
        api.fetch_electricity_daily.assert_awaited_once_with("prop-1", "POD-1")
        api.fetch_gas_meter_readings.assert_awaited_once_with(
            ACCOUNT_NUMBER, "PDR-1", first=_mod.GAS_READINGS_WINDOW
        )
        api.last_fetched.assert_any_call("readings", "POD-1", "PDR-1")

    async def test_requests_keep_their_order(self):
        base = {"account": self._ACCOUNT, "devices": [], "dispatches": {}}
        api = self._api_with(base)
        calls = MagicMock()
        for name in (
            "fetch_bills",
            "fetch_electricity_measurements",
            "fetch_electricity_daily",
            "fetch_gas_meter_readings",
        ):
            calls.attach_mock(getattr(api, name), name)
        await api.fetch_account_bundle(ACCOUNT_NUMBER)
        assert [call[0] for call in calls.mock_calls] == [
            "fetch_bills",
            "fetch_electricity_measurements",
            "fetch_electricity_daily",
            "fetch_gas_meter_readings",
        ]

    async def test_no_readings_are_requested_without_supply_points(self):
        base = {
            "account": {"id": "acc-001", "properties": []},
            "devices": [],
            "dispatches": {},
        }
        api = self._api_with(base)
        bundle = await api.fetch_account_bundle(ACCOUNT_NUMBER)
        assert bundle["bills"] == ["fetch_bills"]
        for key in ("electricity_measurements", "electricity_daily", "gas_readings"):
            assert key not in bundle
        api.fetch_electricity_measurements.assert_not_awaited()
        api.fetch_electricity_daily.assert_not_awaited()
        api.fetch_gas_meter_readings.assert_not_awaited()

    async def test_electricity_needs_both_the_property_and_the_pod(self):
        account = {
            "properties": [{"electricitySupplyPoints": [{"id": "esp-1", "pod": "P"}]}]
        }
        api = self._api_with({"account": account, "devices": [], "dispatches": {}})
        await api.fetch_account_bundle(ACCOUNT_NUMBER)
        api.fetch_electricity_measurements.assert_not_awaited()
        api.fetch_electricity_daily.assert_not_awaited()

    async def test_nothing_else_is_requested_without_an_account(self):
        api = self._api_with({"account": {}, "devices": [], "dispatches": {}})
        bundle = await api.fetch_account_bundle(ACCOUNT_NUMBER)
        assert "bills" not in bundle
        api.fetch_bills.assert_not_awaited()

    async def test_failed_account_query_gives_none(self):
        api = self._api_with(None)
        assert await api.fetch_account_bundle(ACCOUNT_NUMBER) is None
        api.fetch_bills.assert_not_awaited()

    async def test_agreements_reach_the_bundle_as_plain_lists(self):
        api = _make_api()
        agreement = {"id": "agr-1", "product": {"code": "X"}}
        raw = {
            "data": {
                "account": {
                    "id": "acc-001",
                    "properties": [
                        {
                            "id": "prop-1",
                            "electricitySupplyPoints": [
                                {"agreements": {"edges": [{"node": agreement}, None]}}
                            ],
                            "gasSupplyPoints": None,
                        }
                    ],
                },
                "devices": [],
            }
        }
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_all_data(ACCOUNT_NUMBER)
        (property_data,) = result["account"]["properties"]
        assert property_data["electricitySupplyPoints"][0]["agreements"] == [agreement]
        assert property_data["gasSupplyPoints"] == []


class TestRequestLayer:
    """``_request`` and friends: the ``data`` of an answer, or a typed error."""

    @staticmethod
    def _api_answering(response):
        api = _make_api()
        api._execute_graphql = AsyncMock(return_value=response)
        return api

    async def test_request_returns_the_data(self):
        api = self._api_answering({"data": {"viewer": {"id": "1"}}})
        assert await api._request("query Q", {"a": 1}) == {"viewer": {"id": "1"}}
        api._execute_graphql.assert_awaited_once_with("query Q", variables={"a": 1})

    async def test_request_without_variables(self):
        api = self._api_answering({"data": {}})
        assert await api._request("query Q") == {}
        api._execute_graphql.assert_awaited_once_with("query Q")

    @pytest.mark.parametrize("response", [{"data": None}, {}, {"data": "oops"}])
    async def test_answer_with_neither_data_nor_errors_is_no_answer(self, response):
        """A reader must fall back, not take it for an empty result."""
        api = self._api_answering(response)
        with pytest.raises(_mod.OctopusEnergyITConnectionError):
            await api._request("query Q")

    @pytest.mark.parametrize("response", [None, "oops", []])
    async def test_no_answer_raises_a_connection_error(self, response):
        api = self._api_answering(response)
        with pytest.raises(_mod.OctopusEnergyITConnectionError):
            await api._request("query Q")
        with pytest.raises(_mod.OctopusEnergyITConnectionError):
            await api._request_partial("query Q")

    async def test_errors_raise_a_request_error_with_the_kraken_code(self):
        errors = [
            {
                "message": "Too many requests.",
                "extensions": {"errorCode": "KT-CT-1199"},
            },
            {"message": "second"},
        ]
        api = self._api_answering({"data": {"devices": None}, "errors": errors})
        with pytest.raises(_mod.OctopusEnergyITRequestError) as raised:
            await api._request("query Q")
        assert raised.value.code == "KT-CT-1199"
        assert str(raised.value) == "Too many requests."
        assert raised.value.errors == errors

    @pytest.mark.parametrize(
        "errors", [[{}], [None], ["oops"], [{"extensions": None}, {"extensions": "x"}]]
    )
    async def test_error_without_code_or_message(self, errors):
        api = self._api_answering({"errors": errors})
        with pytest.raises(_mod.OctopusEnergyITRequestError) as raised:
            await api._request("query Q")
        assert raised.value.code is None
        assert str(raised.value) == "Request rejected"

    async def test_partial_request_returns_data_and_errors(self):
        errors = [{"message": "one bill is malformed"}]
        api = self._api_answering({"data": {"account": {}}, "errors": errors})
        assert await api._request_partial("query Q") == ({"account": {}}, errors)
        api = self._api_answering({"data": {"account": {}}})
        assert await api._request_partial("query Q") == ({"account": {}}, [])
        api = self._api_answering({"errors": errors})
        assert await api._request_partial("query Q") == (None, errors)

    async def test_mutate_returns_the_object_of_the_field(self):
        api = self._api_answering({"data": {"doIt": {"id": "dev"}}})
        assert await api._mutate("mutation M", {"input": {}}, "doIt") == {"id": "dev"}

    @pytest.mark.parametrize(
        "response",
        [
            {"data": {"doIt": None}},
            {"data": {"doIt": "yes"}},
            {"data": {"other": {"id": "dev"}}},
        ],
    )
    async def test_mutate_without_a_result_raises(self, response):
        api = self._api_answering(response)
        with pytest.raises(_mod.OctopusEnergyITRequestError) as raised:
            await api._mutate("mutation M", {"input": {}}, "doIt")
        assert raised.value.code is None

    async def test_mutate_with_errors_raises_the_kraken_code(self):
        api = self._api_answering(
            {
                "data": {"doIt": None},
                "errors": [{"message": "No", "extensions": {"errorCode": "KT-1"}}],
            }
        )
        with pytest.raises(_mod.OctopusEnergyITRequestError) as raised:
            await api._mutate("mutation M", {"input": {}}, "doIt")
        assert raised.value.code == "KT-1"


# ---------------------------------------------------------------------------
# format_time_to_hh_mm() static method tests
# ---------------------------------------------------------------------------


class TestFormatTimeToHhMm:
    def test_hh_mm_string_unchanged(self):
        assert OctopusEnergyIT.format_time_to_hh_mm("07:30") == "07:30"

    def test_hh_mm_ss_truncates_seconds(self):
        assert OctopusEnergyIT.format_time_to_hh_mm("07:30:45") == "07:30"

    def test_integer_hour_as_string(self):
        assert OctopusEnergyIT.format_time_to_hh_mm("5") == "05:00"

    def test_integer_hour_as_number(self):
        assert OctopusEnergyIT.format_time_to_hh_mm(5) == "05:00"

    def test_numeric_hour_out_of_range_raises(self):
        with pytest.raises(ValueError):
            OctopusEnergyIT.format_time_to_hh_mm(25)

    def test_negative_hour_raises(self):
        with pytest.raises(ValueError):
            OctopusEnergyIT.format_time_to_hh_mm(-1)

    def test_unparseable_string_raises(self):
        with pytest.raises(ValueError):
            OctopusEnergyIT.format_time_to_hh_mm("not-a-time")

    def test_12h_am_format(self):
        result = OctopusEnergyIT.format_time_to_hh_mm("07:00 AM")
        assert result == "07:00"

    def test_12h_pm_format(self):
        result = OctopusEnergyIT.format_time_to_hh_mm("01:00 PM")
        assert result == "13:00"


# ---------------------------------------------------------------------------
# flatten_connection() static method tests
# ---------------------------------------------------------------------------


class TestFlattenConnection:
    def test_relay_connection_extracted(self):
        conn = {
            "edges": [
                {"node": {"id": "1"}},
                {"node": {"id": "2"}},
            ]
        }
        result = OctopusEnergyIT.flatten_connection(conn)
        assert result == [{"id": "1"}, {"id": "2"}]

    def test_plain_list_returned_unchanged(self):
        lst = [{"id": "1"}, {"id": "2"}]
        assert OctopusEnergyIT.flatten_connection(lst) == lst

    def test_empty_edges_returns_empty_list(self):
        assert OctopusEnergyIT.flatten_connection({"edges": []}) == []

    def test_edges_with_none_node_filtered_out(self):
        conn = {
            "edges": [
                {"node": {"id": "1"}},
                {"node": None},
                None,
            ]
        }
        result = OctopusEnergyIT.flatten_connection(conn)
        assert result == [{"id": "1"}]

    def test_non_dict_non_list_returns_empty_list(self):
        assert OctopusEnergyIT.flatten_connection(None) == []
        assert OctopusEnergyIT.flatten_connection("string") == []


# ---------------------------------------------------------------------------
# fetch_accounts_with_initial_data() tests
# ---------------------------------------------------------------------------


class TestFetchAccountsWithInitialData:
    async def test_returns_accounts_list(self):
        api = _make_api()
        raw = {
            "data": {
                "viewer": {
                    "accounts": [
                        {"number": ACCOUNT_NUMBER, "ledgers": []},
                    ]
                }
            }
        }
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_accounts_with_initial_data()

        assert result == [{"number": ACCOUNT_NUMBER, "ledgers": []}]

    async def test_login_without_accounts_returns_an_empty_list(self):
        api = _make_api()
        raw = {"data": {"viewer": {"accounts": []}}}
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_accounts_with_initial_data()

        assert result == []

    async def test_graphql_errors_raise_a_connection_error(self):
        api = _make_api()
        raw = _error_response("KT-AUTH-001", "Not authorized")
        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)),
            pytest.raises(_mod.OctopusEnergyITConnectionError),
        ):
            await api.fetch_accounts_with_initial_data()

    async def test_failed_request_raises_a_connection_error(self):
        api = _make_api()
        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)),
            pytest.raises(_mod.OctopusEnergyITConnectionError),
        ):
            await api.fetch_accounts_with_initial_data()


# ---------------------------------------------------------------------------
# change_device_suspension() tests
# ---------------------------------------------------------------------------


class TestChangeDeviceSuspension:
    async def test_returns_device_id_on_success(self):
        api = _make_api()
        raw = {"data": {"updateDeviceSmartControl": {"id": DEVICE_ID}}}
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.change_device_suspension(DEVICE_ID, "SUSPEND")

        assert result == DEVICE_ID

    async def test_graphql_error_returns_none(self):
        api = _make_api()
        raw = _error_response("KT-SUSPEND-001", "Cannot suspend")
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.change_device_suspension(DEVICE_ID, "SUSPEND")

        assert result is None

    async def test_non_dict_response_returns_none(self):
        api = _make_api()
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)):
            result = await api.change_device_suspension(DEVICE_ID, "RESUME")

        assert result is None


# ---------------------------------------------------------------------------
# fetch_flex_planned_dispatches() tests
# ---------------------------------------------------------------------------


class TestFetchFlexPlannedDispatches:
    async def test_returns_dispatches_list(self):
        api = _make_api()
        raw = {
            "data": {
                "flexPlannedDispatches": [
                    {
                        "start": "2024-01-16T05:00:00Z",
                        "end": "2024-01-16T07:00:00Z",
                        "energyAddedKwh": 10.0,
                        "type": "SMART",
                    }
                ]
            }
        }
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_flex_planned_dispatches(DEVICE_ID)

        assert len(result) == 1
        assert result[0]["energyAddedKwh"] == 10.0

    async def test_empty_dispatches_returns_empty_list(self):
        api = _make_api()
        raw = {"data": {"flexPlannedDispatches": []}}
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_flex_planned_dispatches(DEVICE_ID)

        assert result == []

    async def test_graphql_error_returns_none(self):
        api = _make_api()
        raw = _error_response("KT-DISP-001", "No device found")
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=raw)):
            result = await api.fetch_flex_planned_dispatches(DEVICE_ID)

        assert result is None

    async def test_non_dict_response_returns_none(self):
        api = _make_api()
        with patch.object(api, "_execute_graphql", new=AsyncMock(return_value=None)):
            result = await api.fetch_flex_planned_dispatches(DEVICE_ID)

        assert result is None


# ---------------------------------------------------------------------------
# Failed mutations: Kraken answers data: {field: null} with errors (since
# 2026-09) or data: null. Every handler must report a failure, never crash.
# ---------------------------------------------------------------------------

_FAILURE_ERRORS = [{"message": "Refused", "extensions": {"errorCode": "KT-CT-0000"}}]


def _failure_shapes(field: str) -> list[dict]:
    return [
        {"data": {field: None}, "errors": _FAILURE_ERRORS},
        {"data": None, "errors": _FAILURE_ERRORS},
        {"data": {field: None}},
        {"data": None},
    ]


class TestMutationFailureShapes:
    @pytest.mark.parametrize("response", _failure_shapes("updateDeviceSmartControl"))
    async def test_suspension_reports_failure(self, response):
        api = _make_api()
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            assert await api.change_device_suspension(DEVICE_ID, "SUSPEND") is None

    @pytest.mark.parametrize("response", _failure_shapes("setDevicePreferences"))
    async def test_preferences_report_failure(self, response):
        api = _make_api()
        with (
            patch.object(api, "ensure_token", new=AsyncMock(return_value=True)),
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=response)),
        ):
            assert await api.set_device_preferences(DEVICE_ID, 80, "07:00") is False

    @pytest.mark.parametrize("response", _failure_shapes("updateBoostCharge"))
    async def test_boost_reports_failure(self, response):
        api = _make_api()
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            assert await api.update_boost_charge(DEVICE_ID, "BOOST") is None

    @pytest.mark.parametrize("response", _failure_shapes("submitGasSelfReading"))
    async def test_gas_reading_reports_failure(self, response):
        api = _make_api()
        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=response)),
            pytest.raises(_mod.OctopusEnergyITRequestError),
        ):
            await api.submit_gas_self_reading("00000000000000", 123)

    @pytest.mark.parametrize("response", _failure_shapes("obtainKrakenToken"))
    async def test_login_reports_failure(self, response):
        api = _make_api()
        with (
            patch.object(api, "_execute_graphql", new=AsyncMock(return_value=response)),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            assert await api.login() is False
        assert api._token_manager.token is None

    @pytest.mark.parametrize("response", _failure_shapes("obtainKrakenToken"))
    async def test_refresh_reports_failure(self, response):
        api = _make_api()
        api._token_manager.set_refresh_token("refresh-1", 3600)
        with patch.object(
            api, "_execute_graphql", new=AsyncMock(return_value=response)
        ):
            assert await api._refresh_access_token() is False
        assert api._token_manager.refresh_token is None
