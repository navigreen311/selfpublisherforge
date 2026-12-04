"""P-01 (T-045): OAuth state lives in Redis with a TTL, and the social-login
callback flow works end to end through the HTTP routes.

On main the state lived in a per-process dict (``service._oauth_states``):
these tests fail there because nothing is ever written to Redis, the start
route never refuses when Redis is down, and the callback accepts a state that
only exists in the process that issued it.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select

from app.core.exceptions import AppException
from app.models.platform import PlatformAuditLog
from app.models.user import OAuthAccount, User, UserSession
from app.modules.auth import service
from app.modules.auth.oauth_providers import OAuthTokens, OAuthUserInfo

# ---------------------------------------------------------------------------
# A minimal in-memory Redis: SET NX EX, a GET+DELETE transaction, TTL by clock
# ---------------------------------------------------------------------------


class FakeRedis:
    """The subset of redis.asyncio.Redis the OAuth state store uses."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.data: dict[str, tuple[str, float | None]] = {}
        self.set_calls: list[dict] = []
        self.closed = 0

    def _live(self, key: str) -> str | None:
        item = self.data.get(key)
        if item is None:
            return None
        value, expires = item
        if expires is not None and self.clock() >= expires:
            del self.data[key]
            return None
        return value

    async def set(self, key, value, ex=None, nx=False):
        self.set_calls.append({"key": key, "value": value, "ex": ex, "nx": nx})
        if nx and self._live(key) is not None:
            return None
        self.data[key] = (value, self.clock() + ex if ex else None)
        return True

    def pipeline(self, transaction=True):
        return _FakePipeline(self)

    async def aclose(self):
        self.closed += 1


class _FakePipeline:
    def __init__(self, redis: FakeRedis):
        self.redis = redis
        self.ops: list[tuple[str, str]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, key):
        self.ops.append(("get", key))

    def delete(self, key):
        self.ops.append(("delete", key))

    async def execute(self):
        out = []
        for op, key in self.ops:
            if op == "get":
                out.append(self.redis._live(key))
            else:
                out.append(1 if self.redis.data.pop(key, None) is not None else 0)
        return out


class DownRedis:
    """Redis that cannot be reached."""

    async def set(self, *a, **k):
        raise ConnectionError("Error 111 connecting to localhost:6379. Connection refused.")

    def pipeline(self, transaction=True):
        raise ConnectionError("Error 111 connecting to localhost:6379. Connection refused.")

    async def aclose(self):
        pass


@pytest.fixture
def fake_redis(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(service, "_oauth_state_redis", lambda: redis)
    return redis


@pytest.fixture
def google_configured():
    with patch("app.modules.auth.oauth_providers.get_settings") as s:
        s.return_value.GOOGLE_CLIENT_ID = "gid"
        s.return_value.GOOGLE_CLIENT_SECRET = "gsecret"
        s.return_value.GOOGLE_REDIRECT_URI = "http://localhost:3000/oauth/callback"
        s.return_value.GITHUB_CLIENT_ID = "hid"
        s.return_value.GITHUB_CLIENT_SECRET = "hsecret"
        s.return_value.GITHUB_REDIRECT_URI = "http://localhost:3000/oauth/callback"
        yield s


def _state_of(url: str) -> str:
    return parse_qs(urlparse(url).query)["state"][0]


# ---------------------------------------------------------------------------
# Redis round trip and expiry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_url_stores_state_in_redis_with_ttl(fake_redis, google_configured):
    result = await service.generate_google_auth_url()
    state = _state_of(result.authorization_url)

    assert fake_redis.set_calls == [
        {
            "key": f"spf:oauth_state:{state}",
            "value": "google",
            "ex": service.OAUTH_STATE_TTL_SECONDS,
            "nx": True,
        }
    ]
    assert service.OAUTH_STATE_TTL_SECONDS == 600
    # Validation consumes it: a second use is refused.
    await service._validate_oauth_state(state, "google")
    with pytest.raises(AppException) as exc:
        await service._validate_oauth_state(state, "google")
    assert exc.value.code == "OAUTH_INVALID_STATE"
    # No in-process store is left behind.
    assert not hasattr(service, "_oauth_states")


@pytest.mark.asyncio
async def test_state_expires_after_ttl(monkeypatch):
    now = [1000.0]
    redis = FakeRedis(clock=lambda: now[0])
    monkeypatch.setattr(service, "_oauth_state_redis", lambda: redis)

    await service._store_oauth_state("s-expiring", "google")
    now[0] += service.OAUTH_STATE_TTL_SECONDS + 1

    with pytest.raises(AppException) as exc:
        await service._validate_oauth_state("s-expiring", "google")
    assert exc.value.status_code == 400
    assert exc.value.code == "OAUTH_INVALID_STATE"


@pytest.mark.asyncio
async def test_state_still_valid_just_before_ttl(monkeypatch):
    now = [1000.0]
    redis = FakeRedis(clock=lambda: now[0])
    monkeypatch.setattr(service, "_oauth_state_redis", lambda: redis)

    await service._store_oauth_state("s-fresh", "github")
    now[0] += service.OAUTH_STATE_TTL_SECONDS - 1
    await service._validate_oauth_state("s-fresh", "github")


@pytest.mark.asyncio
async def test_state_provider_mismatch_is_refused(fake_redis):
    await service._store_oauth_state("s-google", "google")
    with pytest.raises(AppException) as exc:
        await service._validate_oauth_state("s-google", "github")
    assert exc.value.code == "OAUTH_INVALID_STATE"


@pytest.mark.asyncio
async def test_state_from_another_process_is_honoured(fake_redis, google_configured):
    """The point of Redis: the callback may land on a different worker.

    A second, independent client object (as another process would build)
    sees the state the first one stored.
    """
    result = await service.generate_google_auth_url()
    state = _state_of(result.authorization_url)
    shared = fake_redis.data
    other_process = FakeRedis()
    other_process.data = shared
    with patch.object(service, "_oauth_state_redis", lambda: other_process):
        await service._validate_oauth_state(state, "google")


@pytest.mark.asyncio
async def test_redis_down_refuses_oauth_start_with_clear_error(monkeypatch, google_configured):
    monkeypatch.setattr(service, "_oauth_state_redis", lambda: DownRedis())
    with pytest.raises(AppException) as exc:
        await service.generate_google_auth_url()
    assert exc.value.status_code == 503
    assert exc.value.code == "OAUTH_UNAVAILABLE"
    assert "email and password" in exc.value.message


@pytest.mark.asyncio
async def test_redis_down_at_callback_is_503_not_a_login(monkeypatch, db_session):
    monkeypatch.setattr(service, "_oauth_state_redis", lambda: DownRedis())
    with pytest.raises(AppException) as exc:
        await service.handle_google_callback(db_session, code="c", state="whatever")
    assert exc.value.status_code == 503


# ---------------------------------------------------------------------------
# HTTP flow, as the fixed frontend drives it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_social_login_flow_through_routes(client, db_session, fake_redis, google_configured):
    """GET /oauth/google (JSON) -> provider -> GET /oauth/google/callback?code&state -> tokens.

    This is the sequence frontend/src/hooks/use-auth.ts now performs: it
    fetches the authorization URL as JSON and navigates the browser to it, and
    the /oauth/callback page calls the GET callback route with code + state.
    """
    start = await client.get("/api/v1/auth/oauth/google")
    assert start.status_code == 200, start.text
    body = start.json()
    assert body["provider"] == "google"
    state = _state_of(body["authorization_url"])

    tokens = OAuthTokens(access_token="g-at", refresh_token="g-rt")
    info = OAuthUserInfo(provider_user_id="g-123", email="flow@example.com", name="Flow User", avatar_url=None)
    with (
        patch("app.modules.auth.oauth_providers.GoogleOAuth.exchange_code", AsyncMock(return_value=tokens)),
        patch("app.modules.auth.oauth_providers.GoogleOAuth.get_user_info", AsyncMock(return_value=info)),
    ):
        cb = await client.get("/api/v1/auth/oauth/google/callback", params={"code": "auth-code", "state": state})
    assert cb.status_code == 200, cb.text
    data = cb.json()
    assert data["user"]["email"] == "flow@example.com"
    access = data["tokens"]["access_token"]

    # The issued token is a real session token: it authenticates.
    me = await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {access}"})
    assert me.status_code == 200, me.text

    user = (await db_session.execute(select(User).where(User.email == "flow@example.com"))).scalar_one()
    assert (await db_session.execute(select(OAuthAccount).where(OAuthAccount.user_id == user.id))).scalar_one()
    sessions = (
        await db_session.execute(select(func.count()).select_from(UserSession).where(UserSession.user_id == user.id))
    ).scalar()
    assert sessions == 1
    logins = (
        await db_session.execute(
            select(func.count())
            .select_from(PlatformAuditLog)
            .where(PlatformAuditLog.actor_user_id == user.id, PlatformAuditLog.action == "auth.login")
        )
    ).scalar()
    assert logins == 1

    # Replaying the same callback (state already consumed) is refused.
    with (
        patch("app.modules.auth.oauth_providers.GoogleOAuth.exchange_code", AsyncMock(return_value=tokens)),
        patch("app.modules.auth.oauth_providers.GoogleOAuth.get_user_info", AsyncMock(return_value=info)),
    ):
        replay = await client.get("/api/v1/auth/oauth/google/callback", params={"code": "auth-code", "state": state})
    assert replay.status_code == 400


@pytest.mark.asyncio
async def test_callback_with_forged_state_is_refused(client, fake_redis):
    resp = await client.get("/api/v1/auth/oauth/github/callback", params={"code": "x", "state": "forged"})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_oauth_start_route_503_when_redis_down(client, monkeypatch, google_configured):
    monkeypatch.setattr(service, "_oauth_state_redis", lambda: DownRedis())
    resp = await client.get("/api/v1/auth/oauth/google")
    assert resp.status_code == 503
