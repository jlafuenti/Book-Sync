"""The setup flow: URL and key are checked before Music Assistant stores them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
from music_assistant.models.setup_flow import SetupFlowError, SetupSession
from music_assistant_models.enums import ConfigEntryType

from fake_tandem import API_KEY
from tandem.constants import CONF_API_KEY, CONF_URL, CONF_USERNAME
from tandem.setup_flow import AUTH_FAILED, run_setup


@dataclass
class Context:
    setup_data: dict[str, Any] = field(default_factory=dict)


class Mass:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.http_session = session


class ScriptedSession(SetupSession):
    """Answers each form with the next scripted submission."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        answers: list[dict[str, Any]],
        setup_data: dict[str, Any] | None = None,
        finish_errors: list[SetupFlowError] | None = None,
    ) -> None:
        self.mass = Mass(session)
        self.context = Context(dict(setup_data or {}))
        self._answers = list(answers)
        self._finish_errors = list(finish_errors or [])
        self.forms: list[tuple[list[Any], dict[str, str] | None]] = []
        self.finished: dict[str, Any] | None = None

    async def form(self, entries, step_id="user", errors=None, last_step=False):  # type: ignore[no-untyped-def]
        self.forms.append((entries, errors))
        if not self._answers:
            raise AssertionError("the flow asked again after the script ran out")
        return self._answers.pop(0)

    async def finish(self, values: dict[str, Any]) -> dict[str, str]:
        if self._finish_errors:
            raise self._finish_errors.pop(0)
        self.finished = dict(values)
        return {"instance_id": "tandem--x"}


async def test_valid_url_and_key_finish(http_session: aiohttp.ClientSession, base_url: str) -> None:
    s = ScriptedSession(http_session, [{CONF_URL: base_url + "/", CONF_API_KEY: API_KEY}])
    await run_setup(s)
    assert s.finished == {CONF_URL: base_url, CONF_API_KEY: API_KEY, CONF_USERNAME: "reader"}
    entries, errors = s.forms[0]
    assert errors is None
    by_key = {e.key: e for e in entries}
    assert by_key[CONF_API_KEY].type == ConfigEntryType.SECURE_STRING
    assert by_key[CONF_API_KEY].required is True
    assert by_key[CONF_URL].required is True
    assert by_key[CONF_URL].label == "Tandem URL"


async def test_a_refused_key_reprompts(http_session: aiohttp.ClientSession, base_url: str) -> None:
    s = ScriptedSession(
        http_session,
        [
            {CONF_URL: base_url, CONF_API_KEY: "tandem_" + "y" * 24},
            {CONF_URL: base_url, CONF_API_KEY: API_KEY},
        ],
    )
    await run_setup(s)
    assert s.forms[1][1] == {"base": AUTH_FAILED}
    assert s.finished is not None and s.finished[CONF_API_KEY] == API_KEY


async def test_a_bad_url_reprompts_on_the_url_field(
    http_session: aiohttp.ClientSession, base_url: str
) -> None:
    s = ScriptedSession(
        http_session,
        [
            {CONF_URL: "tandem.example.com", CONF_API_KEY: API_KEY},
            {CONF_URL: base_url, CONF_API_KEY: API_KEY},
        ],
    )
    await run_setup(s)
    assert set(s.forms[1][1] or {}) == {CONF_URL}


async def test_an_unreachable_url_reprompts(
    http_session: aiohttp.ClientSession, base_url: str
) -> None:
    s = ScriptedSession(
        http_session,
        [
            {CONF_URL: "http://127.0.0.1:9", CONF_API_KEY: API_KEY},
            {CONF_URL: base_url, CONF_API_KEY: API_KEY},
        ],
    )
    await run_setup(s)
    base_error = (s.forms[1][1] or {})["base"]
    assert "Could not reach Tandem" in base_error
    assert API_KEY not in base_error


async def test_reconfigure_keeps_the_saved_key_when_left_blank(
    http_session: aiohttp.ClientSession, base_url: str
) -> None:
    s = ScriptedSession(
        http_session,
        [{CONF_URL: base_url, CONF_API_KEY: ""}],
        setup_data={CONF_URL: "https://tandem.example.com", CONF_API_KEY: API_KEY},
    )
    await run_setup(s)
    entries, _ = s.forms[0]
    by_key = {e.key: e for e in entries}
    assert by_key[CONF_API_KEY].value is None  # the secret is not sent back to the form
    assert by_key[CONF_API_KEY].required is False
    assert by_key[CONF_URL].value == "https://tandem.example.com"
    assert s.finished is not None and s.finished[CONF_API_KEY] == API_KEY


async def test_a_missing_key_reprompts(http_session: aiohttp.ClientSession, base_url: str) -> None:
    s = ScriptedSession(
        http_session,
        [{CONF_URL: base_url, CONF_API_KEY: ""}, {CONF_URL: base_url, CONF_API_KEY: API_KEY}],
    )
    await run_setup(s)
    assert set(s.forms[1][1] or {}) == {CONF_API_KEY}


async def test_a_failed_load_reprompts(http_session: aiohttp.ClientSession, base_url: str) -> None:
    s = ScriptedSession(
        http_session,
        [{CONF_URL: base_url, CONF_API_KEY: API_KEY}, {CONF_URL: base_url, CONF_API_KEY: API_KEY}],
        finish_errors=[SetupFlowError("load failed", translation_key="login_failed")],
    )
    await run_setup(s)
    assert s.forms[1][1] == {"base": "login_failed"}
    assert s.finished is not None


@pytest.mark.parametrize("entry_key", [CONF_URL, CONF_API_KEY])
async def test_entries_carry_their_own_labels(
    http_session: aiohttp.ClientSession, base_url: str, entry_key: str
) -> None:
    s = ScriptedSession(http_session, [{CONF_URL: base_url, CONF_API_KEY: API_KEY}])
    await run_setup(s)
    entry = next(e for e in s.forms[0][0] if e.key == entry_key)
    assert entry.label
    assert entry.description
