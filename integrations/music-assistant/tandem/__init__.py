"""Tandem audiobooks for Music Assistant.

Music Assistant loads this package as ``music_assistant.providers.tandem`` and calls
:func:`setup`. The provider class lives in ``provider.py`` and is imported only from
``setup``, so ``client``, ``mapping``, ``progress`` and ``proxy`` stay importable (and
testable) without Music Assistant installed. See README.md next to this package.
"""

from __future__ import annotations

import asyncio
import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Create the provider instance for one Tandem account."""
    # Imported in a thread, as Music Assistant imports provider modules, so the
    # first load does not stall its event loop.
    provider = await asyncio.to_thread(importlib.import_module, ".provider", __name__)
    return provider.TandemProvider(mass, manifest, config, provider.SUPPORTED_FEATURES)
