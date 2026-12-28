import io
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pytest
from scipy import signal
from scipy.io import wavfile

from speaker_sync.delay_ir import MAX_DELAY_MS, delay_ir_upload_payload, delay_ir_wav


def test_ir_is_a_single_click_at_the_right_sample():
    rate, ir = wavfile.read(io.BytesIO(delay_ir_wav(120.0)))
    assert rate == 48_000 and ir.dtype == np.float32
    assert np.count_nonzero(ir) == 1 and ir[5760] == 1.0 and len(ir) == 5761


@pytest.mark.parametrize("bad", [0, -5, MAX_DELAY_MS + 1])
def test_out_of_range_delays_are_refused(bad):
    with pytest.raises(ValueError):
        delay_ir_wav(bad)


def test_upload_payload_shape():
    p = delay_ir_upload_payload(87.5)
    assert set(p) == {"name", "data"} and "87.5 ms" in p["name"] and len(p["data"]) > 100


def _ffmpeg_has_irnorm() -> bool:
    if shutil.which("ffmpeg") is None:
        return False
    out = subprocess.run(["ffmpeg", "-hide_banner", "-h", "filter=afir"], capture_output=True, text=True).stdout
    return "irnorm" in out


@pytest.mark.skipif(not _ffmpeg_has_irnorm(), reason="needs an ffmpeg whose afir has irnorm (Music Assistant's has it)")
@pytest.mark.parametrize("ms", [50, 120, 333])
def test_ffmpeg_afir_delays_by_exactly_that_many_samples(ms):
    """The way Music Assistant applies it: afir=irnorm=1. Delay must be exact and the level unchanged."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        rng = np.random.default_rng(3)
        x = np.zeros(48_000 * 2, dtype=np.float32)
        x[4_800:4_800 + 9_600] = rng.normal(0, 0.1, 9_600).astype(np.float32)
        wavfile.write(d / "in.wav", 48_000, np.stack([x, x], axis=1))
        (d / "ir.wav").write_bytes(delay_ir_wav(ms))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", d / "in.wav", "-i", d / "ir.wav",
                        "-filter_complex", "[0][1]afir=irnorm=1", "-c:a", "pcm_f32le", d / "out.wav"], check=True)
        _, y = wavfile.read(d / "out.wav")
        y = y[:, 0]
        n = min(len(x), len(y))
        c = signal.fftconvolve(y[:n], x[:n][::-1], mode="full")
        assert int(np.argmax(c)) - (n - 1) == round(ms * 48)
        assert np.max(np.abs(y)) == pytest.approx(np.max(np.abs(x)), rel=1e-3)
