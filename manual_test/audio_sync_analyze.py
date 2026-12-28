#!/usr/bin/env python3
"""Matched-filter a single-mic recording against the known chirp template to find,
per burst, one arrival-time peak per speaker, then report pairwise sync skew (ms).

If the recording isn't a PCM wav (phone voice memos are usually m4a), convert first:
  ffmpeg -i rec.m4a -ar 48000 -ac 1 rec.wav
(must match the samplerate used by audio_sync_gen.py, or resample to match).
"""
import argparse
import csv
import numpy as np
from scipy.io import wavfile
from scipy.signal import correlate, hilbert, find_peaks


def load_mono(path):
    sr, data = wavfile.read(path)
    if data.dtype != np.float32:
        info = np.iinfo(data.dtype)
        data = data.astype(np.float32) / max(abs(info.min), info.max)
    if data.ndim > 1:
        data = data.mean(axis=1)
    return sr, data


def analyze(recording, chirp, interval=0.0, start_offset=0.0, window=3.0, num_speakers=2,
            min_peak_sep_ms=5.0, height_frac=0.3, out_csv="results.csv", plot_dir=None, verbose=True):
    """Matched-filter `recording` against `chirp`, return (rows, all_deltas_ms)."""
    sr_rec, rec = load_mono(recording)
    sr_chirp, template = load_mono(chirp)
    if sr_rec != sr_chirp:
        raise SystemExit(
            f"samplerate mismatch: recording={sr_rec} Hz, chirp={sr_chirp} Hz. "
            f"Resample one to match, e.g. ffmpeg -i rec.wav -ar {sr_chirp} rec_resampled.wav"
        )
    sr = sr_rec

    corr = correlate(rec, template, mode="full", method="fft")
    env = np.abs(hilbert(corr))
    # corr[k] aligns with lag = k - (len(template)-1); chirp onset time in recording = lag / sr
    lag0 = len(template) - 1

    plotter = None
    if plot_dir:
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            import os
            os.makedirs(plot_dir, exist_ok=True)
            plotter = plt
        except ImportError:
            print("matplotlib not installed, skipping plots (pip install matplotlib)")

    rec_duration = len(rec) / sr
    if interval > 0:
        burst_times = np.arange(start_offset, rec_duration, interval)
    else:
        burst_times = np.array([rec_duration / 2])
        window = rec_duration

    min_dist = max(1, int(min_peak_sep_ms / 1000 * sr))
    rows = []
    for i, t_expected in enumerate(burst_times):
        lo = int((t_expected - window / 2) * sr) + lag0
        hi = int((t_expected + window / 2) * sr) + lag0
        lo = max(lo, 0)
        hi = min(hi, len(env))
        if hi <= lo:
            continue
        seg = env[lo:hi]
        if seg.max() <= 0:
            continue
        peaks, props = find_peaks(seg, height=height_frac * seg.max(), distance=min_dist)
        if len(peaks) == 0:
            continue
        order = np.argsort(props["peak_heights"])[::-1][:num_speakers]
        peaks = np.sort(peaks[order])
        peak_times = [(lo + p - lag0) / sr for p in peaks]
        peak_amps = [env[lo + p] for p in peaks]
        deltas_ms = [round((peak_times[j] - peak_times[0]) * 1000, 2) for j in range(1, len(peak_times))]

        rows.append({
            "burst": i,
            "expected_time_s": round(t_expected, 3),
            "peak_times_s": ";".join(f"{pt:.4f}" for pt in peak_times),
            "peak_amps": ";".join(f"{a:.3f}" for a in peak_amps),
            "pairwise_deltas_ms": ";".join(str(d) for d in deltas_ms),
        })

        if verbose:
            if len(peak_times) < 2:
                print(f"burst {i} (~{t_expected:.1f}s): only 1 peak found — speakers may be tighter than "
                      f"{min_peak_sep_ms}ms apart, or one speaker inaudible at the mic")
            else:
                print(f"burst {i} (~{t_expected:.1f}s): peaks at {['%.4f' % pt for pt in peak_times]} s "
                      f"-> skew {deltas_ms} ms")

        if plotter:
            t_axis = (np.arange(lo, hi) - lag0) / sr
            plotter.figure(figsize=(8, 3))
            plotter.plot(t_axis, seg)
            plotter.plot([peak_times[j] for j in range(len(peaks))], [seg[p] for p in peaks], "rx")
            plotter.title(f"burst {i} (expected {t_expected:.1f}s)")
            plotter.xlabel("time (s)")
            plotter.tight_layout()
            plotter.savefig(f"{plot_dir}/burst_{i:03d}.png")
            plotter.close()

    with open(out_csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["burst", "expected_time_s", "peak_times_s", "peak_amps", "pairwise_deltas_ms"])
        w.writeheader()
        w.writerows(rows)

    all_deltas = [float(d) for r in rows for d in r["pairwise_deltas_ms"].split(";") if d]
    if verbose and all_deltas:
        print(f"\n{len(all_deltas)} skew measurements: mean {np.mean(all_deltas):.2f} ms, "
              f"median {np.median(all_deltas):.2f} ms, stdev {np.std(all_deltas):.2f} ms")
    if verbose:
        print(f"wrote {out_csv}")
    return rows, all_deltas


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--recording", required=True)
    ap.add_argument("--chirp", required=True, help="chirp_ref.wav from audio_sync_gen.py")
    ap.add_argument("--interval", type=float, default=0.0,
                     help="seconds between expected bursts (0 = scan whole file as one window)")
    ap.add_argument("--start-offset", type=float, default=0.0,
                     help="when the first chirp actually starts in the recording (s)")
    ap.add_argument("--window", type=float, default=3.0, help="search window width around each expected burst (s)")
    ap.add_argument("--num-speakers", type=int, default=2, help="max peaks to keep per burst")
    ap.add_argument("--min-peak-sep-ms", type=float, default=5.0,
                     help="min separation between peaks to count as distinct speakers (tune to chirp length)")
    ap.add_argument("--height-frac", type=float, default=0.3,
                     help="peak must be >= this fraction of the window's max to count")
    ap.add_argument("--out", default="results.csv")
    ap.add_argument("--plot-dir", help="optional: save per-burst diagnostic PNGs here (needs matplotlib)")
    args = ap.parse_args()

    analyze(args.recording, args.chirp, args.interval, args.start_offset, args.window,
             args.num_speakers, args.min_peak_sep_ms, args.height_frac, args.out, args.plot_dir)


if __name__ == "__main__":
    main()
