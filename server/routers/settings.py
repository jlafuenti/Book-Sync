import secrets
from typing import Dict, Any, List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from models.settings import SystemSetting
from database import get_db
from routers.auth import get_current_user, get_admin_user
from models.user import User
from services import credentials as credential_store
from services import google_books
from services import music_assistant
from config import settings as app_config
from services import offhours
from services import registration
from services import update_check
from services.filename_patterns import PatternError, validate_patterns
from services.url_safety import assert_safe_url_async, UnsafeUrlError

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Placeholder returned by GET /api/settings for secrets that exist in the
# encrypted credential store. The web UI uses presence of this string to know
# a credential is set without exposing the value.
_SECRET_PLACEHOLDER = "********"


# ---------------------------------------------------------------------------
# Bodies for the three "Test connection" endpoints (issue #284).
#
# These carried the ABS token, the Hardcover token and the Jetson key as query
# parameters, which put them in the request line -- and so into uvicorn's access
# log, which is durable. Unlike the media tokens on cover URLs, these are
# long-lived and not resource-scoped: they should never have been in a URL. A
# confirmed instance was found in the production container's log.
#
# POST with a body is the fix. The endpoints are reads in spirit, but a GET
# cannot carry a body, and correctness about where secrets travel beats REST
# purity here.
# ---------------------------------------------------------------------------

class TestAbsRequest(BaseModel):
    url: str
    token: str = ""


class TestHardcoverRequest(BaseModel):
    token: str = ""


class TestGoogleBooksRequest(BaseModel):
    key: str = ""


class KeyTestResult(BaseModel):
    success: bool


class TestRemoteRequest(BaseModel):
    url: str
    key: str = ""


class TestMusicAssistantRequest(BaseModel):
    url: str
    token: str = ""


class MusicAssistantTestResult(BaseModel):
    success: bool
    server_version: Optional[str] = None
    schema_version: Optional[int] = None
    player_count: int
    # How many Tandem provider instances MA has. Zero means "Play on speaker"
    # will refuse with `speaker_provider_missing` until one is installed.
    tandem_provider_count: int

DEFAULT_SETTINGS = {
    "ebook_filename_patterns": [
        "<Author> - [<Series> <Book Number>] - <Title>",
        "[<Series> <Book Number>] <Title>",
        "<Author>/<Series>/<Book Number> - <Title>",
        "<Author>/<Title>",
        "<Title>"
    ],
    "audiobook_filename_patterns": [
        "<Author> - [<Series> <Book Number>] - <Title>",
        "[<Series> <Book Number>] <Title>",
        "<Author>/<Series>/<Book Number> - <Title>",
        "<Author>/<Series>/<Title>",
        "<Author>/<Title>",
        "<Title>"
    ],
    "transcription_provider": "remote_with_fallback",
    "transcription_remote_url": "",
    "transcription_remote_key": "",
    # Must match transcription_providers.DEFAULT_REMOTE_TIMEOUT_SEC, which owns
    # the knob's semantics (issue #248).
    "transcription_remote_timeout": 86400,
    # Retry ladder for a provider that is down (issue #242) — owned by
    # services/queue_manager.py. Defaults must match DEFAULT_RETRY_MAX and
    # DEFAULT_RETRY_BASE_SECONDS there. The delay doubles per retry (capped at
    # queue_manager.RETRY_DELAY_CAP_SECONDS), so 5 x 30 s spans ~15 minutes —
    # long enough to ride out a worker reboot and a model load.
    "transcription_retry_max": 5,
    "transcription_retry_base_seconds": 30,
    "auto_transcribe_enabled": False,
    "whisper_model": "medium",
    # Whisper language for every job (issue #246). "" = auto: both providers
    # detect once on the first chunk of a file and pin that for the rest,
    # rather than re-detecting per chunk. Validated in update_settings against
    # transcription_providers.SUPPORTED_LANGUAGES.
    "transcription_language": "",
    # Off-hours transcription window (issue #106) — owned by services/offhours.py.
    # Defaults must match offhours.DEFAULTS. Disabled by default so transcription
    # keeps dispatching 24/7 until an admin opts in.
    "transcription_offhours_enabled": False,
    "transcription_offhours_start": "01:00",
    "transcription_offhours_end": "07:00",
    "transcription_offhours_timezone": "UTC",
    "abs_enabled": False,
    "abs_url": "",
    "abs_api_token": "",
    "abs_audiobooks_prefix": "",
    # Music Assistant, for "Play on speaker" -- owned by
    # services/music_assistant.py. The token lives in the credential store
    # (never a settings row) and is masked on read like the ABS token. Off
    # until an admin configures it.
    "music_assistant_enabled": False,
    "music_assistant_url": "",
    "music_assistant_token": "",
    "hardcover_api_token": "",
    # Google Books API key (issue #739): stored in the credential store, never
    # a settings row; see services/google_books.py.
    "google_books_api_key": "",
    # Backups (issue #60) — owned by services/backup_service.py. Defaults must
    # match backup_service._DEFAULTS.
    "backup_enabled": True,
    "backup_hour": 3,
    "backup_keep_daily": 14,
    "backup_keep_monthly": 6,
    # Audit-log retention in days (issue #261) — owned by
    # services/audit_retention.py. Default must match
    # audit_retention.DEFAULT_RETENTION_DAYS. 0 means keep forever.
    "audit_log_retention_days": 90,
    # Registration and invites (issue #210) — owned by services/registration.py.
    # Defaults must match registration.DEFAULTS. `registration_mode` is seeded
    # per-database at first boot (`open` where users already exist, `invite` on a
    # fresh install), so the value below is only ever the fallback for a read
    # that happens before the seed.
    **registration.DEFAULTS,
    # The update check (issue #463) — owned by services/update_check.py. Both
    # off: when enabled the server contacts api.github.com, and docs/privacy.md
    # promises no outbound call nobody asked for. `update_check_prompted` records
    # whether the admin has answered the System page's prompt.
    **update_check.DEFAULTS,
}

# ---------------------------------------------------------------------------
# What a non-admin is allowed to read (issue #263).
#
# The full settings dict is the operator's configuration: the Audiobookshelf
# URL, the transcription worker's URL, the filename patterns that describe the
# library's layout on disk, the backup schedule and retention. Secrets are
# masked, but the rest is exactly the reconnaissance an attacker wants and no
# reader screen has ever needed it.
#
# Below admin the response is this allow-list — derived from what the web
# actually reads outside the admin pages:
#
#   abs_enabled          web/src/pages/BookDetailPage.jsx — whether to offer the
#                        "enrich from Audiobookshelf" action
#   hardcover_configured web/src/components/MatchTab.jsx — which metadata
#                        provider to default to. A derived boolean, *not* the
#                        masked token: a non-admin learns only "an admin set
#                        one", never anything about the credential itself.
#   music_assistant_configured
#                        web/src/components/SpeakerPicker.jsx — whether to offer
#                        "Play on speaker" in the player. Derived the same way:
#                        enabled + URL + token on file, never the URL or token.
#
# Adding a key here means deciding it is safe for a stranger with an account.
# `tests/test_settings.py::test_settings_get_is_an_allowlist_below_admin` pins
# the exact set, so growing it is a deliberate act.
# ---------------------------------------------------------------------------
PLAIN_USER_SETTING_KEYS = (
    "abs_enabled",
    "hardcover_configured",
    "music_assistant_configured",
    # The login screens read the mode *before* anyone signs in, through the
    # unauthenticated `GET /api/auth/registration`. It is here as well so an
    # already-signed-in admin console and a plain user see the same one field,
    # and because "may strangers request an account" is not reconnaissance —
    # it is visible from the login page of every deployment (issue #210).
    "registration_mode",
)

# Computed on every read from the credential store; never a `system_settings`
# row. PUT drops them so a client that echoes the GET payload back cannot
# create a stale duplicate of the derived truth.
DERIVED_SETTING_KEYS = frozenset({
    "hardcover_configured", "google_books_key_from_env", "music_assistant_configured",
})


@router.get("/", response_model=Dict[str, Any])
async def get_settings(
    db: AsyncSession = Depends(get_db, scope="function"), user: User = Depends(get_current_user)
):
    """System settings: everything for an admin, an allow-list for everyone else."""
    full = await _all_settings(db)
    if user.has_role("admin"):
        return full
    return {k: full[k] for k in PLAIN_USER_SETTING_KEYS}


async def _all_settings(db: AsyncSession) -> Dict[str, Any]:
    """The complete settings dict, secrets masked. Admin-only via the route."""
    result = await db.execute(select(SystemSetting))
    settings_list = result.scalars().all()
    
    settings_dict = {}
    for s in settings_list:
        if s.key in ["ebook_filename_patterns", "audiobook_filename_patterns", "filename_patterns"]:
             settings_dict[s.key] = s.value.split("\n") if s.value else []
        else:
            # Cast back to correct type based on DEFAULT_SETTINGS
            if s.key in DEFAULT_SETTINGS:
                default_type = type(DEFAULT_SETTINGS[s.key])
                if default_type is bool:
                    settings_dict[s.key] = str(s.value).lower() == "true"
                elif default_type is int:
                    try:
                        settings_dict[s.key] = int(s.value)
                    except ValueError:
                        settings_dict[s.key] = DEFAULT_SETTINGS[s.key]
                else:
                    settings_dict[s.key] = s.value
            else:
                settings_dict[s.key] = s.value
            
    # merge with defaults if missing
    for key, val in DEFAULT_SETTINGS.items():
        if key not in settings_dict:
            settings_dict[key] = val

    # Mask abs_api_token: never expose the value. Show a placeholder if a
    # credential is on file (encrypted store), empty string otherwise.
    abs_token = await credential_store.get_credential(db, "abs")
    settings_dict["abs_api_token"] = _SECRET_PLACEHOLDER if abs_token else ""

    # Same masking for the Jetson shared secret.
    remote_key = await credential_store.get_credential(db, "transcription_remote")
    settings_dict["transcription_remote_key"] = _SECRET_PLACEHOLDER if remote_key else ""

    # And for the Hardcover metadata-provider token. `hardcover_configured` is
    # the non-secret form of the same fact — it is what MatchTab reads, for every
    # role, so the masked string never has to leave the admin payload.
    hardcover_token = await credential_store.get_credential(db, "hardcover")
    settings_dict["hardcover_api_token"] = _SECRET_PLACEHOLDER if hardcover_token else ""
    settings_dict["hardcover_configured"] = bool(hardcover_token)

    # The Google Books key (issue #739), masked like the others. When none is
    # saved but the environment provides one, say so, so the System page can
    # explain that lookups already have a key.
    google_key = await google_books.saved_key(db)
    settings_dict["google_books_api_key"] = _SECRET_PLACEHOLDER if google_key else ""
    settings_dict["google_books_key_from_env"] = not google_key and bool(app_config.google_books_api_key)

    # Music Assistant token, masked; `music_assistant_configured` is the
    # non-secret fact the player reads for every role.
    ma_token = await credential_store.get_credential(db, music_assistant.CREDENTIAL)
    settings_dict["music_assistant_token"] = _SECRET_PLACEHOLDER if ma_token else ""
    settings_dict["music_assistant_configured"] = bool(
        settings_dict.get("music_assistant_enabled") is True
        and settings_dict.get("music_assistant_url") and ma_token
    )

    return settings_dict

@router.put("/", response_model=Dict[str, Any])
async def update_settings(
    new_settings: Dict[str, Any],
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_admin_user)
):
    """Update system settings."""
    # Validate the off-hours window up front, against the values already on
    # file — a partial edit ("just move the start time") can still produce an
    # ambiguous start == end window. Raising here means a rejected PUT writes
    # nothing at all, including the valid keys sent alongside it.
    if set(offhours.DEFAULTS) & set(new_settings):
        stored_rows = await db.execute(
            select(SystemSetting).where(SystemSetting.key.in_(tuple(offhours.DEFAULTS)))
        )
        stored = {s.key: s.value for s in stored_rows.scalars().all()}
        try:
            offhours.validate_settings(new_settings, stored=stored)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    # Filename patterns are validated here, once, instead of failing per file
    # during a scan (issue #354). The old failure mode was a warning per file
    # for every file in the library and no metadata from any of them — visible
    # only to whoever read the log. Rejected before anything is written, so a
    # bad pattern takes the rest of the PUT down with it rather than half-saving.
    _PATTERN_KEYS = ("ebook_filename_patterns", "audiobook_filename_patterns")
    for key in _PATTERN_KEYS:
        if key not in new_settings:
            continue
        value = new_settings[key]
        patterns = value if isinstance(value, list) else str(value).split("\n")
        try:
            validate_patterns(patterns)
        except PatternError as e:
            raise HTTPException(status_code=422, detail=f"{key}: {e}")

    # The remote timeout is honoured as stored since #248, so a typo here would
    # abandon every transcription seconds in. Rejected before anything is
    # written, so a bad value takes the rest of the PUT down with it.
    if "transcription_remote_timeout" in new_settings:
        from services.transcription_providers import MIN_REMOTE_TIMEOUT_SEC

        try:
            timeout = int(new_settings["transcription_remote_timeout"])
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=422,
                detail="transcription_remote_timeout must be a whole number of seconds",
            )
        if timeout < MIN_REMOTE_TIMEOUT_SEC:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"transcription_remote_timeout must be at least "
                    f"{MIN_REMOTE_TIMEOUT_SEC}s — the worker request blocks for "
                    f"the whole transcription, so a short timeout fails every job"
                ),
            )

    # Registration mode and its bounds (issue #210). Rejected before anything is
    # written: an unrecognised mode would fall through to "not open" and quietly
    # close a server nobody meant to close.
    try:
        registration.validate_settings(new_settings)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    # A language code Whisper doesn't know fails every chunk of every job, and
    # the failure surfaces hours later as an empty transcript rather than a
    # rejected setting. Validate (and normalise) before anything is written.
    if "transcription_language" in new_settings:
        from services.transcription_providers import SUPPORTED_LANGUAGES

        raw = new_settings["transcription_language"]
        language = "" if raw is None else str(raw).strip().lower()
        if language not in SUPPORTED_LANGUAGES:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"transcription_language must be empty (auto-detect) or one "
                    f"of: {', '.join(c for c in SUPPORTED_LANGUAGES if c)}"
                ),
            )
        new_settings["transcription_language"] = language

    # The Music Assistant URL is checked for shape here (http/https, a host, no
    # credentials); where it resolves is checked at request time by the SSRF
    # guard, since a LAN name may resolve differently later.
    if "music_assistant_url" in new_settings:
        raw = new_settings["music_assistant_url"]
        raw = "" if raw is None else str(raw).strip()
        if raw:
            try:
                raw = music_assistant.validate_url(raw)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=f"music_assistant_url {e}")
        new_settings["music_assistant_url"] = raw

    for key, value in new_settings.items():
        # Derived, read-only view keys (hardcover_configured) are computed on
        # read. A client that round-trips the GET payload must not persist one
        # as a settings row.
        if key in DERIVED_SETTING_KEYS:
            continue

        # Route abs_api_token through the encrypted credential store. An empty
        # string clears the credential; the placeholder means "leave unchanged"
        # (so a UI that round-trips the masked GET doesn't wipe the secret).
        if key == "abs_api_token":
            if value is None or value == _SECRET_PLACEHOLDER:
                continue
            if value == "":
                await credential_store.delete_credential(db, "abs")
            else:
                await credential_store.set_credential(db, "abs", str(value))
            continue

        if key == "transcription_remote_key":
            if value is None or value == _SECRET_PLACEHOLDER:
                continue
            if value == "":
                await credential_store.delete_credential(db, "transcription_remote")
            else:
                await credential_store.set_credential(db, "transcription_remote", str(value))
            continue

        if key == "hardcover_api_token":
            if value is None or value == _SECRET_PLACEHOLDER:
                continue
            if value == "":
                await credential_store.delete_credential(db, "hardcover")
            else:
                await credential_store.set_credential(db, "hardcover", str(value))
            continue

        if key == "music_assistant_token":
            if value is None or value == _SECRET_PLACEHOLDER:
                continue
            if str(value).strip() == "":
                await credential_store.delete_credential(db, music_assistant.CREDENTIAL)
            else:
                await credential_store.set_credential(db, music_assistant.CREDENTIAL, str(value).strip())
            continue

        if key == "google_books_api_key":
            if value is None or value == _SECRET_PLACEHOLDER:
                continue
            if str(value).strip() == "":
                await credential_store.delete_credential(db, google_books.CREDENTIAL)
            else:
                await credential_store.set_credential(db, google_books.CREDENTIAL, str(value).strip())
            continue

        # Serialize before saving
        if key in ["ebook_filename_patterns", "audiobook_filename_patterns"] and isinstance(value, list):
            value = "\n".join(value)
        else:
            value = str(value)

        result = await db.execute(select(SystemSetting).where(SystemSetting.key == key))
        setting = result.scalar_one_or_none()

        if setting:
            setting.value = value
        else:
            setting = SystemSetting(key=key, value=value)
            db.add(setting)

    await db.commit()
    # The per-IP register bucket reads its limit through a cache in
    # services/registration; drop it so a change here applies to the next
    # request rather than the one after it.
    registration.forget_cached_settings()
    # Enabling the update check runs one immediately (issue #463), in the
    # background: otherwise an admin waits up to six hours to learn it works,
    # and this request must not wait on GitHub.
    if str(new_settings.get("update_check_enabled", "")).lower() == "true":
        update_check.kick()
    # A new worker URL is probed once straight away for the same reason; the
    # version line on the System page would otherwise lag the setting by hours.
    if "transcription_remote_url" in new_settings:
        update_check.kick_worker()
    # The caller is an admin (get_admin_user above), so echo the full dict —
    # not the reader allow-list they would get from the route function.
    return await _all_settings(db)

@router.post("/test-abs")
async def test_abs_connection(
    body: TestAbsRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_admin_user),
):
    """Test the connection to an Audiobookshelf server."""
    import httpx

    url, token = body.url, body.token

    if not url:
        raise HTTPException(status_code=400, detail="URL is required")

    try:
        await assert_safe_url_async(url, allow_private=True)
    except UnsafeUrlError as e:
        raise HTTPException(status_code=400, detail=f"Invalid URL: {e}")

    # Prefer an explicitly-passed token over the one already on file, same
    # fallback as test-remote. A UI that round-trips the masked GET value
    # (the "********" placeholder) or leaves the field blank should still
    # test against the real stored credential, not fail or send the mask.
    api_token = token if (token and token != _SECRET_PLACEHOLDER) else await credential_store.get_credential(db, "abs")
    if not api_token:
        raise HTTPException(status_code=400, detail="API token is required")

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                f"{url.rstrip('/')}/api/libraries",
                headers={"Authorization": f"Bearer {api_token}"},
            )
            r.raise_for_status()
            libraries = r.json().get("libraries", [])
            book_libs = [lib["name"] for lib in libraries if lib.get("mediaType") == "book"]
            return {
                "success": True,
                "library_count": len(libraries),
                "book_libraries": book_libs,
            }
    except httpx.RequestError as e:
        raise HTTPException(status_code=400, detail=f"Connection failed: {str(e)}")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401:
            raise HTTPException(status_code=400, detail="Authentication failed — check your API token")
        raise HTTPException(status_code=400, detail=f"Server returned HTTP {e.response.status_code}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")


@router.post("/test-music-assistant", response_model=MusicAssistantTestResult)
async def test_music_assistant_connection(
    body: TestMusicAssistantRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_admin_user),
):
    """Check a Music Assistant connection: `/info` (no token) for the version,
    then two authenticated commands, which is what proves the token.

    Same placeholder fallback as test-abs: the mask or an empty field tests the
    token already saved. The URL is admin-supplied and expected on the LAN, so
    private addresses are allowed; loopback and link-local are not.
    """
    url = (body.url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="URL is required")
    try:
        url = music_assistant.validate_url(url)
        await assert_safe_url_async(url, allow_private=True)
    except ValueError as e:  # UnsafeUrlError is a ValueError
        raise HTTPException(status_code=400, detail=f"Invalid URL: {e}")

    token = body.token if (body.token and body.token != _SECRET_PLACEHOLDER) else \
        await credential_store.get_credential(db, music_assistant.CREDENTIAL)
    if not token:
        raise HTTPException(status_code=400, detail="A Music Assistant token is required")

    conn = music_assistant.Connection(url=url, token=token)
    try:
        info = await music_assistant.server_info(url)
        players = await music_assistant.get_players(conn)
        providers = await music_assistant.get_providers(conn)
    except music_assistant.AuthRefused:
        raise HTTPException(status_code=400, detail="Music Assistant refused the token — create a long-lived "
                                                    "token in your Music Assistant profile")
    except music_assistant.Unreachable as e:
        # Say what an operator can act on, not httpx's exception class.
        if e.status == 504:
            detail = ("Could not reach Music Assistant: it did not answer in time. Check the address, "
                      "and that a firewall lets the Tandem server reach it.")
        elif url.lower().startswith("https://"):
            # Music Assistant's own port speaks plain HTTP, and https:// against
            # it dies in the TLS handshake exactly as a closed port would.
            detail = ("Could not reach Music Assistant over https. Its own port (8095) is plain HTTP: "
                      "try the same address starting with http://, unless it sits behind an HTTPS proxy.")
        else:
            detail = ("Could not reach Music Assistant: the connection failed. Check the address and "
                      "port, and that a firewall lets the Tandem server reach it.")
        raise HTTPException(status_code=400, detail=detail)
    except music_assistant.MusicAssistantError as e:
        raise HTTPException(status_code=400, detail=str(e))

    version = info.get("server_version")
    schema = info.get("schema_version")
    tandem = [p for p in (providers if isinstance(providers, list) else [])
              if isinstance(p, dict) and p.get("domain") == music_assistant.PROVIDER_DOMAIN]
    return {
        "success": True,
        "server_version": version if isinstance(version, str) else None,
        "schema_version": schema if isinstance(schema, int) and not isinstance(schema, bool) else None,
        "player_count": len(players) if isinstance(players, list) else 0,
        "tandem_provider_count": len(tandem),
    }


@router.post("/test-hardcover")
async def test_hardcover_connection(
    body: TestHardcoverRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_admin_user),
):
    """Validate a Hardcover API token by running the trivial `me` query.
    Same placeholder/stored-credential fallback semantics as test-abs."""
    import httpx

    token = body.token

    api_token = token if (token and token != _SECRET_PLACEHOLDER) else await credential_store.get_credential(db, "hardcover")
    if not api_token:
        raise HTTPException(status_code=400, detail="API token is required")

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(
                "https://api.hardcover.app/v1/graphql",
                json={"query": "query { me { username } }"},
                headers={"Authorization": f"Bearer {api_token}"},
            )
            r.raise_for_status()
            body = r.json()
    except httpx.RequestError as e:
        raise HTTPException(status_code=400, detail=f"Connection failed: {str(e)}")
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (401, 403):
            raise HTTPException(status_code=400, detail="Authentication failed — check your API token")
        raise HTTPException(status_code=400, detail=f"Server returned HTTP {e.response.status_code}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")

    # Hasura reports a bad token as a 200 with an errors array.
    me = (body.get("data") or {}).get("me") or []
    if body.get("errors") or not me:
        raise HTTPException(status_code=400, detail="Authentication failed — check your API token")

    return {"success": True, "username": me[0].get("username")}


@router.post("/test-google-books", response_model=KeyTestResult)
async def test_google_books_key(
    body: TestGoogleBooksRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_admin_user),
):
    """Check a Google Books API key with one small search (issue #739). The
    placeholder or an empty field tests the key already in use - the saved one,
    else the environment's."""
    import httpx

    key = body.key.strip() if body.key and body.key != _SECRET_PLACEHOLDER else await google_books.api_key(db)
    if not key:
        raise HTTPException(status_code=400, detail="Enter an API key to test")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(
                "https://www.googleapis.com/books/v1/volumes",
                params={"q": "isbn:9780141439518", "maxResults": 1, "key": key},
            )
    except httpx.RequestError as e:
        raise HTTPException(status_code=400, detail=f"Could not reach Google Books: {e.__class__.__name__}")

    if r.status_code == 200:
        return {"success": True}
    try:
        reasons = {err.get("reason") for err in r.json()["error"]["errors"]}
    except Exception:
        reasons = set()
    if r.status_code == 429 or reasons & {"dailyLimitExceeded", "rateLimitExceeded", "quotaExceeded",
                                          "userRateLimitExceeded"}:
        raise HTTPException(status_code=400, detail="Google accepted the key, but its daily limit is used up. "
                                                    "Try again tomorrow.")
    if r.status_code in (400, 401, 403):
        raise HTTPException(status_code=400, detail="Google rejected the key. Check it, and that the Books API "
                                                    "is enabled for its project.")
    raise HTTPException(status_code=400, detail=f"Google Books answered HTTP {r.status_code}")


@router.post("/transcription-remote-key/generate")
async def generate_transcription_remote_key(
    db: AsyncSession = Depends(get_db, scope="function"), _: User = Depends(get_admin_user)
):
    """
    Generate and persist a new shared secret for the Jetson transcription
    server. Returned once, in plaintext, so the admin can copy it into the
    Jetson's TRANSCRIPTION_API_KEY — it's stored encrypted from here on and
    GET /api/settings only ever returns the masked placeholder for it.
    """
    key = secrets.token_urlsafe(32)
    await credential_store.set_credential(db, "transcription_remote", key)
    await db.commit()
    return {"key": key}


@router.post("/test-remote")
async def test_remote_connection(
    body: TestRemoteRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User = Depends(get_admin_user),
):
    """
    Test the connection to a remote transcription server from the backend.
    This avoids CORS and VPN routing issues where the frontend browser
    cannot reach a local LAN IP like the Jetson directly.
    """
    import httpx

    url, key = body.url, body.key

    if not url:
        raise HTTPException(status_code=400, detail="URL is required")

    try:
        await assert_safe_url_async(url, allow_private=True)
    except UnsafeUrlError as e:
        raise HTTPException(status_code=400, detail=f"Invalid URL: {e}")

    # Prefer an explicitly-passed key (e.g. just generated but not yet saved
    # to the URL field's sibling state) over the one already on file.
    api_key = key or await credential_store.get_credential(db, "transcription_remote")
    if not api_key:
        raise HTTPException(status_code=400, detail="Remote Server API Key is required")

    full_url = url if url.endswith("/v1/health") else f"{url.rstrip('/')}/v1/health"

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(
                full_url, headers={"Authorization": f"Bearer {api_key}"}
            )
            response.raise_for_status()
            data = response.json()
            return {
                "success": True,
                "gpu_available": data.get("gpu_available", False),
                "gpu_name": data.get("gpu_name"),
                "model_loaded": data.get("model_loaded", False),
                # Since #106 the worker loads on demand and unloads when idle,
                # so "not loaded" is a resting state rather than a fault. Older
                # workers don't send this — the UI falls back to model_loaded.
                "model_state": data.get("model_state"),
            }
    except httpx.RequestError as e:
        raise HTTPException(status_code=400, detail=f"Connection failed: {str(e)}")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401:
            raise HTTPException(status_code=400, detail="Authentication failed — check the Remote Server API Key")
        raise HTTPException(status_code=400, detail=f"Server returned HTTP {e.response.status_code}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Integration error: {str(e)}")
