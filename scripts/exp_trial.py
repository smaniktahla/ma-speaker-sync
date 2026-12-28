"""Experiment helpers: play sweeps on speakers through Music Assistant and record them on a listening post.

Uses the MA client from the sibling ma-ytmusic-login checkout and the token file there; experiment use only.
"""

import json
import os
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path.home() / "claude-workspace" / "ma-ytmusic-login"))
from ytlogin.ma_client import MAClient  # noqa: E402

from speaker_sync import analysis as an  # noqa: E402

JOBS = "http://localhost:8765"
SWEEPS = "http://10.10.10.226:8766"
FS = an.SAMPLE_RATE


def ma_client() -> MAClient:
    c = MAClient("10.10.10.105")
    c.authenticate(open(os.path.expanduser("~/.config/ma-ytmusic/token")).read().strip())
    return c


def start_recording(host: str, seconds: float) -> str:
    req = urllib.request.Request(f"{JOBS}/jobs", data=json.dumps({"host": host, "seconds": seconds}).encode(), method="POST")
    return json.load(urllib.request.urlopen(req, timeout=5))["id"]


def fetch_recording(job: str, timeout: float = 60.0) -> bytes:
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = urllib.request.urlopen(f"{JOBS}/jobs/{job}/wav?wait=20", timeout=40)
        if r.status == 200:
            return r.read()
    raise TimeoutError(job)


def play(c: MAClient, player_id: str, sweep: str) -> float:
    """Ask Music Assistant to play the sweep as an announcement. Returns how long the API call took."""
    t = time.time()
    c.call("players/cmd/play_announcement", player_id=player_id, url=f"{SWEEPS}/{sweep}.wav", pre_announce=False)
    return time.time() - t


def read_wav(wav: bytes):
    import io

    import numpy as np
    from scipy.io import wavfile

    rate, x = wavfile.read(io.BytesIO(wav))
    x = x.astype(np.float64) / 32768.0
    return rate, x


def find_sweep(x, up: bool):
    """(time_s, peak_to_noise) of the strongest match for the up or down sweep, or None."""
    env = an._envelope(x - x.mean(), an._sweep(up))
    import numpy as np

    i = int(np.argmax(env))
    floor = float(np.median(env)) or 1e-12
    return i / FS, float(env[i] / floor)


def two_arrivals(x, up: bool = True):
    """The two strongest, separate matches of one sweep (two speakers playing the same sound): [(t_s, ratio)...] sorted by time."""
    import numpy as np
    from scipy import signal

    env = an._envelope(x - x.mean(), an._sweep(up))
    floor = float(np.median(env)) or 1e-12
    idx, _ = signal.find_peaks(env, height=0.25 * float(env.max()), distance=int(0.004 * FS))
    top = sorted(idx, key=lambda i: -env[i])[:2]
    return sorted((i / FS, float(env[i] / floor)) for i in top)


def play_on_group(c: MAClient, group_id: str, sweep: str) -> None:
    c.call("player_queues/play_media", queue_id=group_id, media=[f"{SWEEPS}/{sweep}.wav"], option="replace")
