"""Listening-post agent: asks the server for "record N seconds", records from a microphone, uploads the WAV.

    python agent.py --server http://10.10.10.226:8765 --name probook
    python agent.py --list-devices
    python agent.py --test-mic            # record 3 s, show the level, so you know the mic hears you

Only outgoing requests, so no firewall rule is needed. Needs: pip install sounddevice numpy
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.error
import urllib.request
import wave

SAMPLE_RATE = 48_000


def record_wav(seconds: float, device=None, rate: int = SAMPLE_RATE) -> bytes:
    """Mono 16-bit WAV from the microphone."""
    import numpy as np  # noqa: PLC0415
    import sounddevice as sd  # noqa: PLC0415

    frames = int(seconds * rate)
    data = sd.rec(frames, samplerate=rate, channels=1, dtype="int16", device=device)
    sd.wait()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.asarray(data, dtype="<i2").tobytes())
    return buf.getvalue()


def level_dbfs(wav: bytes) -> float:
    import numpy as np  # noqa: PLC0415

    with wave.open(io.BytesIO(wav), "rb") as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float) / 32768.0
    rms = float(np.sqrt(np.mean(x**2))) if len(x) else 0.0
    return 20 * np.log10(max(rms, 1e-9))


def run_agent(server: str, name: str, record=record_wav, token: str | None = None, stop=lambda: False,
              wait: float = 25.0, log=print) -> None:
    """Poll for jobs forever (or until stop() is true). ``record(seconds) -> wav bytes`` is injectable for tests."""
    headers = {"X-Agent-Token": token} if token else {}
    base = server.rstrip("/")
    log(f"Listening post '{name}' asking {base} for jobs")
    while not stop():
        try:
            req = urllib.request.Request(f"{base}/next?host={name}&wait={wait}", headers=headers)
            with urllib.request.urlopen(req, timeout=wait + 10) as resp:
                if resp.status == 204:
                    continue
                job = json.load(resp)
        except (urllib.error.URLError, OSError, TimeoutError) as err:
            log(f"Server not reachable ({err}); retrying in 5 s")
            time.sleep(5)
            continue
        log(f"Job {job['id']}: recording {job['seconds']} s")
        wav = record(job["seconds"])
        post = urllib.request.Request(f"{base}/result/{job['id']}", data=wav, method="POST", headers=headers)
        try:
            urllib.request.urlopen(post, timeout=60).read()
            log(f"Job {job['id']}: uploaded {len(wav) // 1024} KB")
        except (urllib.error.URLError, OSError) as err:
            log(f"Job {job['id']}: upload failed ({err})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", help="e.g. http://10.10.10.226:8765")
    ap.add_argument("--name", default="listening-post")
    ap.add_argument("--token")
    ap.add_argument("--device", help="microphone index or name (see --list-devices)")
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--test-mic", action="store_true")
    a = ap.parse_args()
    device = int(a.device) if a.device and a.device.isdigit() else a.device
    if a.list_devices:
        import sounddevice as sd  # noqa: PLC0415

        print(sd.query_devices())
        return
    if a.test_mic:
        wav = record_wav(3.0, device)
        print(f"Recorded 3 s. Level {level_dbfs(wav):.1f} dBFS (talk or clap: about -40 to -10 is good, below -70 means it hears nothing)")
        return
    if not a.server:
        ap.error("--server is required")
    run_agent(a.server, a.name, record=lambda s: record_wav(s, device), token=a.token)


if __name__ == "__main__":
    sys.exit(main())
