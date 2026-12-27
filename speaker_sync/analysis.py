"""Pure signal maths for measuring the playback offset between two speakers.

No Music Assistant imports here, so it can be unit tested on its own.

Method: the reference speaker plays an up-sweep, the target speaker plays a
down-sweep, started "at the same time". One phone recording hears both. A
matched filter per sweep gives each arrival time; the difference is how much
later (positive) or earlier (negative) the target plays than the reference.
Distinct sweeps let the two arrivals be told apart, so the sign is known.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import signal

SAMPLE_RATE = 48_000
SWEEP_SECONDS = 0.4
SWEEP_F_LOW = 1_000.0
SWEEP_F_HIGH = 6_000.0
BURSTS = 3
BURST_SPACING_S = 2.0
# How far from its reference burst a target arrival may be and still be paired with it.
PAIR_WINDOW_S = 0.6
# A matched-filter peak must beat the median envelope by this factor to count.
MIN_PEAK_RATIO = 8.0


def _sweep(up: bool, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    t = np.arange(int(SWEEP_SECONDS * sample_rate)) / sample_rate
    f0, f1 = (SWEEP_F_LOW, SWEEP_F_HIGH) if up else (SWEEP_F_HIGH, SWEEP_F_LOW)
    wave = signal.chirp(t, f0=f0, f1=f1, t1=SWEEP_SECONDS, method="linear")
    return wave * signal.windows.tukey(len(t), alpha=0.2)


def make_test_signal(up: bool, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Mono float32 test signal: BURSTS sweeps, BURST_SPACING_S apart, peak 0.5."""
    sweep = _sweep(up, sample_rate)
    total = int((BURSTS * BURST_SPACING_S) * sample_rate)
    out = np.zeros(total, dtype=np.float64)
    for i in range(BURSTS):
        start = int(i * BURST_SPACING_S * sample_rate)
        out[start : start + len(sweep)] = sweep
    return (0.5 * out).astype(np.float32)


@dataclass
class PairMeasurement:
    """Result of one recording."""

    target_lag_ms: float  # >0: target plays later than the reference
    spread_ms: float  # max-min over the paired bursts, a stability measure
    bursts_used: int
    quality: float  # worst peak/median ratio among the used peaks


def _envelope(recording: np.ndarray, template: np.ndarray) -> np.ndarray:
    """Matched-filter output envelope, aligned so index i = template starts at sample i."""
    corr = signal.fftconvolve(recording, template[::-1], mode="valid")
    return np.abs(signal.hilbert(corr))


def _peaks(env: np.ndarray, sample_rate: int) -> list[tuple[int, float]]:
    floor = float(np.median(env)) or 1e-12
    idx, _ = signal.find_peaks(env, distance=int(BURST_SPACING_S * 0.75 * sample_rate))
    peaks = [(int(i), float(env[i] / floor)) for i in idx if env[i] / floor >= MIN_PEAK_RATIO]
    peaks.sort(key=lambda p: -p[1])
    return sorted(peaks[:BURSTS])


def measure_pair(recording: np.ndarray, sample_rate: int = SAMPLE_RATE) -> PairMeasurement | None:
    """Estimate how much later the target (down-sweep) plays than the reference (up-sweep).

    Returns None when the recording is too quiet or noisy to trust (no burst pair found).
    """
    rec = np.asarray(recording, dtype=np.float64)
    if rec.ndim > 1:
        rec = rec.mean(axis=1)
    rec = rec - rec.mean()
    ref_peaks = _peaks(_envelope(rec, _sweep(True, sample_rate)), sample_rate)
    tgt_peaks = _peaks(_envelope(rec, _sweep(False, sample_rate)), sample_rate)
    if not ref_peaks or not tgt_peaks:
        return None

    window = int(PAIR_WINDOW_S * sample_rate)
    deltas: list[float] = []
    ratios: list[float] = []
    for ref_i, ref_q in ref_peaks:
        near = [(abs(t_i - ref_i), t_i, t_q) for t_i, t_q in tgt_peaks if abs(t_i - ref_i) <= window]
        if not near:
            continue
        _, t_i, t_q = min(near)
        deltas.append((t_i - ref_i) * 1000.0 / sample_rate)
        ratios.append(min(ref_q, t_q))
    if not deltas:
        return None
    return PairMeasurement(
        target_lag_ms=float(np.median(deltas)),
        spread_ms=float(max(deltas) - min(deltas)),
        bursts_used=len(deltas),
        quality=float(min(ratios)),
    )
