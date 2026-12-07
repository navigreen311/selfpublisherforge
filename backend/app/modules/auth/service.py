"""Authentication service — business logic for registration, login, tokens,
password reset, email verification, MFA, session management, and OAuth."""

import contextlib
import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.audit import record_audit
from app.core.exceptions import AppException
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)

# Import canonical ORM models from the shared models package
from app.models.organization import Organization
from app.models.user import OAuthAccount, User, UserRole, UserSession
from app.modules.auth.oauth_providers import get_oauth_provider
from app.modules.auth.schemas import (
    MFARequiredResponse,
    MFASetupResponse,
    OAuthAuthorizationURL,
    TokenResponse,
)
from app.modules.auth.utils import (
    build_totp_uri,
    consume_backup_code,
    generate_backup_codes,
    generate_token,
    generate_token_hash,
    generate_totp_secret,
    hash_backup_code,
    token_expiry,
    verify_totp,
)

settings = get_settings()

# Max concurrent sessions per user
MAX_SESSIONS = 5


# ---------------------------------------------------------------------------
# Service functions
# ---------------------------------------------------------------------------


async def register_user(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    name: str,
    org_name: str,
) -> dict:
    """Create an organization + user, hash the password, generate an email-
    verification token, and return the user info + token pair.

    Raises AppException if the email is already taken.
    """
    # Check for existing user
    result = await db.execute(select(User).where(User.email == email))
    if result.scalar_one_or_none() is not None:
        raise AppException(
            status_code=409,
            code="EMAIL_EXISTS",
            message="A user with this email already exists.",
        )

    # Create organization
    org_id = uuid4()
    slug = _make_slug(org_name, str(org_id))
    org = Organization(id=org_id, name=org_name, slug=slug)
    db.add(org)

    # Email verification token
    raw_verify_token = generate_token()
    verify_hash = generate_token_hash(raw_verify_token)

    # Create user
    user_id = uuid4()
    user = User(
        id=user_id,
        org_id=org_id,
        email=email,
        name=name,
        password_hash=hash_password(password),
        role=UserRole.OWNER,
        email_verified=False,
        email_verify_token=verify_hash,
        email_verify_expires=token_expiry(hours=48),
    )
    db.add(user)
    await db.flush()

    # Build tokens, bound to a new session
    session_id = uuid4()
    token_data = {"sub": str(user_id), "org_id": str(org_id), "role": "owner", "sid": str(session_id)}
    access = create_access_token(token_data)
    refresh = create_refresh_token(token_data)

    # Create session
    await _create_session(db, session_id=session_id, user_id=user_id, refresh_token=refresh)

    return {
        "user": _user_dict(user),
        "tokens": TokenResponse(
            access_token=access,
            refresh_token=refresh,
            token_type="bearer",  # noqa: S106
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        ),
        "email_verify_token": raw_verify_token,
    }


async def authenticate(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    mfa_code: str | None = None,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> dict:
    """Verify credentials, optionally verify MFA, and return tokens.

    Returns either a TokenResponse dict or an MFARequiredResponse when the
    user has MFA enabled but no code was supplied.
    """
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    if user is None or not verify_password(password, user.password_hash):
        await _record_failed_login(
            db,
            user=user,
            email=email,
            reason="unknown_email" if user is None else "bad_password",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        raise AppException(
            status_code=401,
            code="INVALID_CREDENTIALS",
            message="Invalid email or password.",
        )

    # Checked only after the password, so it reveals nothing to a guesser.
    if not user.is_active or user.deleted_at is not None:
        await _record_failed_login(
            db, user=user, email=email, reason="inactive", ip_address=ip_address, user_agent=user_agent
        )
        raise AppException(
            status_code=401,
            code="ACCOUNT_INACTIVE",
            message="This account is inactive.",
        )

    # MFA check
    if user.mfa_enabled:
        if not mfa_code:
            # Issue a short-lived MFA token so the client can retry with code
            mfa_token = create_access_token(
                {"sub": str(user.id), "purpose": "mfa"},
                expires_delta=timedelta(minutes=5),
            )
            return {
                "mfa_required": MFARequiredResponse(mfa_required=True, mfa_token=mfa_token),
            }
        if not _verify_mfa(user, mfa_code):
            await _record_failed_login(
                db, user=user, email=email, reason="bad_mfa_code", ip_address=ip_address, user_agent=user_agent
            )
            raise AppException(
                status_code=401,
                code="INVALID_MFA_CODE",
                message="Invalid MFA code.",
            )

    session_id = uuid4()
    token_data = _token_claims(user, session_id)
    access = create_access_token(token_data)
    refresh = create_refresh_token(token_data)

    # A successful sign-in ends the run of consecutive failures.
    user.failed_login_count = 0

    await _create_session(
        db,
        session_id=session_id,
        user_id=user.id,
        refresh_token=refresh,
        user_agent=user_agent,
        ip_address=ip_address,
    )
    await record_audit(
        db,
        actor_user_id=user.id,
        org_id=user.org_id,
        action="auth.login",
        target_type="user_session",
        target_id=session_id,
        metadata={"method": "password", "mfa": bool(user.mfa_enabled)},
        ip=ip_address,
    )

    return {
        "user": _user_dict(user),
        "tokens": TokenResponse(
            access_token=access,
            refresh_token=refresh,
            token_type="bearer",  # noqa: S106
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        ),
    }


async def refresh_access_token(db: AsyncSession, *, refresh_token: str) -> TokenResponse:
    """Validate a refresh token against its session and issue a new pair.

    The refresh token must be bound to a session (``sid``) that belongs to
    its subject, is not revoked or expired, and whose current refresh-token
    hash matches — refresh tokens rotate, so presenting a superseded one
    means it was copied. In that case the whole session is revoked.

    Claims for the new tokens are rebuilt from the user row, so a role
    change or deactivation applies at the next refresh at the latest.
    """
    try:
        payload = decode_token(refresh_token)
    except ValueError:
        raise AppException(status_code=401, code="INVALID_TOKEN", message="Invalid refresh token.") from None

    if payload.get("type") != "refresh":
        raise AppException(status_code=401, code="INVALID_TOKEN", message="Token is not a refresh token.")

    try:
        user_id = UUID(str(payload.get("sub")))
        session_id = UUID(str(payload.get("sid")))
    except ValueError:
        # Includes refresh tokens minted before sessions were bound into
        # tokens (no `sid`): they cannot be revoked, so they are not honoured.
        raise AppException(
            status_code=401, code="SESSION_EXPIRED", message="Session expired or invalid. Please sign in again."
        ) from None

    now = datetime.now(UTC)
    result = await db.execute(
        select(UserSession).where(
            UserSession.id == session_id,
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
            UserSession.deleted_at.is_(None),
            UserSession.expires_at > now,
        )
    )
    session = result.scalar_one_or_none()
    if session is None:
        raise AppException(status_code=401, code="SESSION_EXPIRED", message="Session expired or invalid.")

    if session.refresh_token_hash != generate_token_hash(refresh_token):
        # A rotated-out refresh token for a live session: treat as theft.
        session.revoked_at = now
        await db.flush()
        raise AppException(status_code=401, code="SESSION_REVOKED", message="Session has been revoked.")

    user_result = await db.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one_or_none()
    if user is None or not user.is_active or user.deleted_at is not None:
        session.revoked_at = now
        await db.flush()
        raise AppException(status_code=401, code="ACCOUNT_INACTIVE", message="This account is inactive.")

    token_data = _token_claims(user, session_id)
    new_access = create_access_token(token_data)
    new_refresh = create_refresh_token(token_data)

    # Rotate refresh token in session
    session.refresh_token_hash = generate_token_hash(new_refresh)
    session.expires_at = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    session.last_active_at = now
    await db.flush()

    return TokenResponse(
        access_token=new_access,
        refresh_token=new_refresh,
        token_type="bearer",  # noqa: S106
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


async def logout(db: AsyncSession, *, refresh_token: str) -> None:
    """Revoke the session associated with the given refresh token.

    The row is kept (with ``revoked_at`` set) rather than deleted, so the
    access tokens bound to it stop working immediately and the login still
    shows in the user's history.
    """
    token_hash = generate_token_hash(refresh_token)
    result = await db.execute(
        update(UserSession)
        .where(UserSession.refresh_token_hash == token_hash, UserSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
        .returning(UserSession.id, UserSession.user_id)
    )
    revoked = result.first()
    if revoked is not None:
        org_id = (await db.execute(select(User.org_id).where(User.id == revoked.user_id))).scalar_one_or_none()
        await record_audit(
            db,
            actor_user_id=revoked.user_id,
            org_id=org_id,
            action="auth.logout",
            target_type="user_session",
            target_id=revoked.id,
        )
    await db.flush()


async def forgot_password(db: AsyncSession, *, email: str) -> str | None:
    """Generate a password-reset token and store its hash on the user.

    Returns the raw token so the caller (router) can send it via email.
    Returns *None* if the email is not found (to prevent enumeration the
    router should still return 200).
    """
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None:
        return None

    raw_token = generate_token()
    user.password_reset_token = generate_token_hash(raw_token)
    user.password_reset_expires = token_expiry(hours=1)
    await db.flush()
    return raw_token


async def reset_password(db: AsyncSession, *, token: str, new_password: str) -> None:
    """Reset the user's password given a valid reset token.

    Also invalidates all existing sessions (security best practice).
    """
    token_hash = generate_token_hash(token)
    result = await db.execute(
        select(User).where(
            User.password_reset_token == token_hash,
            User.password_reset_expires > datetime.now(UTC),
        )
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise AppException(status_code=400, code="INVALID_TOKEN", message="Invalid or expired reset token.")

    user.password_hash = hash_password(new_password)
    user.password_reset_token = None
    user.password_reset_expires = None
    await db.flush()

    # Invalidate all sessions on password change
    await db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    await db.flush()


async def verify_email(db: AsyncSession, *, token: str) -> None:
    """Mark a user's email as verified."""
    token_hash = generate_token_hash(token)
    result = await db.execute(
        select(User).where(
            User.email_verify_token == token_hash,
            User.email_verify_expires > datetime.now(UTC),
        )
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise AppException(status_code=400, code="INVALID_TOKEN", message="Invalid or expired verification token.")

    user.email_verified = True
    user.email_verify_token = None
    user.email_verify_expires = None
    await db.flush()


async def setup_mfa(db: AsyncSession, *, user_id: UUID) -> MFASetupResponse:
    """Generate a TOTP secret and backup codes for the user."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found.")
    if user.mfa_enabled:
        raise AppException(status_code=400, code="MFA_ALREADY_ENABLED", message="MFA is already enabled.")

    secret = generate_totp_secret()
    backup_codes = generate_backup_codes()

    # Store hashes of backup codes so raw codes are never persisted
    user.mfa_secret = secret
    user.mfa_backup_codes = ",".join(hash_backup_code(c) for c in backup_codes)
    # MFA is *not* enabled until the user verifies with a code via /mfa/verify
    await db.flush()

    otpauth_uri = build_totp_uri(secret, user.email)

    return MFASetupResponse(secret=secret, otpauth_uri=otpauth_uri, qr_code_url=otpauth_uri, backup_codes=backup_codes)


async def verify_mfa_setup(db: AsyncSession, *, user_id: UUID, code: str) -> None:
    """Verify a TOTP code to finalize MFA setup (enable MFA on the account)."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found.")
    if user.mfa_enabled:
        raise AppException(status_code=400, code="MFA_ALREADY_ENABLED", message="MFA is already enabled.")
    if not user.mfa_secret:
        raise AppException(
            status_code=400, code="MFA_NOT_SETUP", message="MFA has not been set up. Call /mfa/setup first."
        )

    if not verify_totp(user.mfa_secret, code):
        raise AppException(status_code=400, code="INVALID_MFA_CODE", message="Invalid TOTP code.")

    user.mfa_enabled = True
    await db.flush()
    await record_audit(
        db,
        actor_user_id=user.id,
        org_id=user.org_id,
        action="auth.mfa_enabled",
        target_type="user",
        target_id=user.id,
    )


async def disable_mfa(
    db: AsyncSession,
    *,
    user_id: UUID,
    password: str,
    code: str | None,
    ip_address: str | None = None,
) -> None:
    """Disable MFA. Requires the current password **and** a current MFA code.

    ``code`` is a TOTP code or an unused backup code. Both settings
    (``POST /settings/security/disable-2fa``) and ``POST /auth/mfa/disable``
    come here, so the rule cannot drift between them.

    Raises 401 INVALID_PASSWORD / INVALID_MFA_CODE, 400 MFA_NOT_ENABLED.
    """
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found.")
    if not user.mfa_enabled:
        raise AppException(status_code=400, code="MFA_NOT_ENABLED", message="MFA is not enabled.")
    if not verify_password(password, user.password_hash):
        raise AppException(status_code=401, code="INVALID_PASSWORD", message="Incorrect password.")
    if not code or not _verify_mfa(user, code.strip()):
        raise AppException(
            status_code=401,
            code="INVALID_MFA_CODE",
            message="A current authenticator code (or a backup code) is required to turn off MFA.",
        )

    user.mfa_enabled = False
    user.mfa_secret = None
    user.mfa_backup_codes = None
    await db.flush()
    await record_audit(
        db,
        actor_user_id=user.id,
        org_id=user.org_id,
        action="auth.mfa_disabled",
        target_type="user",
        target_id=user.id,
        ip=ip_address,
    )


# ---------------------------------------------------------------------------
# OAuth state management (CSRF protection)
# ---------------------------------------------------------------------------
#
# The state a provider echoes back is stored in Redis with a TTL, not in this
# process's memory: with more than one API worker the callback usually lands
# on a different process from the one that issued the state, and an in-memory
# dict there has never heard of it (and grew without bound besides).
#
# There is deliberately no in-memory fallback. If Redis is unreachable, OAuth
# start is refused with 503 and a clear message, because a state that only one
# worker knows about fails at random later, which is worse.

OAUTH_STATE_TTL_SECONDS = 600
_OAUTH_STATE_KEY_PREFIX = "spf:oauth_state:"


class OAuthStateStoreUnavailable(Exception):
    """Redis could not be reached to store or check an OAuth state."""


def _oauth_state_redis() -> Any:
    """A Redis client for OAuth state (a seam: tests substitute a fake)."""
    import redis.asyncio as aioredis

    return aioredis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_timeout=2.0,
        socket_connect_timeout=2.0,
    )


async def _close_quietly(client: Any) -> None:
    closer = getattr(client, "aclose", None) or getattr(client, "close", None)
    if closer is not None:
        with contextlib.suppress(Exception):
            await closer()


async def _store_oauth_state(state: str, provider: str) -> None:
    """Remember ``state`` for ``provider`` for OAUTH_STATE_TTL_SECONDS (one use)."""
    client = _oauth_state_redis()
    try:
        stored = await client.set(_OAUTH_STATE_KEY_PREFIX + state, provider, ex=OAUTH_STATE_TTL_SECONDS, nx=True)
    except Exception as exc:  # redis.RedisError, OSError, timeouts
        raise OAuthStateStoreUnavailable(str(exc)) from exc
    finally:
        await _close_quietly(client)
    if not stored:
        # 256 bits of randomness colliding means something is badly wrong.
        raise OAuthStateStoreUnavailable("state already exists")


async def _take_oauth_state(state: str) -> str | None:
    """Atomically read and delete a stored state; None if absent or expired."""
    client = _oauth_state_redis()
    key = _OAUTH_STATE_KEY_PREFIX + state
    try:
        async with client.pipeline(transaction=True) as pipe:
            pipe.get(key)
            pipe.delete(key)
            value, _deleted = await pipe.execute()
    except Exception as exc:
        raise OAuthStateStoreUnavailable(str(exc)) from exc
    finally:
        await _close_quietly(client)
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


async def _validate_oauth_state(state: str | None, provider: str) -> None:
    """Validate and consume the OAuth ``state`` (CSRF protection).

    Raises AppException 400 if the state is missing, unknown, expired, already
    used, or was issued for another provider; 503 if Redis is unreachable.
    """
    if not state:
        raise AppException(
            status_code=400,
            code="OAUTH_INVALID_STATE",
            message="Missing state parameter. CSRF validation failed.",
        )
    if len(state) > 256:
        raise AppException(
            status_code=400,
            code="OAUTH_INVALID_STATE",
            message="Invalid state parameter. CSRF validation failed.",
        )

    try:
        stored = await _take_oauth_state(state)
    except OAuthStateStoreUnavailable as exc:
        raise _oauth_unavailable() from exc

    if stored is None:
        # Unknown, already used, or past its TTL: Redis cannot tell them apart.
        raise AppException(
            status_code=400,
            code="OAUTH_INVALID_STATE",
            message="Invalid or expired state parameter. Please start sign-in again.",
        )
    if stored != provider:
        raise AppException(
            status_code=400,
            code="OAUTH_INVALID_STATE",
            message="State parameter provider mismatch.",
        )


def _oauth_unavailable() -> AppException:
    return AppException(
        status_code=503,
        code="OAUTH_UNAVAILABLE",
        message=(
            "Social sign-in is temporarily unavailable (the session store cannot be reached). "
            "Please sign in with email and password, or try again in a few minutes."
        ),
    )


# ---------------------------------------------------------------------------
# OAuth — Generic provider handling
# ---------------------------------------------------------------------------


async def generate_oauth_auth_url(provider_name: str) -> OAuthAuthorizationURL:
    """Build an OAuth authorization URL for the specified provider.

    Args:
        provider_name: The provider name ('google' or 'github')

    Returns:
        OAuthAuthorizationURL with the authorization URL and provider name

    Raises:
        AppException: If provider is not configured or invalid
    """
    provider = get_oauth_provider(provider_name)
    state = provider.generate_state()
    url = provider.get_authorization_url(state)

    # Store state for CSRF validation (Redis, TTL). No Redis, no OAuth start.
    try:
        await _store_oauth_state(state, provider_name)
    except OAuthStateStoreUnavailable as exc:
        raise _oauth_unavailable() from exc

    return OAuthAuthorizationURL(authorization_url=url, provider=provider_name)


async def generate_google_auth_url() -> OAuthAuthorizationURL:
    """Build the Google OAuth2 authorization URL.

    Raises AppException(501) when Google OAuth is not configured.
    """
    return await generate_oauth_auth_url("google")


async def handle_oauth_callback(
    db: AsyncSession,
    *,
    provider_name: str,
    code: str,
    state: str | None = None,
) -> dict:
    """Generic OAuth callback handler for any provider.

    Args:
        db: Database session
        provider_name: The provider name ('google' or 'github')
        code: Authorization code from the provider
        state: CSRF state parameter from the provider

    Returns:
        dict with 'user' and 'tokens' keys

    Raises:
        AppException: If authentication fails or state is invalid
    """
    # 1. Validate CSRF state
    await _validate_oauth_state(state, provider_name)

    # 2. Get provider instance
    provider = get_oauth_provider(provider_name)

    # 3. Exchange code for tokens
    tokens = await provider.exchange_code(code)

    # 4. Get user info
    user_info = await provider.get_user_info(tokens.access_token)

    # 5. Find or create user + link OAuth account
    return await _find_or_create_oauth_user(
        db,
        provider=provider_name,
        provider_user_id=user_info.provider_user_id,
        email=user_info.email,
        name=user_info.name,
        avatar_url=user_info.avatar_url,
        oauth_access_token=tokens.access_token,
        oauth_refresh_token=tokens.refresh_token,
    )


async def handle_google_callback(
    db: AsyncSession,
    *,
    code: str,
    state: str | None = None,
) -> dict:
    """Exchange the Google authorization code for tokens, fetch the user
    profile, find-or-create the local user, link the OAuth account, and
    return JWT tokens.
    """
    return await handle_oauth_callback(
        db,
        provider_name="google",
        code=code,
        state=state,
    )


# ---------------------------------------------------------------------------
# OAuth — GitHub
# ---------------------------------------------------------------------------


async def generate_github_auth_url() -> OAuthAuthorizationURL:
    """Build the GitHub OAuth authorization URL.

    Raises AppException(501) when GitHub OAuth is not configured.
    """
    return await generate_oauth_auth_url("github")


async def handle_github_callback(
    db: AsyncSession,
    *,
    code: str,
    state: str | None = None,
) -> dict:
    """Exchange the GitHub authorization code for tokens, fetch the user
    profile, find-or-create the local user, link the OAuth account, and
    return JWT tokens.
    """
    return await handle_oauth_callback(
        db,
        provider_name="github",
        code=code,
        state=state,
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def unknown_email_digest(email: str) -> str:
    """HMAC-SHA256 of a normalised email, keyed by a server secret.

    A plain SHA-256 of an address is linkable by anyone who can guess the
    address (hash it and compare), including the old address of a user whose
    data was erased. Keyed by a key derived from ``SECRET_KEY`` (domain
    separated, so the digest key is never the signing key itself), equal
    inputs still give equal digests on this deployment -- repeated probing
    stays visible -- but nobody without the secret can test a guess.
    """
    secret = get_settings().SECRET_KEY.encode("utf-8")
    key = hmac.new(secret, b"auth.login_failed.unknown_email.v1", hashlib.sha256).digest()
    return hmac.new(key, email.strip().lower().encode("utf-8"), hashlib.sha256).hexdigest()


async def _record_failed_login(
    db: AsyncSession,
    *,
    user: User | None,
    email: str,
    reason: str,
    ip_address: str | None,
    user_agent: str | None,
) -> None:
    """Count the failure on the user and append ``auth.login_failed`` to the audit log.

    Committed here, because the caller is about to raise and ``get_db`` does
    not commit a request that ends in an error: without this the record would
    roll back with it. For an unknown email only a keyed HMAC of the
    normalised address is kept (``unknown_email_digest``), so the log shows
    repeated probing without storing whatever was typed.
    """
    metadata: dict[str, Any] = {"reason": reason}
    if user_agent:
        metadata["user_agent"] = user_agent[:256]
    if user is not None:
        user.failed_login_count = (user.failed_login_count or 0) + 1
        user.last_failed_login_at = datetime.now(UTC)
        metadata["failed_login_count"] = user.failed_login_count
    else:
        metadata["email_hmac"] = unknown_email_digest(email)
    await record_audit(
        db,
        actor_user_id=user.id if user is not None else None,
        org_id=user.org_id if user is not None else None,
        action="auth.login_failed",
        target_type="user" if user is not None else None,
        target_id=user.id if user is not None else None,
        metadata=metadata,
        ip=ip_address,
    )
    await db.commit()


def _token_claims(user: User, session_id: UUID) -> dict:
    """The claims every access/refresh token carries, from the user row."""
    role_value = user.role.value if isinstance(user.role, UserRole) else str(user.role)
    return {"sub": str(user.id), "org_id": str(user.org_id), "role": role_value, "sid": str(session_id)}


async def _create_session(
    db: AsyncSession,
    *,
    session_id: UUID,
    user_id: UUID,
    refresh_token: str,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> UserSession:
    """Create a new session row, enforcing the max-sessions cap.

    ``session_id`` is chosen by the caller because it is already embedded
    (as ``sid``) in the tokens being issued for this session.
    """
    # Count existing sessions
    count_result = await db.execute(select(func.count()).select_from(UserSession).where(UserSession.user_id == user_id))
    count = count_result.scalar() or 0

    if count >= MAX_SESSIONS:
        # Evict: already-revoked rows first, then the oldest live ones.
        # Deleting a row invalidates any token still bound to it.
        oldest = await db.execute(
            select(UserSession)
            .where(UserSession.user_id == user_id)
            .order_by(UserSession.revoked_at.is_(None).asc(), UserSession.created_at.asc())
            .limit(count - MAX_SESSIONS + 1)
        )
        for old_session in oldest.scalars().all():
            await db.delete(old_session)
        await db.flush()

    session = UserSession(
        id=session_id,
        user_id=user_id,
        refresh_token_hash=generate_token_hash(refresh_token),
        user_agent=user_agent,
        ip_address=ip_address,
        last_active_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    )
    db.add(session)
    await db.flush()
    return session


async def _find_or_create_oauth_user(
    db: AsyncSession,
    *,
    provider: str,
    provider_user_id: str,
    email: str,
    name: str,
    avatar_url: str | None = None,
    oauth_access_token: str | None = None,
    oauth_refresh_token: str | None = None,
) -> dict:
    """Shared logic for all OAuth providers.

    1. Check if an OAuthAccount already exists for (provider, provider_user_id).
       If so, load the linked user and issue tokens.
    2. Otherwise, check if a User with the same email exists.
       If so, link a new OAuthAccount to that user.
    3. Otherwise, create a brand-new Organization + User + OAuthAccount.

    Returns the same dict shape as ``register_user`` / ``authenticate``.
    """
    # --- Check for existing OAuth link ---
    result = await db.execute(
        select(OAuthAccount).where(
            OAuthAccount.provider == provider,
            OAuthAccount.provider_user_id == provider_user_id,
        )
    )
    oauth_account = result.scalar_one_or_none()

    if oauth_account is not None:
        # Update stored tokens
        oauth_account.access_token = oauth_access_token
        if oauth_refresh_token:
            oauth_account.refresh_token = oauth_refresh_token
        oauth_account.provider_email = email
        if avatar_url:
            oauth_account.avatar_url = avatar_url
        await db.flush()

        # Load user
        user_result = await db.execute(select(User).where(User.id == oauth_account.user_id))
        user = user_result.scalar_one_or_none()
        if user is None:
            raise AppException(
                status_code=404,
                code="USER_NOT_FOUND",
                message="Linked user account not found.",
            )
        return await _issue_oauth_tokens(db, user)

    # --- Check for existing user with same email ---
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()  # type: ignore[assignment]

    if user is not None:
        # Link new OAuth account to existing user
        oauth_account = OAuthAccount(
            id=uuid4(),
            user_id=user.id,
            provider=provider,
            provider_user_id=provider_user_id,
            provider_email=email,
            access_token=oauth_access_token,
            refresh_token=oauth_refresh_token,
            avatar_url=avatar_url,
        )
        db.add(oauth_account)
        if avatar_url and not user.avatar_url:
            user.avatar_url = avatar_url
        await db.flush()
        return await _issue_oauth_tokens(db, user)

    # --- Create new organization + user + OAuth account ---
    org_id = uuid4()
    slug = _make_slug(name, str(org_id))
    org = Organization(id=org_id, name=f"{name}'s Workspace", slug=slug)
    db.add(org)

    user_id = uuid4()
    user = User(
        id=user_id,
        org_id=org_id,
        email=email,
        name=name,
        password_hash=hash_password(secrets.token_urlsafe(32)),  # random password for OAuth-only users
        role=UserRole.OWNER,
        email_verified=True,  # OAuth emails are already verified by the provider
        avatar_url=avatar_url,
    )
    db.add(user)

    oauth_account = OAuthAccount(
        id=uuid4(),
        user_id=user_id,
        provider=provider,
        provider_user_id=provider_user_id,
        provider_email=email,
        access_token=oauth_access_token,
        refresh_token=oauth_refresh_token,
        avatar_url=avatar_url,
    )
    db.add(oauth_account)
    await db.flush()

    return await _issue_oauth_tokens(db, user)


async def _issue_oauth_tokens(db: AsyncSession, user: User) -> dict:
    """Issue JWT access and refresh tokens for an OAuth-authenticated user."""
    if not user.is_active or user.deleted_at is not None:
        raise AppException(status_code=401, code="ACCOUNT_INACTIVE", message="This account is inactive.")
    session_id = uuid4()
    token_data = _token_claims(user, session_id)
    access = create_access_token(token_data)
    refresh = create_refresh_token(token_data)

    await _create_session(db, session_id=session_id, user_id=user.id, refresh_token=refresh)
    await record_audit(
        db,
        actor_user_id=user.id,
        org_id=user.org_id,
        action="auth.login",
        target_type="user_session",
        target_id=session_id,
        metadata={"method": "oauth"},
    )

    return {
        "user": _user_dict(user),
        "tokens": TokenResponse(
            access_token=access,
            refresh_token=refresh,
            token_type="bearer",  # noqa: S106
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        ),
    }


def _user_dict(user: User) -> dict:
    """Serialize a User ORM instance to a plain dict."""
    role_value = user.role.value if isinstance(user.role, UserRole) else str(user.role)
    return {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "org_id": str(user.org_id),
        "role": role_value,
        "email_verified": user.email_verified,
        "mfa_enabled": user.mfa_enabled,
    }


def _make_slug(org_name: str, org_id: str) -> str:
    """Generate a URL-safe slug from an organization name, appending a short
    UUID suffix to avoid collisions."""
    base = re.sub(r"[^a-z0-9]+", "-", org_name.lower()).strip("-")
    suffix = org_id[:8]
    return f"{base}-{suffix}" if base else suffix


def _verify_mfa(user: User, code: str) -> bool:
    """Check a TOTP code or a backup code for the user."""
    # Try TOTP first
    if verify_totp(user.mfa_secret, code):  # type: ignore[arg-type]
        return True

    # Try backup codes (one-time: a match removes it)
    matched, remaining = consume_backup_code(user.mfa_backup_codes, code)
    if matched:
        user.mfa_backup_codes = remaining
        return True

    return False
