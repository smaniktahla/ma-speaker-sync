"""Listening-post agent: asks the server for "record N seconds", records from a microphone, uploads the WAV.

    python3 agent.py --server http://10.10.10.226:8765 --name probook
    python3 agent.py --list-devices
    python3 agent.py --test-mic           # record 3 s, show the level, so you know the mic hears you

Only outgoing requests, so no firewall rule is needed. On Linux it needs nothing installed beyond python3 and the
system's ``arecord`` (package alsa-utils, present on most desktops). If ``sounddevice`` is installed it is used instead
(also the way to run it on Windows or macOS: pip install sounddevice numpy).
"""

from __future__ import annotations

import argparse
import array
import io
import json
import math
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave

SAMPLE_RATE = 48_000


def _record_sounddevice(seconds: float, device, rate: int) -> bytes:
    import numpy as np  # noqa: PLC0415
    import sounddevice as sd  # noqa: PLC0415

    data = sd.rec(int(seconds * rate), samplerate=rate, channels=1, dtype="int16", device=device)
    sd.wait()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.asarray(data, dtype="<i2").tobytes())
    return buf.getvalue()


def _record_arecord(seconds: float, device, rate: int) -> bytes:
    """Linux: let ALSA (or PipeWire's ALSA layer) record, so nothing has to be installed."""
    if shutil.which("arecord") is None:
        raise RuntimeError("No way to record: install alsa-utils (arecord) or pip install sounddevice numpy")
    cmd = ["arecord", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-d", str(max(1, round(seconds))), "-t", "wav"]
    if device:
        cmd += ["-D", str(device)]
    out = subprocess.run(cmd + ["-"], capture_output=True, check=False)  # noqa: S603
    if out.returncode != 0 or not out.stdout:
        raise RuntimeError(f"arecord failed: {out.stderr.decode(errors='replace').strip() or out.returncode}")
    return out.stdout


def record_wav(seconds: float, device=None, rate: int = SAMPLE_RATE) -> bytes:
    """Mono 16-bit WAV from the microphone: sounddevice if it is installed, otherwise arecord."""
    try:
        import sounddevice  # noqa: F401, PLC0415
    except (ImportError, OSError):
        return _record_arecord(seconds, device, rate)
    return _record_sounddevice(seconds, device, rate)


def level_stats(wav: bytes) -> dict:
    """RMS and peak in dBFS with any constant offset (DC) removed, plus that offset and how much of the signal is clipped."""
    with wave.open(io.BytesIO(wav), "rb") as w:
        samples = array.array("h")
        samples.frombytes(w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return {"rms_dbfs": -120.0, "peak_dbfs": -120.0, "dc_percent": 0.0, "clipped_percent": 0.0}
    n = len(samples)
    mean = sum(samples) / n
    rms = math.sqrt(sum((x - mean) ** 2 for x in samples) / n) / 32768.0
    peak = max(abs(x - mean) for x in samples) / 32768.0
    clipped = sum(1 for x in samples if abs(x) >= 32700) / n
    db = lambda v: 20 * math.log10(max(v, 1e-9))  # noqa: E731
    return {"rms_dbfs": db(rms), "peak_dbfs": db(peak), "dc_percent": 100 * abs(mean) / 32768.0, "clipped_percent": 100 * clipped}


def level_dbfs(wav: bytes) -> float:
    """RMS level in dBFS, ignoring any constant offset."""
    return level_stats(wav)["rms_dbfs"]


def describe_level(st: dict) -> str:
    line = (f"Level {st['rms_dbfs']:.1f} dBFS RMS, peak {st['peak_dbfs']:.1f} dBFS, constant offset {st['dc_percent']:.1f}%, "
            f"clipped samples {st['clipped_percent']:.2f}%")
    if st["clipped_percent"] > 0.05 or st["peak_dbfs"] > -1.0:
        line += "\nThis recording clips."
    elif st["rms_dbfs"] < -70:
        line += "\nIt hears almost nothing."
    if st["dc_percent"] > 10:
        line += "\n(The large constant offset is harmless: the timing analysis removes it.)"
    return line


QUIET_TARGET_DBFS = -50.0      # a quiet room's RMS after adjusting
SPEECH_PEAK_TARGET_DBFS = -12.0


def verdict(quiet: dict, speech: dict) -> list[str]:
    """What to do about the gain, from a silent recording and a speaking one."""
    out = []
    snr = speech["rms_dbfs"] - quiet["rms_dbfs"]
    out.append(f"Quiet room {quiet['rms_dbfs']:.0f} dBFS (aim for about -60 to -45), your voice peaks at {speech['peak_dbfs']:.0f} dBFS "
               f"(aim for about -20 to -6), {snr:.0f} dB between them.")
    too_loud = speech["clipped_percent"] > 0.05 or speech["peak_dbfs"] > -3.0 or quiet["rms_dbfs"] > -40
    if too_loud:
        down = max(quiet["rms_dbfs"] - QUIET_TARGET_DBFS, speech["peak_dbfs"] - SPEECH_PEAK_TARGET_DBFS, 3.0)
        out.append(f"-> LOWER the gain by about {down:.0f} dB. In alsamixer (F4), first lower Mic Boost (each step is usually 10 dB), "
                   "then Capture for the rest.")
    elif speech["peak_dbfs"] < -30 or quiet["rms_dbfs"] < -75:
        up = SPEECH_PEAK_TARGET_DBFS - speech["peak_dbfs"]
        out.append(f"-> RAISE the gain by about {max(up, 3):.0f} dB (Mic Boost, then Capture), or pick another input with --device.")
    elif snr < 20:
        out.append("-> The levels are fine but your voice is not far above the room's noise. Move the laptop closer to the "
                   "sound or reduce noise nearby (fan, fridge).")
    else:
        out.append("-> GAIN IS GOOD. You can start the agent.")
    return out


def guided_mic_test(record=record_wav, prompt=input, say=print, countdown=3, pause=time.sleep) -> None:
    """Two recordings, one silent and one spoken, then a verdict. Everything is injectable so it can be tested."""
    results = []
    steps = [("STEP 1 of 2: stay completely quiet", "Stay quiet (no talking, no typing)"),
             ("STEP 2 of 2: speak normally", "Say \"hello hello\" at a normal volume, about where the speakers will be")]
    for title, instruction in steps:
        say(f"\n{title}")
        prompt(f"  {instruction}. Press Enter to start... ")
        for n in range(countdown, 0, -1):
            say(f"  Recording in {n}...")
            pause(1)
        say("  Recording (3 s)...")
        st = level_stats(record(3.0))
        say("  " + describe_level(st).replace("\n", "\n  "))
        results.append(st)
    say("\nResult")
    for line in verdict(*results):
        say("  " + line)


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
        try:
            import sounddevice as sd  # noqa: PLC0415

            print(sd.query_devices())
        except (ImportError, OSError):
            subprocess.run(["arecord", "-l"], check=False)  # noqa: S603, S607
            print("\nUse a card/device as: --device hw:CARD,DEV   (or --device default)")
        return
    if a.test_mic:
        guided_mic_test(record=lambda secs: record_wav(secs, device))
        return
    if not a.server:
        ap.error("--server is required")
    run_agent(a.server, a.name, record=lambda s: record_wav(s, device), token=a.token)


if __name__ == "__main__":
    sys.exit(main())
