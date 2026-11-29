"""Stub of music_assistant.models.setup_flow (stable branch): the error and the session."""

from __future__ import annotations

from typing import Any


class SetupFlowError(Exception):
    def __init__(self, message: str, translation_key: str | None = None) -> None:
        super().__init__(message)
        self.translation_key = translation_key


class SetupSession:
    """Only what a flow author calls: ``mass``, ``context``, ``form`` and ``finish``.

    Tests subclass it to script the user's answers.
    """

    mass: Any
    context: Any

    async def form(
        self,
        entries: list[Any],
        step_id: str = "user",
        errors: dict[str, str] | None = None,
        last_step: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def finish(self, values: dict[str, Any]) -> dict[str, str]:
        raise NotImplementedError
