"""Interactive setup for a Tandem provider instance: base URL and API key.

Music Assistant runs ``run_setup`` when the provider is added (and when it is
reconfigured). The key is checked against ``GET /api/auth/me`` here, so a wrong URL or
a dead key is reported on the form instead of as a failed provider. The collected
values are stored as the instance's setup data (secrets encrypted at rest by Music
Assistant) and read back by the provider with ``get_setup_value``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from music_assistant.models.setup_flow import SetupFlowError
from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from .client import TandemAuthError, TandemClient, TandemError, normalize_base_url
from .constants import CONF_API_KEY, CONF_URL, CONF_USERNAME

if TYPE_CHECKING:
    from music_assistant.models.setup_flow import SetupSession

# A provider outside Music Assistant's tree has no compiled translations, so the
# labels are set here; Music Assistant replaces them only when it has a translation.
_ENTRIES = (
    ConfigEntry(
        key=CONF_URL,
        type=ConfigEntryType.STRING,
        required=True,
        label="Tandem URL",
        description="The address you open Tandem at, e.g. https://tandem.example.com",
    ),
    ConfigEntry(
        key=CONF_API_KEY,
        type=ConfigEntryType.SECURE_STRING,
        required=True,
        label="API key",
        description=(
            "Make one in Tandem under Account, Connected apps, Connect an app. "
            "One instance per Tandem account."
        ),
    ),
)

AUTH_FAILED = (
    "Tandem refused the API key. It may be mistyped, expired or revoked, or the "
    "account's password was changed since it was made. Make a new key in Tandem "
    "under Account, Connected apps."
)


def _unreachable(err: TandemError) -> str:
    if err.status is None:
        return "Could not reach Tandem at that URL. Check the address and that the server is up."
    return (
        f"That URL answered HTTP {err.status}, not like a Tandem server. "
        "Use the address you open Tandem at in a browser."
    )


async def validate(
    session_mass: Any, setup_data: dict[str, Any]
) -> tuple[dict[str, str], str | None]:
    """Check URL and key; returns (form errors, username). No errors means valid."""
    try:
        url = normalize_base_url(setup_data.get(CONF_URL))
    except ValueError as err:
        return {CONF_URL: str(err)}, None
    key = str(setup_data.get(CONF_API_KEY) or "").strip()
    if not key:
        return {CONF_API_KEY: "Enter the API key you made in Tandem."}, None
    setup_data[CONF_URL] = url
    setup_data[CONF_API_KEY] = key
    try:
        me = await TandemClient(session_mass.http_session, url, key).get_me()
    except TandemAuthError:
        return {"base": AUTH_FAILED}, None
    except TandemError as err:
        return {"base": _unreachable(err)}, None
    username = me.get("username")
    return {}, username if isinstance(username, str) else None


async def run_setup(session: SetupSession) -> None:
    """Collect URL and API key, check them, and create the provider."""
    errors: dict[str, str] | None = None
    setup_data = dict(session.context.setup_data)
    while True:
        have_key = bool(setup_data.get(CONF_API_KEY))
        entries = [
            replace(
                entry,
                # a secret is never sent back to the form; a blank field keeps it
                value=None if entry.key == CONF_API_KEY else setup_data.get(entry.key, entry.value),
                required=entry.required and not (entry.key == CONF_API_KEY and have_key),
            )
            for entry in _ENTRIES
        ]
        submitted = await session.form(entries, step_id="user", errors=errors, last_step=True)
        setup_data.update(
            (key, value)
            for key, value in submitted.items()
            if key != CONF_API_KEY or value not in (None, "")
        )
        errors, username = await validate(session.mass, setup_data)
        if errors:
            continue
        setup_data[CONF_USERNAME] = username
        try:
            await session.finish(setup_data)
            return
        except SetupFlowError as err:
            errors = {"base": err.translation_key or str(err)}
