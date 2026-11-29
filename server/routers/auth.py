"""
Authentication router: register, login, refresh tokens, get current user.
Includes role-based access control dependencies.
"""

import hashlib
import logging
import secrets
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
import jwt
from jwt import PyJWTError as JWTError
import bcrypt
from fastapi.security import OAuth2PasswordBearer
from starlette.routing import compile_path

from database import get_db
from config import settings
from models.api_key import ApiKey
from models.invite import Invite
from models.refresh_token import RefreshToken
from models.user import User, ROLE_HIERARCHY
from schemas import (
    AccountDelete, ApiKeyCreate, ApiKeyCreateResponse, ApiKeyResponse, UserCreate, UserLogin, UserResponse, UserUpdateRequest,
    TokenResponse, TokenRefresh, PasswordChange, LogoutRequest, LogoutResponse,
    MediaTokenResponse, MediaTokenBatchRequest, MediaTokenBatchResponse,
    InviteCreateResponse, InviteResponse, RegistrationModeResponse,
    RegistrationResponse,
)
from rate_limit import (
    failed_logins,
    failed_password_changes,
    failed_refreshes,
    limiter,
    registration_attempts,
)
from services import invites as invite_service
from services import music_assistant
from services import registration
from utils import utcnow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

# bcrypt work factor for bcrypt.gensalt(). Tests reassign this module
# attribute to a low value (see conftest.py) so the ~0.3s-per-hash cost of the
# default factor doesn't add up across the many make_user() calls in the
# suite; hash_password reads it at call time, so reassigning it is enough.
BCRYPT_ROUNDS = 12

# bcrypt's C implementation only examines the first 72 bytes of its input and,
# from 4.1 on (definitely 5.x), raises ValueError instead of truncating for
# anything longer. passlib 1.7.4 truncated silently to match bcrypt's own
# limit, so every existing hash in the database was produced from at most 72
# bytes of the real password. Truncating here on both hash and verify
# preserves that behavior: a >72-byte password still hashes/verifies (instead
# of raising), and a password whose hash predates this change still matches.
_BCRYPT_MAX_BYTES = 72


def hash_password(password: str) -> str:
    """Hash a plaintext password, producing a passlib-compatible $2b$ hash."""
    pw_bytes = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    return bcrypt.hashpw(pw_bytes, bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("ascii")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a hash. Never raises: a malformed
    or non-bcrypt stored hash (or anything else bcrypt rejects) is just a
    failed verification, not an error."""
    pw_bytes = plain_password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    try:
        return bcrypt.checkpw(pw_bytes, hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_token(data: dict, expires_delta: timedelta) -> str:
    """Create a JWT token with expiration."""
    to_encode = data.copy()
    expire = utcnow() + expires_delta
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_access_token(user: User, session_jti: Optional[str] = None) -> str:
    """Create an access token, bound to the user's current token_version and —
    when the caller has one — to their session (issue #250).

    `session_jti` is optional on purpose. A token minted without it is exactly
    the shape of every access token this deployment had already handed out
    before per-device sessions existed, and `get_current_user` goes on
    accepting those on `ver` alone until they expire.
    """
    claims = {"sub": str(user.id), "type": "access", "ver": user.token_version}
    if session_jti:
        claims["sid"] = session_jti
    return create_token(
        claims, timedelta(minutes=settings.jwt_access_token_expire_minutes)
    )


def create_refresh_token(user: User, session_jti: Optional[str] = None) -> str:
    """Create a refresh token, bound to the user's current token_version and,
    when given, to the session it renews (issue #250)."""
    claims = {"sub": str(user.id), "type": "refresh", "ver": user.token_version}
    if session_jti:
        claims["jti"] = session_jti
    return create_token(
        claims, timedelta(days=settings.jwt_refresh_token_expire_days)
    )


def create_media_token(
    user: User,
    resource_type: str,
    resource_id: str,
    session_jti: Optional[str] = None,
) -> str:
    """Create a short-lived, resource-scoped token for cover/audio URLs that
    can't carry an Authorization header (img tags, Cast SDK media URLs).

    Carries the minting session so it dies with it. Before issue #250 the
    `token_version` bump on logout killed these; a per-device logout does not
    bump it, so without `sid` a signed-out browser would go on streaming covers
    and audio for the rest of the token's lifetime — the shape of issue #206.
    """
    claims = {
        "sub": str(user.id),
        "type": "media",
        "resource_type": resource_type,
        "resource_id": resource_id,
        "ver": user.token_version,
    }
    if session_jti:
        claims["sid"] = session_jti
    return create_token(
        claims, timedelta(minutes=settings.jwt_media_token_expire_minutes)
    )


# ---------------------------------------------------------------------------
# Refresh sessions (issue #250)
#
# One `refresh_tokens` row per signed-in device. The refresh token carries its
# `jti`; the access and media tokens minted from it carry the same value as
# `sid`. Logging out revokes one row, so it signs out one device — which is the
# whole point: this app's other device is usually mid-book with unsynced
# positions, and the old global revoke stopped its background pushes until
# somebody noticed and signed in again.
#
# `token_version` keeps its old job as the account-wide kill switch, used by
# password change, admin reset, and the explicit `/logout-all`.
# ---------------------------------------------------------------------------


def _new_session_jti() -> str:
    """A session's name: 32 url-safe random characters, derived from nothing."""
    return secrets.token_urlsafe(24)


async def session_is_live(db: AsyncSession, jti: str, user_id: int) -> bool:
    """True if `jti` names a session of `user_id` that has not been revoked.

    Public because `routers/files.py` resolves its tokens without going through
    `get_current_user` and has to make the same check there (issue #206).
    """
    result = await db.execute(
        select(RefreshToken.id).where(
            RefreshToken.jti == jti,
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
        )
    )
    return result.scalar_one_or_none() is not None


async def open_session(
    db: AsyncSession, user: User, device_id: Optional[str] = None
) -> RefreshToken:
    """Start a session for one device and return its row."""
    now = utcnow()
    # Sessions whose refresh token has outlived JWT_REFRESH_TOKEN_EXPIRE_DAYS can
    # never authenticate again — the JWT's own `exp` refuses them — so the rows
    # are dead weight. Pruning on the route that creates them keeps the table
    # bounded with no scheduled job to forget about.
    cutoff = now - timedelta(days=settings.jwt_refresh_token_expire_days)
    await db.execute(
        delete(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.last_used_at < cutoff)
        .execution_options(synchronize_session=False)
    )
    if device_id:
        # One live session per device: signing in again on a device supersedes
        # the session that device already had, rather than stacking a second one
        # that nothing will ever revoke. Sessions with no device id cannot be
        # matched up this way and are simply left alone.
        await db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user.id,
                RefreshToken.device_id == device_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
            .execution_options(synchronize_session=False)
        )
    session = RefreshToken(
        user_id=user.id,
        jti=_new_session_jti(),
        device_id=device_id,
        issued_at=now,
        last_used_at=now,
    )
    db.add(session)
    await db.flush()
    return session


async def revoke_all_sessions(db: AsyncSession, user_id: int) -> None:
    """Revoke every live session of a user. Always paired with a
    `token_version` bump — the bump is what invalidates the tokens already in
    flight; this is what stops the sessions behind them being reusable."""
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
        .execution_options(synchronize_session=False)
    )


def _session_named_by(token: str, user: User) -> Optional[str]:
    """The session a client-supplied refresh token names, or None if the token
    cannot name one: undecodable, expired, not a refresh token, not this user's,
    or old enough to predate sessions."""
    try:
        payload = jwt.decode(
            token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
        )
    except JWTError:
        return None
    if payload.get("type") != "refresh" or payload.get("sub") != str(user.id):
        return None
    return payload.get("jti")


# ---------------------------------------------------------------------------
# Auth dependencies
# ---------------------------------------------------------------------------

# Exactly the routes a user carrying `must_reset_password` may still reach:
# enough to complete the reset, or to walk away from it. Keyed on (method, path)
# rather than path alone because GET and PUT /api/auth/me are different things —
# a temporary credential has no business editing the account's email before the
# password behind it has been changed.
#
# `/api/auth/refresh` is deliberately absent and needs no entry: it validates the
# refresh token directly instead of going through this dependency. It has to keep
# working, or a session that hits the gate mid-flight could not renew the token it
# needs to complete the reset.
PASSWORD_RESET_ALLOWED_ROUTES = frozenset({
    ("GET", "/api/auth/me"),
    ("POST", "/api/auth/change-password"),
    ("POST", "/api/auth/logout"),
    ("POST", "/api/auth/logout-all"),
})


def _credentials_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


# ---------------------------------------------------------------------------
# API keys (issue #966)
#
# A per-user key for a headless client -- a Music Assistant provider, a script
# -- sent as `Authorization: Bearer tandem_...`. Both resolvers that read a
# bearer value, `get_current_user` and `routers.files._resolve_media_user`, hand
# anything with the prefix to `authenticate_api_key`, so the two cannot drift
# apart on what a key may do. A key is never accepted in `?token=`: that is for
# resource-scoped media tokens, and a URL ends up in logs and histories.
#
# What a key reaches is an allow-list, and the check fails closed: a route that
# is not on it -- including every route added after this -- answers 403
# `api_key_scope`. `require_role` and `rate_limited` derive from
# `get_current_user`, so they refuse a key before they look at its role or
# spend from its bucket.
# ---------------------------------------------------------------------------

API_KEY_PREFIX = "tandem_"
API_KEY_SCOPE_DENIED = "api_key_scope"
#: Live (unrevoked) keys one user may hold at a time.
MAX_API_KEYS_PER_USER = 20
#: How stale `last_used_at` may get before a request writes it again. An audio
#: stream is a run of range requests; writing on each would be a write per chunk.
API_KEY_LAST_USED_INTERVAL = timedelta(minutes=5)
#: Characters of the key kept for display: the prefix plus five random ones.
API_KEY_DISPLAY_CHARS = len(API_KEY_PREFIX) + 5

# (method, full route template). Matched against the route FastAPI chose, not a
# pattern over the raw URL -- see `api_key_may_reach`. HEAD is not GET here.
API_KEY_ALLOWED_ROUTES = frozenset({
    ("GET", "/api/auth/me"),
    ("GET", "/api/library/audiobooks"),
    ("GET", "/api/library/audiobooks/{book_id}"),
    ("GET", "/api/library/audiobooks/{book_id}/chapters"),
    ("GET", "/api/files/audiobook/{audiobook_id}"),
    ("GET", "/api/files/covers/{filename}"),
    ("GET", "/api/sync/position/{scope}/{ident}"),
    ("PUT", "/api/sync/position/{scope}/{ident}"),
    ("GET", "/api/sync/positions"),
    ("GET", "/api/sync/audio-to-epub/{pair_id}"),
})

_API_KEY_ALLOWED_PATTERNS = tuple(
    (method, template, compile_path(template)[0])
    for method, template in sorted(API_KEY_ALLOWED_ROUTES)
)


def generate_api_key() -> str:
    """A new key: the prefix and 256 random bits, url-safe."""
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    """What the `api_keys` row stores. SHA-256 rather than bcrypt because the
    key is random, not chosen: there is nothing to guess, and a slow hash would
    be paid on every audio range request."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def is_api_key(token: Optional[str]) -> bool:
    return bool(token) and token.startswith(API_KEY_PREFIX)


def api_key_may_reach(request: Request) -> bool:
    """Whether the route this request matched is on the key allow-list.

    Keyed on the route FastAPI matched rather than on a pattern over the URL,
    so the question is "which handler runs", which is the one that matters.
    One wrinkle: FastAPI exposes the matched route as
    `scope["route"]`, but for a router included with a prefix (chapters, under
    `/api/library`) that route's own template lacks the prefix. So an entry
    matches when the matched route's template is the tail of the allow-listed
    one *and* the request path matches the whole allow-listed template. No
    matched route, no match: fails closed.
    """
    route = request.scope.get("route")
    route_template = getattr(route, "path_format", None)
    if not route_template:
        return False
    path = request.scope.get("path", "")
    root = request.scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root):]
    method = request.method
    return any(
        method == allowed_method
        and template.endswith(route_template)
        and regex.match(path) is not None
        for allowed_method, template, regex in _API_KEY_ALLOWED_PATTERNS
    )


async def note_api_key_client(request: Request, db: AsyncSession, device_id: Optional[str]) -> None:
    """Remember the `device_id` a key-authenticated position write named.

    No-op for a session (JWT) request: only a write that proved it holds the
    key may say which client the key is used by, so a signed-in browser cannot
    plant an id on a key. Flush only -- `get_db` commits with the request.
    """
    key_id = getattr(request.state, "api_key_id", None)
    if key_id is None or not device_id:
        return
    row = (await db.execute(select(ApiKey).where(ApiKey.id == key_id))).scalar_one_or_none()
    if row is not None and row.client_id != device_id:
        row.client_id = device_id[:200]
        await db.flush()


async def authenticate_api_key(request: Request, db: AsyncSession, key: str) -> User:
    """Resolve an API key to its user, or refuse.

    The order follows the JWT path: a dead credential is 401 before anything
    else (unknown, revoked, inactive user, or `token_version` moved on since the
    key was made), then `must_reset_password` is 403 on *every* route -- a key
    has no business on the reset allow-list -- and then the scope.
    """
    row = (await db.execute(
        select(ApiKey).where(ApiKey.key_hash == hash_api_key(key))
    )).scalar_one_or_none()
    if row is None or row.revoked_at is not None:
        raise _credentials_exception()
    # Expiry is the same dead credential as revocation: 401, before anything
    # about the user or the route is disclosed.
    if row.expires_at is not None and row.expires_at <= utcnow():
        raise _credentials_exception()
    user = (await db.execute(
        select(User).where(User.id == row.user_id)
    )).scalar_one_or_none()
    if user is None or not user.is_active or row.token_version != user.token_version:
        raise _credentials_exception()
    # The demo account holds no key (#963): its password is published, and it
    # is refused on the key endpoints, so it could not even revoke one. A key
    # made before the account was switched to `demo` dies with the switch.
    if user.is_demo:
        raise _credentials_exception()
    if user.must_reset_password:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="password_reset_required",
        )
    if not api_key_may_reach(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=API_KEY_SCOPE_DENIED,
        )

    # No session: nothing a key does may be mistaken for a device's sign-in.
    request.state.session_id = None
    request.state.api_key_id = row.id

    now = utcnow()
    if row.last_used_at is None or now - row.last_used_at >= API_KEY_LAST_USED_INTERVAL:
        # Flush only: `get_db` commits with the rest of the request, and a
        # request that fails takes this with it, which is fine for a hint.
        row.last_used_at = now
        await db.flush()
    return user


async def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> User:
    """FastAPI dependency: extract and validate the current user from a JWT
    access token, or from an API key (issue #966)."""
    if is_api_key(token):
        return await authenticate_api_key(request, db, token)
    credentials_exception = _credentials_exception()
    try:
        payload = jwt.decode(
            token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
        )
        user_id: Optional[str] = payload.get("sub")
        token_type: Optional[str] = payload.get("type")
        token_version = payload.get("ver", 0)
        if user_id is None or token_type != "access":
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    result = await db.execute(select(User).where(User.id == int(user_id)))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active or token_version != user.token_version:
        raise credentials_exception

    # Session binding (issue #250). A token carrying no `sid` predates
    # per-device sessions and is accepted on `ver` alone, exactly as it was when
    # it was issued; one that names a session is only as alive as that session,
    # which is what makes "sign out this device" mean it — including for the
    # access token the device is holding, which the old global bump killed as a
    # side effect and which must not quietly outlive logout now.
    session_jti = payload.get("sid")
    if session_jti is not None and not await session_is_live(db, session_jti, user.id):
        raise credentials_exception
    # Read by the media-token routes so the tokens they mint belong to the same
    # session, and by `logout` so a client that sends no body still signs out
    # only itself.
    request.state.session_id = session_jti

    # Issue #209: the flag existed but nothing server-side honoured it, so an
    # admin-issued temporary password stayed a fully working credential for any
    # client that wasn't the React app. `require_role` derives from this
    # dependency, so every role-gated route inherits the gate too.
    if (
        user.must_reset_password
        and (request.method, request.url.path) not in PASSWORD_RESET_ALLOWED_ROUTES
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="password_reset_required",
        )
    return user


# Issue #963. The detail is a stable code, like `password_reset_required`, so
# clients can recognise it; the web and Android hide the controls that would
# hit it, so a visitor normally never sees it at all.
DEMO_ACCOUNT_LOCKED = "demo_account_locked"


async def refuse_demo(current_user: User = Depends(get_current_user)) -> User:
    """FastAPI dependency: `get_current_user`, refusing the demo account (#963).

    For the self-service routes that change the account itself — its password,
    its existence, every other device's sessions. On a public demo server the
    account is shared by every visitor, so any of these breaks the demo for the
    rest until an operator repairs it.

    A dependency rather than a check inside each handler, so the refusal comes
    before anything else the handler does: change-password and delete-me would
    otherwise verify the password first and count a wrong guess toward the
    lockout the account's other visitors share.
    """
    if current_user.is_demo:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=DEMO_ACCOUNT_LOCKED,
        )
    return current_user


def require_role(minimum_role: str):
    """Factory that returns a FastAPI dependency requiring at least `minimum_role`.

    Raises `ValueError` for a floor that is not a real role (issue #359). The
    check is here, in the factory, rather than in the dependency: the three
    aliases below are built at import, so a typo is a startup crash the deploy
    cannot get past. The old `ROLE_HIERARCHY.get(minimum_role, 0)` scored an
    unrecognised floor as 0 and everybody clears 0 — `require_role("editorr")`
    returned a working dependency that admitted plain users, with no log line
    and no 500 to notice it by.
    """
    if minimum_role not in ROLE_HIERARCHY:
        raise ValueError(
            f"unknown role floor {minimum_role!r}; expected one of "
            f"{sorted(ROLE_HIERARCHY)}"
        )

    async def dependency(current_user: User = Depends(get_current_user)) -> User:
        user_level = ROLE_HIERARCHY.get(current_user.role, 0)
        required_level = ROLE_HIERARCHY[minimum_role]
        if user_level < required_level:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires {minimum_role} role or higher",
            )
        return current_user
    return dependency


# Convenience aliases
get_superadmin_user = require_role("superadmin")
get_admin_user = require_role("admin")
get_editor_user = require_role("editor")


def rate_limited(bucket, role_dependency=get_current_user):
    """Dependency factory: `role_dependency`, then a per-user rate limit (#208).

    Wraps whichever role check the endpoint already used, rather than sitting
    beside it, so the **order** is fixed: authenticate, authorize, then spend
    from the bucket. A caller who may not use the endpoint at all gets 401/403
    and spends nothing — otherwise any logged-in account could drain an
    editor-only bucket and deny it to the editors, turning the rate limit into
    the attack.

    Over the limit is 429 with a `Retry-After` naming the seconds until the
    window drops back below it, matching what the auth endpoints already answer
    so a client needs one retry path, not two. See `rate_limit.UserRateLimiter`
    and docs/operations.md, "Rate limits on expensive reads".
    """
    async def dependency(current_user: User = Depends(role_dependency)) -> User:
        retry_after = bucket.acquire(current_user.id)
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests — slow down and try again shortly.",
                headers={"Retry-After": str(retry_after)},
            )
        return current_user
    return dependency


# ---------------------------------------------------------------------------
# Audit log helper
# ---------------------------------------------------------------------------

# Hard cap on the audit `details` column at write time (issue #261). The column
# is `Text`, so nothing in the schema bounds it.
AUDIT_DETAILS_MAX_CHARS = 500


async def log_audit(
    db: AsyncSession,
    action: str,
    user_id: Optional[int] = None,
    target_user_id: Optional[int] = None,
    details: Optional[str] = None,
    ip_address: Optional[str] = None,
):
    """Record a security-relevant event in the audit log.

    `details` is truncated to AUDIT_DETAILS_MAX_CHARS here rather than at each
    call site: some of it is attacker-supplied (a failed login embeds the
    username that was typed) and the column is an uncapped `Text` — issue #261.
    """
    from models.audit_log import AuditLog
    if details is not None and len(details) > AUDIT_DETAILS_MAX_CHARS:
        details = details[: AUDIT_DETAILS_MAX_CHARS - 1] + "…"
    entry = AuditLog(
        user_id=user_id,
        action=action,
        target_user_id=target_user_id,
        details=details,
        ip_address=ip_address,
    )
    db.add(entry)
    await db.flush()


def get_client_ip(request: Request) -> str:
    """Return the client address from the socket peer (``scope["client"]``).

    Never read X-Forwarded-For here — it is attacker-chosen. Behind the
    reverse proxy, uvicorn's ProxyHeadersMiddleware already rewrites
    ``scope["client"]`` from that header, but only when the socket peer is a
    trusted proxy (``FORWARDED_ALLOW_IPS``). See issue #156.

    Fall back to "unknown" when there is no peer or its host is empty:
    ProxyHeadersMiddleware sets the client to ``(None, 0)`` when *every* hop
    in X-Forwarded-For is trusted (real docker NAT topologies, where the
    proxy only ever sees the bridge gateway IP) — without the fallback the
    audit row stored NULL.
    """
    return request.client.host if request.client and request.client.host else "unknown"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Self-registration (issue #210)
#
# One sentence, whatever happened. An accepted request, a username somebody
# already has, an email somebody already has, a missing invite code, a wrong one,
# a spent one, and a pending queue that is already full all produce *this*, with
# the same 201 -- because any difference between them is an oracle for which
# accounts exist on a host anyone can reach, and that oracle is what feeds
# credential stuffing at /login. The admin sees the collision in the pending
# list, which is the only place it is anybody's business.
#
# `closed` is the one exception, and not an exception to the rule: its 403 is
# identical for every caller and every username, so it discloses nothing about
# accounts -- only that this server does not take requests, which is exactly what
# the login screens need in order to stop offering a form.
# ---------------------------------------------------------------------------

REGISTRATION_RECEIVED_MESSAGE = (
    "Access request submitted. An admin must approve your account before you "
    "can sign in."
)


def _registration_received() -> RegistrationResponse:
    return RegistrationResponse(message=REGISTRATION_RECEIVED_MESSAGE)


@router.get("/registration", response_model=RegistrationModeResponse)
async def registration_mode(db: AsyncSession = Depends(get_db, scope="function")):
    """How this server treats a stranger: `open`, `invite` or `closed`.

    Unauthenticated by necessity -- the web and Android login screens read it
    before anyone has a credential, to decide whether to offer a request form, a
    request form with an invite-code field, or a line telling the visitor to ask
    their administrator. One field, deliberately: nothing else about the
    configuration belongs in a reply a stranger can read (issue #263).
    """
    return RegistrationModeResponse(mode=await registration.effective_mode(db))


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=RegistrationResponse,
)
@limiter.limit("5/minute")
async def register(user_data: UserCreate, request: Request, db: AsyncSession = Depends(get_db, scope="function")):
    """Submit an access request. Account must be approved by an admin before login."""
    # Reads the registration settings and refreshes the cache the per-IP bucket's
    # suppliers read, so the limit applied below is the one on file right now.
    config = await registration.load(db)
    mode = await registration.effective_mode(db)

    if mode == registration.MODE_CLOSED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Self-registration is disabled on this server",
        )

    client_ip = get_client_ip(request)
    retry_after = registration_attempts.acquire(client_ip)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many access requests -- try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # The ceiling is checked before the invite is spent: a full queue is a
    # condition of the server, not a fault of the code, and burning somebody's
    # one-shot invite on it would need an admin to issue another for no reason.
    pending = (
        await db.execute(
            select(func.count(User.id)).where(User.is_active.is_(False))
        )
    ).scalar() or 0
    if pending >= int(config["registration_pending_max"]):
        logger.warning(
            "Refused an access request: %d unapproved account(s) already "
            "waiting, at the registration_pending_max ceiling. Approve or "
            "reject the queue in System -> User Management.",
            pending,
        )
        return _registration_received()

    invite_id = None
    if mode == registration.MODE_INVITE:
        invite_id = await invite_service.consume_invite(db, user_data.invite_code)
        if invite_id is None:
            return _registration_received()

    # Hashed before the duplicate check, and on every path, on purpose. bcrypt is
    # essentially the whole cost of this endpoint, so a duplicate that skipped it
    # would answer with a stopwatch the question the status code no longer
    # answers. Same body, same status, same work.
    hashed = hash_password(user_data.password)

    taken = (
        await db.execute(
            select(User.id).where(
                (User.username == user_data.username)
                | (User.email == user_data.email)
            )
        )
    ).first()
    if taken:
        # The invite is still spent. Leaving it usable would tell whoever holds
        # it that the name they tried is taken -- the same oracle, moved one step
        # back -- and a code costs an admin one click to reissue.
        await log_audit(
            db, "register_duplicate",
            details="Access request refused: username or email already in use",
            ip_address=client_ip,
        )
        return _registration_received()

    user = User(
        username=user_data.username,
        email=user_data.email,
        hashed_password=hashed,
        role="user",
        is_active=False,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)

    await log_audit(
        db, "register_request", user_id=user.id,
        details=f"Access request from '{user.username}'",
        ip_address=client_ip,
    )

    if invite_id is not None:
        await invite_service.attach_user(db, invite_id, user.id)
        # Named by id. The code is never written anywhere, including here.
        await log_audit(
            db, "invite_consumed", user_id=user.id,
            details=f"Invite {invite_id} redeemed by '{user.username}'",
            ip_address=client_ip,
        )

    return _registration_received()


# ---------------------------------------------------------------------------
# Invites (issue #210)
#
# Admin-gated, so these three may say what is true -- unlike /register above.
# The code is returned exactly once, by the create call; nothing stores it and
# nothing logs it (see services/invites.py).
# ---------------------------------------------------------------------------


def _invite_view(invite: Invite, usernames: dict) -> dict:
    return {
        "id": invite.id,
        "created_at": invite.created_at,
        "expires_at": invite.expires_at,
        "used_at": invite.used_at,
        "status": invite_service.status_of(invite),
        "created_by": usernames.get(invite.created_by_user_id),
        "used_by": usernames.get(invite.used_by_user_id),
    }


async def _invite_usernames(db: AsyncSession, invites) -> dict:
    """Resolve the two user ids an invite carries, in one query."""
    ids = {i.created_by_user_id for i in invites} | {i.used_by_user_id for i in invites}
    ids.discard(None)
    if not ids:
        return {}
    rows = (
        await db.execute(select(User.id, User.username).where(User.id.in_(ids)))
    ).all()
    return {row.id: row.username for row in rows}


@router.post(
    "/invites",
    status_code=status.HTTP_201_CREATED,
    response_model=InviteCreateResponse,
)
async def create_invite(
    db: AsyncSession = Depends(get_db, scope="function"),
    admin: User = Depends(get_admin_user),
):
    """Mint a single-use invite and return its code -- the only time it exists
    outside the admin's clipboard. Expires after `invite_expiry_days`."""
    await registration.load(db)
    invite, code = await invite_service.create_invite(db, created_by_user_id=admin.id)
    await log_audit(
        db, "invite_created", user_id=admin.id,
        details=f"Invite {invite.id} created, expires {invite.expires_at:%Y-%m-%d}",
    )
    usernames = await _invite_usernames(db, [invite])
    return InviteCreateResponse(code=code, **_invite_view(invite, usernames))


@router.get("/invites", response_model=List[InviteResponse])
async def list_invites(
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_admin_user),
):
    """Every invite, newest first, without codes."""
    invites = await invite_service.list_invites(db)
    usernames = await _invite_usernames(db, invites)
    return [InviteResponse(**_invite_view(i, usernames)) for i in invites]


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(
    invite_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    admin: User = Depends(get_admin_user),
):
    """Revoke an invite. Deleted rather than flagged: an unspent code that must
    not work again has no history worth keeping, and the audit row records that
    it was revoked."""
    invite = (
        await db.execute(select(Invite).where(Invite.id == invite_id))
    ).scalar_one_or_none()
    if invite is None:
        raise HTTPException(status_code=404, detail="Invite not found")
    await db.delete(invite)
    await log_audit(
        db, "invite_revoked", user_id=admin.id, details=f"Invite {invite_id} revoked"
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/login", response_model=TokenResponse)
@limiter.limit("5/minute")
async def login(credentials: UserLogin, request: Request, db: AsyncSession = Depends(get_db, scope="function")):
    """Authenticate a user and return JWT tokens."""
    # Per-username throttle (issue #296), checked before the user is even looked
    # up: the whole point is to refuse without spending a bcrypt verify, and
    # checking before the password means a locked bucket answers 429 whatever
    # the password was — so it can never be used as a password oracle.
    retry_after = failed_logins.retry_after(credentials.username)
    if retry_after is not None:
        # Commit for the same reason as login_failed below: the raise unwinds
        # through get_db, which rolls the session back (PR #289).
        await log_audit(
            db, "login_locked",
            details=(
                f"Login temporarily locked for username '{credentials.username}' "
                f"after repeated failures"
            ),
            ip_address=get_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    result = await db.execute(
        select(User).where(User.username == credentials.username)
    )
    user = result.scalar_one_or_none()

    if not user or not verify_password(credentials.password, user.hashed_password):
        failed_logins.record_failure(credentials.username)
        # Log failed attempt. Commit explicitly: the 401 below propagates into
        # get_db, whose error path rolls the session back — without this the
        # login_failed row silently never persisted (issue #156).
        await log_audit(
            db, "login_failed",
            details=f"Failed login for username '{credentials.username}'",
            ip_address=get_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    # Right password: the account is not under attack, so drop its counter.
    # Done before the is_active gate — a pending user typing the correct
    # password shouldn't accumulate toward a lockout either.
    failed_logins.clear(credentials.username)

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account is pending admin approval",
        )

    await log_audit(
        db, "login", user_id=user.id,
        details=f"Successful login",
        ip_address=get_client_ip(request),
    )

    session = await open_session(db, user, credentials.device_id)

    return TokenResponse(
        access_token=create_access_token(user, session.jti),
        refresh_token=create_refresh_token(user, session.jti),
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(body: TokenRefresh, db: AsyncSession = Depends(get_db, scope="function")):
    """Refresh an access token using a valid refresh token."""
    # Issue #264: bound *rejected* refreshes. Each one costs a DB lookup, and
    # this endpoint is unauthenticated. Successful refreshes are not counted —
    # they are cheap, and the web client single-flights them (#268).
    #
    # Keyed by the token's subject, which is why this is here and not a
    # decorator: the token is in the request body, and slowapi key functions are
    # synchronous and cannot read it (issue #296, and the note at the top of
    # rate_limit.py). Keying on the client address instead would collapse the
    # whole deployment into one bucket behind the proxy (#294).
    def _reject() -> HTTPException:
        failed_refreshes.record_failure(body.refresh_token)
        return HTTPException(status_code=401, detail="Invalid refresh token")

    try:
        payload = jwt.decode(
            body.refresh_token, settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        user_id = payload.get("sub")
        token_type = payload.get("type")
        token_version = payload.get("ver", 0)
        retry_after = failed_refreshes.retry_after(body.refresh_token)
        if retry_after is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many rejected refresh attempts. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        if user_id is None or token_type != "refresh":
            raise _reject()
    except JWTError:
        # Undecodable: no subject to key on, and nothing was looked up in the
        # database either, so there is nothing here worth counting.
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    result = await db.execute(select(User).where(User.id == int(user_id)))
    user = result.scalar_one_or_none()
    if not user or not user.is_active or token_version != user.token_version:
        raise _reject()

    # Per-device sessions (issue #250).
    session_jti = payload.get("jti")
    if session_jti is None:
        # A refresh token minted before sessions existed. It was valid when it
        # was issued and its `ver` still checks out, so honour it — no client is
        # signed out by the deploy — and hand back a session-backed pair, which
        # upgrades that device on its first refresh.
        session = await open_session(db, user, body.device_id)
    else:
        session = (await db.execute(
            select(RefreshToken).where(
                RefreshToken.jti == session_jti,
                RefreshToken.user_id == user.id,
                RefreshToken.revoked_at.is_(None),
            )
        )).scalar_one_or_none()
        if session is None:
            raise _reject()
        session.last_used_at = utcnow()
        if body.device_id and not session.device_id:
            # An upgraded client naming itself for the first time.
            session.device_id = body.device_id

    # The session keeps its `jti`: the new refresh token renews the expiry
    # without killing the one that was presented.
    #
    # Invalidating it here — true rotation — would make a refresh whose response
    # never arrives terminal, because the client would still hold the old token
    # and the server would have already retired it. Both clients single-flight
    # their refresh (web `refreshSession`, Android `TokenAuthenticator`), which
    # handles concurrent 401s but not a lost reply, a killed process, or a
    # restore from backup. Revocation, not use, is what ends a session, so a
    # copy of the refresh token is worth no more than it was before this change
    # — and `logout` now kills it on the device it was taken from.
    return TokenResponse(
        access_token=create_access_token(user, session.jti),
        refresh_token=create_refresh_token(user, session.jti),
    )


VALID_MEDIA_RESOURCE_TYPES = {"cover", "audiobook"}


@router.get("/media-token", response_model=MediaTokenResponse)
async def get_media_token(
    request: Request,
    resource_type: str,
    resource_id: str,
    current_user: User = Depends(get_current_user),
):
    """Mint a short-lived token scoped to one cover/audiobook resource, for
    use in URLs that can't carry an Authorization header (img tags, Cast)."""
    if resource_type not in VALID_MEDIA_RESOURCE_TYPES:
        raise HTTPException(status_code=400, detail="Invalid resource_type")
    token = create_media_token(
        current_user, resource_type, resource_id,
        session_jti=getattr(request.state, "session_id", None),
    )
    return MediaTokenResponse(
        token=token,
        expires_in=settings.jwt_media_token_expire_minutes * 60,
    )


@router.post("/media-token/batch", response_model=MediaTokenBatchResponse)
async def get_media_tokens_batch(
    request: Request,
    body: MediaTokenBatchRequest,
    current_user: User = Depends(get_current_user),
):
    """Mint scoped media tokens for multiple resources in one round-trip
    (e.g. all covers visible on a library grid page)."""
    session_jti = getattr(request.state, "session_id", None)
    tokens = {}
    for r in body.resources[:200]:
        if r.resource_type not in VALID_MEDIA_RESOURCE_TYPES or not r.resource_id:
            continue
        key = f"{r.resource_type}:{r.resource_id}"
        tokens[key] = create_media_token(
            current_user, r.resource_type, r.resource_id, session_jti=session_jti,
        )
    return MediaTokenBatchResponse(
        tokens=tokens,
        expires_in=settings.jwt_media_token_expire_minutes * 60,
    )


# ---------------------------------------------------------------------------
# API key management (issue #966) -- "Connected apps" on the Account page.
#
# Session-only by construction: none of these is on the key allow-list, so a key
# cannot make, list or revoke keys. `refuse_demo` because a key on the shared
# demo account would outlive every visitor who did not make it.
# ---------------------------------------------------------------------------


@router.post(
    "/api-keys",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiKeyCreateResponse,
)
async def create_api_key(
    body: ApiKeyCreate,
    request: Request,
    response: Response,
    current_user: User = Depends(refuse_demo),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """Make a key and return it -- the only time it exists outside the client
    it is pasted into. The server keeps its SHA-256 and nothing else.

    The password is re-checked. A key is not tied to a session, so a per-device
    sign-out does not end it: without the check, anyone holding a stolen 24 h
    access token could turn it into a credential that never expires. Same
    per-user bucket as change-password and account deletion (#264), checked
    before the password so a locked bucket is never an oracle.
    """
    user_key = str(current_user.id)
    retry_after = failed_password_changes.retry_after(user_key)
    if retry_after is not None:
        await log_audit(
            db, "api_key_create_locked", user_id=current_user.id,
            details="API key creation temporarily locked after repeated failures",
            ip_address=get_client_ip(request),
        )
        # Commit explicitly: the raise unwinds through get_db, which rolls the
        # session back, and the audit row would silently never persist (#156).
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    if not verify_password(body.password, current_user.hashed_password):
        failed_password_changes.record_failure(user_key)
        await log_audit(
            db, "api_key_create_failed", user_id=current_user.id,
            details="Failed API key creation: password incorrect",
            ip_address=get_client_ip(request),
        )
        # Same reason as above: persist the audit row before the raise.
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password is incorrect",
        )
    failed_password_changes.clear(user_key)

    # The body carries a credential: no cache, shared or private, may keep it.
    response.headers["Cache-Control"] = "no-store"
    live = (await db.execute(
        select(func.count()).select_from(ApiKey).where(
            ApiKey.user_id == current_user.id, ApiKey.revoked_at.is_(None),
        )
    )).scalar_one()
    if live >= MAX_API_KEYS_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"You already have {MAX_API_KEYS_PER_USER} API keys. Revoke one "
                "you no longer use before making another."
            ),
        )
    key = generate_api_key()
    now = utcnow()
    row = ApiKey(
        user_id=current_user.id,
        name=body.name,
        key_prefix=key[:API_KEY_DISPLAY_CHARS],
        key_hash=hash_api_key(key),
        token_version=current_user.token_version,
        created_at=now,
        expires_at=(
            now + timedelta(days=body.expires_in_days)
            if body.expires_in_days is not None else None
        ),
    )
    db.add(row)
    await db.flush()
    # Named by id. The key, its hash and its prefix are never written here.
    await log_audit(
        db, "api_key_created", user_id=current_user.id,
        details=f"API key {row.id} created",
        ip_address=get_client_ip(request),
    )
    return ApiKeyCreateResponse(
        key=key, **ApiKeyResponse.model_validate(row, from_attributes=True).model_dump()
    )


@router.get("/api-keys", response_model=List[ApiKeyResponse])
async def list_api_keys(
    current_user: User = Depends(refuse_demo),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """The caller's live keys, newest first, without the keys."""
    rows = (await db.execute(
        select(ApiKey)
        .where(ApiKey.user_id == current_user.id, ApiKey.revoked_at.is_(None))
        .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
    )).scalars().all()
    return [ApiKeyResponse.model_validate(r, from_attributes=True) for r in rows]


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: int,
    request: Request,
    current_user: User = Depends(refuse_demo),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """Revoke one of the caller's keys. Flagged rather than deleted, so the
    audit trail's "API key 7" still names a row. Another user's key, an
    unknown id and an already revoked key are all 404: nothing to revoke."""
    row = (await db.execute(
        select(ApiKey).where(
            ApiKey.id == key_id,
            ApiKey.user_id == current_user.id,
            ApiKey.revoked_at.is_(None),
        )
    )).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="API key not found")
    row.revoked_at = utcnow()
    await db.flush()
    await log_audit(
        db, "api_key_revoked", user_id=current_user.id,
        details=f"API key {row.id} revoked",
        ip_address=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    """Get the currently authenticated user's profile."""
    return current_user


VALID_THEMES = {"blueprint", "forest-night", "ember", "aurora", "slate"}


@router.put("/me", response_model=UserResponse)
async def update_me(
    body: UserUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """Update the current user's profile preferences.

    For the demo account (#963) the theme is validated but not stored. Both
    clients apply a theme locally and sync it best-effort, so the visitor still
    gets the theme they picked on their device, while the stored one — the
    default the next visitor signs in to — stays put. The walkthrough stamp is
    stored as usual: it is set once and never unset, so the worst one visitor can
    do is see the offer the others would have seen too.
    """
    if body.theme is not None:
        if body.theme not in VALID_THEMES:
            raise HTTPException(status_code=400, detail="Invalid theme")
        if not current_user.is_demo:
            current_user.theme = body.theme
    if body.web_tour_offered is not None:
        if not body.web_tour_offered:
            # There is no un-offering: the stamp only ever gets set once.
            raise HTTPException(
                status_code=400, detail="web_tour_offered cannot be unset"
            )
        if current_user.web_tour_offered_at is None:
            current_user.web_tour_offered_at = utcnow()
    await db.flush()
    await db.refresh(current_user)
    return current_user


@router.post("/change-password")
async def change_password(
    body: PasswordChange,
    request: Request,
    current_user: User = Depends(refuse_demo),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """Change the current user's password. Clears must_reset_password flag."""
    # Issue #264. This endpoint verifies the current password, so without a
    # bound it is an online brute-force oracle against bcrypt for anyone holding
    # a stolen access token — and succeeding here bumps token_version, locking
    # the real user out of their own account.
    #
    # Checked before the password, like the login lockout, so a locked bucket
    # answers 429 whatever was submitted and can never be used as an oracle.
    user_key = str(current_user.id)
    retry_after = failed_password_changes.retry_after(user_key)
    if retry_after is not None:
        await log_audit(
            db, "password_change_locked", user_id=current_user.id,
            details="Password change temporarily locked after repeated failures",
            ip_address=get_client_ip(request),
        )
        # Commit explicitly: the raise unwinds through get_db, which rolls the
        # session back, and the audit row would silently never persist (#156).
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    if not verify_password(body.old_password, current_user.hashed_password):
        failed_password_changes.record_failure(user_key)
        await log_audit(
            db, "password_change_failed", user_id=current_user.id,
            details="Failed password change: current password incorrect",
            ip_address=get_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    # Correct password: the run of failures is over.
    failed_password_changes.clear(user_key)

    current_user.hashed_password = hash_password(body.new_password)
    current_user.must_reset_password = False
    # Global, and deliberately so: a password change is the case where every
    # device has to go, whatever session asked for it (issue #250).
    current_user.token_version += 1
    await revoke_all_sessions(db, current_user.id)
    await db.flush()

    await log_audit(
        db, "password_changed", user_id=current_user.id,
        details="User changed their own password",
        ip_address=get_client_ip(request),
    )

    return {"message": "Password changed successfully"}


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_me(
    body: AccountDelete,
    request: Request,
    current_user: User = Depends(refuse_demo),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """Delete the caller's own account and everything belonging to it (#146).

    Google Play requires an in-app deletion path for any app that can create an
    account. The only delete before this was ``DELETE /api/users/{id}``, which
    is admin-gated and refuses the caller's own row — so on a self-hosted
    server the only way out was to ask the operator.

    What goes: the user, their bookmarks (and each bookmark's log rows and
    per-device position hints), their progress rows, and every one of their
    ``refresh_tokens`` sessions (#250) — so the phone still holding a 30-day
    refresh token cannot go on minting access tokens for an account that no
    longer exists. That is the ``all, delete-orphan`` ORM cascades on ``User``
    and ``Bookmark``, backed by ``ON DELETE CASCADE`` on the FKs themselves
    (migrations 0011 and 0014); ``refresh_tokens`` has no ORM relationship at
    all and is deleted by the database alone, which is why the test asserts the
    count rather than trusting the handler.

    What stays: the audit trail. ``audit_logs.user_id`` is ``ON DELETE SET
    NULL``, so the row written just below outlives the account with its actor
    redacted, while ``target_user_id`` — which carries no FK — keeps the number
    an operator needs to make sense of it.

    Refusals:

    * wrong password -> 403. Rate-limited through the same per-user bucket as
      change-password (#264): both verify the current password, so both are the
      same bcrypt oracle for anyone holding a stolen access token, and here the
      payoff is destruction rather than takeover.
    * last active superadmin -> 409. Not a permission problem — the caller is
      the most privileged account there is — but a deployment with no active
      superadmin cannot approve a registration, promote anyone or open the
      admin console, and nothing in the app can undo it.
    """
    user_key = str(current_user.id)
    retry_after = failed_password_changes.retry_after(user_key)
    if retry_after is not None:
        await log_audit(
            db, "account_delete_locked", user_id=current_user.id,
            details="Account deletion temporarily locked after repeated failures",
            ip_address=get_client_ip(request),
        )
        # Commit explicitly: the raise unwinds through get_db, which rolls the
        # session back, and the audit row would silently never persist (#156).
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    if not verify_password(body.password, current_user.hashed_password):
        failed_password_changes.record_failure(user_key)
        await log_audit(
            db, "account_delete_failed", user_id=current_user.id,
            details="Failed account deletion: password incorrect",
            ip_address=get_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password is incorrect",
        )

    failed_password_changes.clear(user_key)

    if current_user.role == "superadmin":
        remaining = (await db.execute(
            select(func.count()).select_from(User).where(
                User.role == "superadmin",
                User.is_active.is_(True),
                User.id != current_user.id,
            )
        )).scalar_one()
        if remaining == 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "You are the last active superadmin. Promote another user to "
                    "superadmin first, or this server would be left with nobody "
                    "who can approve accounts or reach the admin console."
                ),
            )

    user_id = current_user.id
    username = current_user.username

    # Written *before* the delete on purpose: the FK's ON DELETE SET NULL is
    # what redacts `user_id`, so the row records the event and then stops
    # naming an account that no longer exists.
    await log_audit(
        db, "account_self_deleted", user_id=user_id, target_user_id=user_id,
        details=f"User '{username}' deleted their own account",
        ip_address=get_client_ip(request),
    )

    # The person's own Music Assistant token lives in the credential store,
    # keyed by user id, with no FK to cascade from: delete it by hand.
    await music_assistant.forget_token(db, user_id)
    await db.delete(current_user)
    await db.flush()

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    request: Request,
    body: Optional[LogoutRequest] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """Sign this device out, leaving the account's other devices signed in
    (issue #250).

    The session to end is named by the refresh token in the body if the client
    sends one, and otherwise by the access token that authenticated the call —
    so a client that has not been updated still gets a per-device logout.

    The fallback is the old behaviour, `token_version + 1`, and it fires only
    when there is no session to name at all: a token issued before this existed.
    That is the conservative answer, not a leftover — an old client cannot tell
    the user "only this device", so it must not silently mean less than the
    sign-out it was built to perform. `POST /logout-all` is the explicit way to
    ask for it.

    Deliberately idempotent: when the named session is already revoked this
    still answers 200 without touching `token_version`. Falling back to the
    global revoke there would turn a retried logout — a flaky network, a double
    tap — into exactly the "signed out everywhere" this endpoint stopped doing.
    """
    session_jti = _session_named_by(body.refresh_token, current_user) if body else None
    if session_jti is None:
        session_jti = getattr(request.state, "session_id", None)

    if session_jti is not None:
        session = (await db.execute(
            select(RefreshToken).where(
                RefreshToken.jti == session_jti,
                RefreshToken.user_id == current_user.id,
            )
        )).scalar_one_or_none()
        if session is not None and session.revoked_at is None:
            session.revoked_at = utcnow()
        scope = "device"
    else:
        current_user.token_version += 1
        await revoke_all_sessions(db, current_user.id)
        scope = "all"
    await db.flush()

    await log_audit(
        db, "logout", user_id=current_user.id,
        details=f"User logged out ({scope})",
        ip_address=get_client_ip(request),
    )

    return LogoutResponse(message="Logged out", scope=scope)


@router.post("/logout-all", response_model=LogoutResponse)
async def logout_all(
    request: Request,
    current_user: User = Depends(refuse_demo),
    db: AsyncSession = Depends(get_db, scope="function"),
):
    """Sign out on every device — the behaviour `logout` had before issue #250,
    kept as something the user asks for rather than something that happens to
    them. This is the button to reach for when a device has been lost."""
    current_user.token_version += 1
    await revoke_all_sessions(db, current_user.id)
    await db.flush()

    await log_audit(
        db, "logout_all", user_id=current_user.id,
        details="User signed out on all devices",
        ip_address=get_client_ip(request),
    )

    return LogoutResponse(message="Signed out on all devices", scope="all")
