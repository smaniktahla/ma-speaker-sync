"""A pure delay, expressed as the convolution impulse response Music Assistant already knows how to apply.

Music Assistant's DSP has no delay stage, but it has a convolution stage (ffmpeg ``afir=irnorm=1``). An impulse
response that is a single click N samples in front of silence is an exact delay of N samples at unity gain. Checked
against Music Assistant 2.11.3's own ffmpeg: 50, 120 and 450 ms came out as 2400, 5760 and 21600 samples (exact),
unity level, about 26 ms of processing per 4 s of audio whatever the delay.

Only a positive delay is possible, and Music Assistant refuses impulse responses over 30 s, so the practical range is
0 to a few seconds. Pure functions, no Music Assistant imports.
"""

from __future__ import annotations

import base64
import io

import numpy as np
from scipy.io import wavfile

MAX_DELAY_MS = 5_000          # same ceiling as Sendspin's static delay; a longer lag is a different problem
DEFAULT_RATE = 48_000


def delay_ir_wav(delay_ms: float, sample_rate: int = DEFAULT_RATE) -> bytes:
    """Mono float32 WAV whose only non-zero sample is a 1.0 exactly delay_ms in. Raises ValueError outside range."""
    if not 0 < delay_ms <= MAX_DELAY_MS:
        raise ValueError(f"delay must be above 0 and at most {MAX_DELAY_MS} ms, got {delay_ms}")
    n = int(round(delay_ms * sample_rate / 1000.0))
    ir = np.zeros(n + 1, dtype=np.float32)
    ir[n] = 1.0
    buf = io.BytesIO()
    wavfile.write(buf, sample_rate, ir)
    return buf.getvalue()


def delay_ir_upload_payload(delay_ms: float, sample_rate: int = DEFAULT_RATE) -> dict[str, str]:
    """Arguments for Music Assistant's ``config/dsp_irs/upload`` command."""
    return {
        "name": f"speaker-sync delay {delay_ms:g} ms",
        "data": base64.b64encode(delay_ir_wav(delay_ms, sample_rate)).decode(),
    }
