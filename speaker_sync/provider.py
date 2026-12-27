"""Music Assistant plugin provider. Skeleton: analysis only, nothing is applied to players yet.

NOT yet run against a live Music Assistant. The class layout and the setup() signature follow
the built-in Party plugin (music_assistant/providers/party) of Music Assistant 2.11.x.
"""

from __future__ import annotations

import base64
import io
import wave
from typing import TYPE_CHECKING, Any

import numpy as np
from music_assistant_models.auth import Scope
from music_assistant_models.errors import InvalidDataError

from music_assistant.models.plugin import PluginProvider

from . import analysis

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.config_entries import ConfigEntry, ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant

SUPPORTED_FEATURES: set[ProviderFeature] = set()
MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # about 80 s of 48 kHz 16-bit mono


def _read_wav(data: bytes) -> tuple[np.ndarray, int]:
    """Decode a PCM16 WAV into a float array in [-1, 1] and its sample rate."""
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if wav.getsampwidth() != 2:
                raise InvalidDataError("Only 16-bit PCM WAV recordings are supported")
            channels, rate = wav.getnchannels(), wav.getframerate()
            raw = wav.readframes(wav.getnframes())
    except wave.Error as err:
        raise InvalidDataError(f"Not a valid WAV file: {err}") from err
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


class SpeakerSyncPlugin(PluginProvider):
    """Speaker Sync plugin."""

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature],
    ) -> None:
        """Initialize the plugin."""
        super().__init__(mass, manifest, config, supported_features)
        self._unregister_handles: list[Callable[[], None]] = []

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return config entries. None yet."""
        return ()

    async def loaded_in_mass(self) -> None:
        """Register the API commands once loaded."""
        self._unregister_handles.append(
            self.mass.register_api_command(
                "speaker_sync/analyse_recording",
                self.analyse_recording,
                required_scope=Scope.PLAYERS_READ,
            )
        )

    async def unload(self, is_removed: bool = False) -> None:
        """Unregister the API commands."""
        for unregister in self._unregister_handles:
            unregister()
        self._unregister_handles.clear()
        await super().unload(is_removed)

    async def analyse_recording(self, wav_base64: str) -> dict[str, Any]:
        """
        Measure the reference/target offset in one phone recording.

        :param wav_base64: base64 of a PCM16 WAV recorded while the reference speaker played the
            up-sweep and the target speaker the down-sweep (see analysis.make_test_signal).
        :return: target_lag_ms (positive: target plays later), spread_ms, bursts_used, quality;
            or {"ok": False} when the recording could not be trusted.
        """
        try:
            data = base64.b64decode(wav_base64, validate=True)
        except ValueError as err:
            raise InvalidDataError("wav_base64 is not valid base64") from err
        if len(data) > MAX_UPLOAD_BYTES:
            raise InvalidDataError("Recording is too large")
        samples, rate = _read_wav(data)
        result = await self.mass.loop.run_in_executor(None, analysis.measure_pair, samples, rate)
        if result is None:
            return {"ok": False, "reason": "no clear test sounds found in the recording"}
        return {
            "ok": True,
            "target_lag_ms": round(result.target_lag_ms, 2),
            "spread_ms": round(result.spread_ms, 2),
            "bursts_used": result.bursts_used,
            "quality": round(result.quality, 1),
        }
