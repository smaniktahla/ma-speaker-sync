#!/usr/bin/env python3
"""Generate a test track with periodic chirp markers (optionally mixed over music),
plus the standalone chirp reference used by audio_sync_analyze.py for matched filtering.

Play the output track through the MA sync group, record the room with one mic,
then run audio_sync_analyze.py on the recording.
"""
import argparse
import subprocess
import numpy as np
from scipy.io import wavfile
from scipy.signal import chirp
from scipy.signal.windows import tukey


def load_music_bed(path, samplerate, n_samples):
    # decode arbitrary input via ffmpeg to mono float32 PCM at samplerate
    cmd = [
        "ffmpeg", "-v", "error", "-i", path,
        "-f", "f32le", "-ac", "1", "-ar", str(samplerate), "-"
    ]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout
    bed = np.frombuffer(raw, dtype=np.float32).copy()
    if len(bed) == 0:
        raise RuntimeError(f"ffmpeg decoded 0 samples from {path}")
    # loop or trim to length
    reps = n_samples // len(bed) + 1
    bed = np.tile(bed, reps)[:n_samples]
    return bed


def make_chirp(samplerate, chirp_ms, f0, f1, amplitude):
    n = int(samplerate * chirp_ms / 1000)
    t = np.arange(n) / samplerate
    sig = chirp(t, f0=f0, t1=t[-1], f1=f1, method="logarithmic")
    sig *= tukey(n, alpha=0.2)
    sig *= amplitude / np.max(np.abs(sig))
    return sig.astype(np.float32)


def generate_track(out, chirp_out, duration, interval, chirp_ms=80.0, f0=500.0, f1=8000.0,
                    samplerate=48000, music=None, music_gain=0.5):
    """Build the chirp-marked test track + its reference template. Returns (burst_times, samplerate)."""
    sr = samplerate
    n_total = int(duration * sr)

    chirp_sig = make_chirp(sr, chirp_ms, f0, f1, amplitude=0.9)
    wavfile.write(chirp_out, sr, chirp_sig)

    track = np.zeros(n_total, dtype=np.float32)
    if music:
        bed = load_music_bed(music, sr, n_total)
        bed *= music_gain / max(np.max(np.abs(bed)), 1e-9)
        track += bed

    burst_times = np.arange(0, duration, interval)
    for t in burst_times:
        start = int(t * sr)
        end = start + len(chirp_sig)
        if end > n_total:
            break
        track[start:end] += chirp_sig

    peak = np.max(np.abs(track))
    if peak > 0.95:
        track *= 0.95 / peak

    wavfile.write(out, sr, track)
    return burst_times, sr


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="test_track.wav")
    ap.add_argument("--chirp-out", default="chirp_ref.wav")
    ap.add_argument("--duration", type=float, default=60.0, help="total track length (s)")
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between chirp bursts")
    ap.add_argument("--chirp-ms", type=float, default=80.0)
    ap.add_argument("--f0", type=float, default=500.0)
    ap.add_argument("--f1", type=float, default=8000.0)
    ap.add_argument("--samplerate", type=int, default=48000)
    ap.add_argument("--music", help="optional audio file (any format ffmpeg reads) to mix under the chirps")
    ap.add_argument("--music-gain", type=float, default=0.5)
    args = ap.parse_args()

    burst_times, sr = generate_track(
        args.out, args.chirp_out, args.duration, args.interval, args.chirp_ms,
        args.f0, args.f1, args.samplerate, args.music, args.music_gain,
    )

    print(f"wrote {args.out} ({args.duration:.1f}s @ {sr} Hz)")
    print(f"wrote {args.chirp_out} (template, {args.chirp_ms:.0f} ms, {args.f0:.0f}-{args.f1:.0f} Hz log sweep)")
    print(f"chirp bursts at t = {', '.join(f'{t:.1f}' for t in burst_times)} s")
    print("pass --interval (and these same chirp settings) to audio_sync_analyze.py")


if __name__ == "__main__":
    main()
