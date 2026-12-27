"""Speaker Sync plugin for Music Assistant.

The heavy Music Assistant imports live in provider.py and are loaded inside setup(),
so ``speaker_sync.analysis`` can be imported and unit tested without Music Assistant.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    from .provider import SUPPORTED_FEATURES, SpeakerSyncPlugin  # noqa: PLC0415

    return SpeakerSyncPlugin(mass, manifest, config, SUPPORTED_FEATURES)
