"""Stub of music_assistant.models.music_provider / models.provider (stable branch).

Mirrors ``Provider.__init__``, ``instance_id``, ``domain``, ``get_setup_value`` (setup
data first, then config values) and the ``MusicProvider`` defaults the glue relies on.
``sync_library`` keeps only the audiobook path of ``_sync_library_audiobooks``: each item
the provider lists goes to ``mass.music.audiobooks.add_item_to_library``.
"""

from __future__ import annotations

import logging
from typing import Any


class MusicProvider:
    def __init__(
        self,
        mass: Any,
        manifest: Any,
        config: Any,
        supported_features: set[Any] | None = None,
    ) -> None:
        self.mass = mass
        self.manifest = manifest
        self.config = config
        self._supported_features = supported_features or set()
        self.logger = logging.getLogger(f"music_assistant.providers.{manifest.domain}")
        self.available = False
        self.unloaded = False

    @property
    def supported_features(self) -> set[Any]:
        return self._supported_features

    @property
    def domain(self) -> str:
        return self.manifest.domain

    @property
    def instance_id(self) -> str:
        return self.config.instance_id

    @property
    def is_streaming_provider(self) -> bool:
        return True

    @property
    def instance_name_postfix(self) -> str | None:
        return None

    def get_config_value(self, key: str, default: Any = None) -> Any:
        return self.config.get_value(key, default)

    def get_setup_value(self, key: str, default: Any = None) -> Any:
        # The real one decrypts strings from storage; the stub's setup_data is plain.
        if key in self.config.setup_data:
            return self.config.setup_data[key]
        return self.get_config_value(key, default)

    async def sync_library(self, media_type: Any) -> None:
        """Real base: lists the provider's library into Music Assistant's (audiobooks only)."""
        if getattr(media_type, "value", media_type) != "audiobook":
            raise NotImplementedError(f"stub: no library sync for {media_type}")
        async for prov_item in self.get_library_audiobooks():  # type: ignore[attr-defined]
            await self.mass.music.audiobooks.add_item_to_library(prov_item)

    async def handle_async_init(self) -> None:
        """Real base: no-op."""

    async def unload(self, is_removed: bool = False) -> None:
        self.unloaded = True
