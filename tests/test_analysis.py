import numpy as np
import pytest

from speaker_sync import analysis as a

FS = a.SAMPLE_RATE


def _recording(lag_ms: float, snr_db: float | None = 0.0, seed: int = 1, lead_s: float = 1.3):
    """Fake what a phone hears: both speakers, the target lag_ms later, plus noise and an echo."""
    rng = np.random.default_rng(seed)
    ref, tgt = a.make_test_signal(True), a.make_test_signal(False)
    lag = int(round(lag_ms * FS / 1000.0))
    total = int((a.BURSTS * a.BURST_SPACING_S + 3.0) * FS)
    rec = np.zeros(total)
    lead = int(lead_s * FS)
    rec[lead : lead + len(ref)] += ref * 0.7
    start = lead + lag
    rec[start : start + len(tgt)] += tgt * 0.4  # target quieter and farther away
    echo = int(0.012 * FS)
    rec[lead + echo : lead + echo + len(ref)] += ref * 0.15
    if snr_db is not None:
        power = np.mean(rec[rec != 0] ** 2)
        rec += rng.normal(0, np.sqrt(power / 10 ** (snr_db / 10)), total)
    return rec


@pytest.mark.parametrize("lag_ms", [0.0, 37.5, 120.0, -85.0, 250.0])
def test_recovers_lag_with_noise(lag_ms):
    m = a.measure_pair(_recording(lag_ms, snr_db=0.0))
    assert m is not None
    assert m.target_lag_ms == pytest.approx(lag_ms, abs=0.5)
    assert m.bursts_used == a.BURSTS
    assert m.spread_ms < 1.0


def test_sign_is_target_minus_reference():
    assert a.measure_pair(_recording(60.0)).target_lag_ms > 0
    assert a.measure_pair(_recording(-60.0)).target_lag_ms < 0


def test_silence_returns_none():
    assert a.measure_pair(np.zeros(FS * 10)) is None


def test_pure_noise_returns_none():
    rng = np.random.default_rng(7)
    assert a.measure_pair(rng.normal(0, 0.1, FS * 10)) is None


def test_stereo_recording_is_accepted():
    mono = _recording(40.0)
    m = a.measure_pair(np.stack([mono, mono], axis=1))
    assert m is not None and m.target_lag_ms == pytest.approx(40.0, abs=0.5)
