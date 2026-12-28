#!/usr/bin/env python3
"""MassDroid speaker-sync test: end-to-end wizard.

Logs into Music Assistant, lets you pick a baseline speaker and a comparison
speaker, groups them, enumerates and calibrates a local mic, then plays
several chirp-marked samples on the group while recording locally, matched-
filtering each recording to measure the inter-speaker delay and whether it's
consistent across samples.

Run it on whatever machine has the mic you want to use (not necessarily the
MA host). On first run it creates its own virtualenv (.venv next to this
script) and installs its Python deps into it automatically, then re-execs
itself there — no manual pip/venv steps needed. ffmpeg is bundled too, via
the static-ffmpeg package (downloads a static binary on first use if the
system doesn't already have one on PATH) — no apt/brew needed for that one.
The one thing it genuinely can't bundle for you: on Debian/Ubuntu,
sounddevice's PyPI wheel doesn't ship PortAudio on Linux (unlike macOS/
Windows, where it does), so the system package libportaudio2 is still needed
(`sudo apt install -y libportaudio2`); it'll tell you if that's missing.

Reuses the MA token already stored at ~/.config/ma-ytmusic/token if present;
otherwise logs in interactively and saves its own token.

Usage (uses the bundled public-domain track, fetched from GitHub if not local):
  python3 massdroid_sync_test.py

  python3 massdroid_sync_test.py --music /path/to/song.mp3,/path/to/other.mp3

Set MASSDROID_SYNC_NO_VENV=1 to skip the self-venv and use the current
interpreter's packages instead.
"""
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve()
VENV_DIR = SCRIPT_PATH.parent / ".venv"
REQUIRED_PACKAGES = ["music-assistant-client", "aiohttp", "sounddevice", "numpy", "scipy", "static-ffmpeg"]


def _venv_python():
    return VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python3")


def _venv_is_usable(vpy):
    """A venv python that exists isn't enough — ensurepip can fail partway and leave a
    python3 binary with no pip and no packages. Actually probe for the imports we need."""
    if not vpy.exists():
        return False
    probe = "import pip, aiohttp, numpy, scipy, sounddevice, music_assistant_client, static_ffmpeg"
    result = subprocess.run([str(vpy), "-c", probe], capture_output=True)
    return result.returncode == 0


def _ensure_venv():
    """Re-exec this script inside a local .venv, creating/provisioning it on first run."""
    if os.environ.get("MASSDROID_SYNC_NO_VENV"):
        return
    if Path(sys.prefix).resolve() == VENV_DIR.resolve():
        return  # already running inside the target venv

    vpy = _venv_python()
    if not _venv_is_usable(vpy):
        if VENV_DIR.exists():
            print(f"Existing {VENV_DIR} is incomplete/broken — recreating it...")
            import shutil
            shutil.rmtree(VENV_DIR)
        print(f"First run: creating a virtualenv at {VENV_DIR} and installing dependencies...")
        pyver = f"python{sys.version_info.major}.{sys.version_info.minor}"
        try:
            subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], check=True)
        except subprocess.CalledProcessError:
            sys.exit(
                "Could not create a virtualenv (ensurepip missing). On Debian/Ubuntu, try:\n"
                f"  sudo apt install -y {pyver}-venv\n"
                "(or the generic 'python3-venv' package), then rerun this script."
            )
        try:
            subprocess.run([str(vpy), "-m", "pip", "install", "-q", "--upgrade", "pip"], check=True)
            subprocess.run([str(vpy), "-m", "pip", "install", "-q", *REQUIRED_PACKAGES], check=True)
        except subprocess.CalledProcessError as e:
            sys.exit(f"Failed installing dependencies into {VENV_DIR}: {e}\n"
                      f"Fix the error above, then delete {VENV_DIR} and rerun.")
        if not _venv_is_usable(vpy):
            sys.exit(f"Virtualenv at {VENV_DIR} still isn't usable after setup — "
                     "delete it and rerun, or investigate the pip install output above.")
    sys.stdout.flush()  # os.execv replaces this process without flushing Python's buffers
    sys.stderr.flush()
    os.execv(str(vpy), [str(vpy), str(SCRIPT_PATH)] + sys.argv[1:])


if __name__ == "__main__":
    # Only re-exec/bootstrap when actually run as a script — importing this module (e.g. from
    # a test, or another tool) must never trigger a venv rebuild or a re-exec into the wizard.
    _ensure_venv()

# Everything below only runs once we're inside the venv (or MASSDROID_SYNC_NO_VENV is set).
import argparse
import asyncio
import getpass
import time
import urllib.request

import numpy as np
from scipy.io import wavfile
from scipy.signal import resample

import aiohttp
from music_assistant_client.client import MusicAssistantClient
from music_assistant_client.auth_helpers import login as ma_login

sys.path.insert(0, str(SCRIPT_PATH.parent))
from audio_sync_gen import generate_track
from audio_sync_analyze import analyze


def _check_portaudio():
    try:
        import sounddevice  # noqa: F401
    except OSError as e:
        if "PortAudio" not in str(e):
            raise
        sys.exit(
            "PortAudio library not found.\n"
            "On Debian/Ubuntu: sudo apt install -y libportaudio2\n"
            "On macOS: brew install portaudio\n"
            f"(underlying error: {e})"
        )


def _check_ffmpeg():
    """Make sure ffmpeg is reachable, pulling in a bundled static binary via the static-ffmpeg
    pip package if the system doesn't have one — no sudo/apt needed for this one. (Unlike
    libportaudio2, sounddevice's PyPI wheel doesn't bundle PortAudio on Linux, so that one
    genuinely can't be gotten this way; ffmpeg can.)"""
    import shutil
    if shutil.which("ffmpeg") is not None:
        return
    import static_ffmpeg
    static_ffmpeg.add_paths()
    if shutil.which("ffmpeg") is None:
        sys.exit(
            "ffmpeg not found on PATH, and static-ffmpeg has no bundled binary for this "
            "platform/architecture.\n"
            "On Debian/Ubuntu: sudo apt install -y ffmpeg\n"
            "On macOS: brew install ffmpeg"
        )


# This repo already stores a working MA token here for ma-ytmusic-login / exp_trial.py;
# reuse it so this script doesn't need its own separate login.
SHARED_TOKEN_PATH = Path.home() / ".config" / "ma-ytmusic" / "token"
OWN_TOKEN_PATH = Path.home() / ".config" / "mass-sync-test" / "token"
REMOTE_DIR = "/tmp/mass-sync-test"
LEAD_IN = 2.0   # s of recording before triggering playback
TAIL = 3.0      # s of recording after expected end
MIN_TRACK_SECONDS = 32.0  # MA treats a URL under ~30s (or untagged) as a sound_effect, not a track
GITHUB_ASSET_BASE = "https://raw.githubusercontent.com/smaniktahla/ma-speaker-sync/main/manual_test/assets"
DEFAULT_MUSIC_ASSET = "bach_aria.mp3"
ASSET_CACHE_DIR = Path.home() / ".cache" / "mass-sync-test"


# ---------- small menu helper ----------

async def ainput(prompt=""):
    """input() run off-thread so it doesn't block the asyncio event loop — needed while a
    websocket connection (MA client) must keep pumping reads/keepalives in the background."""
    return await asyncio.get_running_loop().run_in_executor(None, input, prompt)


async def choose(items, label_fn, prompt):
    for i, it in enumerate(items):
        print(f"  [{i}] {label_fn(it)}")
    while True:
        raw = (await ainput(f"{prompt}: ")).strip()
        if raw.isdigit() and 0 <= int(raw) < len(items):
            return items[int(raw)]
        print("invalid choice, try again")


# ---------- MA auth ----------

def ma_url(host, port):
    return f"http://{host}:{port}"


def load_token():
    for path in (SHARED_TOKEN_PATH, OWN_TOKEN_PATH):
        if path.exists():
            return path.read_text().strip()
    return None


def save_token(token):
    OWN_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    OWN_TOKEN_PATH.write_text(token)
    OWN_TOKEN_PATH.chmod(0o600)


def resolve_music_asset(music_arg):
    """Local path as given, or the bundled default, downloaded from GitHub if not present locally."""
    if music_arg:
        return music_arg
    local = Path(__file__).resolve().parent / "assets" / DEFAULT_MUSIC_ASSET
    if local.exists():
        return str(local)
    ASSET_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = ASSET_CACHE_DIR / DEFAULT_MUSIC_ASSET
    if not cached.exists():
        url = f"{GITHUB_ASSET_BASE}/{DEFAULT_MUSIC_ASSET}"
        print(f"fetching default music bed from {url} -> {cached}")
        urllib.request.urlretrieve(url, cached)
    return str(cached)


def tag_as_flac(wav_path, flac_path, title):
    """Re-encode to FLAC with artist/title/album tags, padding to MIN_TRACK_SECONDS if needed.

    MA classifies an untagged or sub-30s URL as a sound_effect (plays ~15ms, no audio) rather
    than a track on a group queue; a tagged FLAC >= MIN_TRACK_SECONDS avoids that.
    """
    sr, data = wavfile.read(wav_path)
    duration = len(data) / sr
    if duration < MIN_TRACK_SECONDS:
        pad = np.zeros(int((MIN_TRACK_SECONDS - duration) * sr), dtype=data.dtype)
        data = np.concatenate([data, pad])
        wavfile.write(wav_path, sr, data)
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(wav_path),
         "-metadata", f"title={title}",
         "-metadata", "artist=MassDroid Sync Test",
         "-metadata", "album=MassDroid Sync Test",
         str(flac_path)],
        check=True,
    )


async def ensure_token(host, port, force_login):
    token = None if force_login else load_token()
    if token:
        return token
    print(f"\nLogging into Music Assistant at {host}:{port}")
    username = input("MA username: ")
    password = getpass.getpass("MA password: ")
    async with aiohttp.ClientSession() as session:
        user, token = await ma_login(ma_url(host, port), username, password, session)
    save_token(token)
    print(f"logged in as {user.display_name or username}, token saved to {OWN_TOKEN_PATH}\n")
    return token


# ---------- remote file serving on the MA host ----------

SSH_TIMEOUT = 20  # a hung ssh/scp call should fail loudly, never block forever


def deploy_and_serve(ssh_host, local_file, remote_name, http_port, first_call):
    subprocess.run(["ssh", ssh_host, f"mkdir -p {REMOTE_DIR}"], check=True, timeout=SSH_TIMEOUT)
    subprocess.run(["scp", "-q", str(local_file), f"{ssh_host}:{REMOTE_DIR}/{remote_name}"],
                    check=True, timeout=SSH_TIMEOUT)
    if first_call:
        subprocess.run(
            ["ssh", ssh_host, f"pkill -f 'http.server {http_port}' 2>/dev/null; true"],
            check=False, timeout=SSH_TIMEOUT,
        )
        # `nohup cmd & disown` reliably hangs the ssh client itself (confirmed: it never
        # returns even with stdout/stderr redirected, because stdin/the pty channel stays
        # open). `ssh -f` is the standard fix: it backgrounds the ssh process itself right
        # after auth, so the remote command can run forever without blocking the caller.
        subprocess.run(
            ["ssh", "-f", ssh_host, f"cd {REMOTE_DIR} && python3 -m http.server {http_port} > http.log 2>&1"],
            check=True, timeout=SSH_TIMEOUT,
        )
        time.sleep(1.5)
    out = subprocess.run(["ssh", ssh_host, "hostname -I"], capture_output=True, text=True,
                          check=True, timeout=SSH_TIMEOUT)
    ip = out.stdout.split()[0]
    return f"http://{ip}:{http_port}/{remote_name}"


def stop_remote_server(ssh_host, http_port):
    subprocess.run(["ssh", ssh_host, f"pkill -f 'http.server {http_port}'"], check=False, timeout=SSH_TIMEOUT)


# ---------- local mic recording ----------

def record_seconds(device_idx, seconds, target_sr, channels=1):
    import sounddevice as sd
    dev_info = sd.query_devices(device_idx)
    dev_sr = int(dev_info["default_samplerate"])
    try:
        buf = sd.rec(int(seconds * target_sr), samplerate=target_sr, channels=channels,
                     device=device_idx, dtype="float32")
        sd.wait()
        return (buf.mean(axis=1) if channels > 1 else buf[:, 0]), target_sr
    except Exception:
        buf = sd.rec(int(seconds * dev_sr), samplerate=dev_sr, channels=channels,
                      device=device_idx, dtype="float32")
        sd.wait()
        mono = buf.mean(axis=1) if channels > 1 else buf[:, 0]
        n_target = int(len(mono) * target_sr / dev_sr)
        return resample(mono, n_target), target_sr


def start_recording(device_idx, seconds, target_sr, channels=1):
    """Non-blocking: returns (sd_module, frames) ; call finish_recording() after."""
    import sounddevice as sd
    frames = sd.rec(int(seconds * target_sr), samplerate=target_sr, channels=channels,
                     device=device_idx, dtype="float32")
    return sd, frames


def finish_recording(sd_module, frames):
    sd_module.wait()
    return frames.mean(axis=1) if frames.shape[1] > 1 else frames[:, 0]


def save_wav(path, sr, data):
    wavfile.write(str(path), sr, data.astype(np.float32))


# ---------- wizard steps ----------

_CREATE_NEW_GROUP = object()  # sentinel menu entry


async def pick_target(client):
    """Pick a player/group to test: an existing multi-speaker group, or create a temporary
    one on demand from two individual speakers.

    Joining two arbitrary players live with players/cmd/group only works within one protocol
    family; a mixed-protocol pair (e.g. a Sendspin TV + a Cast speaker) hung indefinitely when
    tried that way (see docs/experiment-2026-12-27.md). create_group_player(provider=
    "universal_group", ...) is the mechanism MA itself uses for the existing "A + B" combo
    entries (confirmed against the real server: every one of them reports
    provider="universal_group") and works across protocols without that hang. Returns
    (target_player, created_by_us) — if created_by_us, the caller should remove_group_player()
    it when done.
    """
    all_players = list(client.players)
    if not all_players:
        raise SystemExit("no players found on this Music Assistant server")

    unavailable = [p for p in all_players if not p.available]
    players = [p for p in all_players if p.available]
    if not players:
        raise SystemExit("no available players — every player MA reports is currently offline")
    if unavailable:
        print(f"\n(hiding {len(unavailable)} unavailable/offline player(s), not shown below: "
              f"{', '.join(p.name for p in unavailable)})")

    def label(item):
        if item is _CREATE_NEW_GROUP:
            return "-- create a new temporary group from two individual speakers --"
        p = item
        name = f"{p.name} [{p.player_id}]" if sum(1 for q in players if q.name == p.name) > 1 else p.name
        n_members = len(set(p.group_members) | set(p.static_group_members))
        return f"{name}  ({n_members} member(s))" if n_members else name

    print("\nAvailable players/groups:")
    choice = await choose(players + [_CREATE_NEW_GROUP], label, "Pick the group/player to test")

    if choice is not _CREATE_NEW_GROUP:
        n_members = len(set(choice.group_members) | set(choice.static_group_members))
        if n_members < 1:
            print(f"\nWARNING: {choice.name} doesn't report any group members — "
                  "this may be a single speaker with nothing to compare against.")
        return choice, False

    individuals = [p for p in players if not (p.group_members or p.static_group_members)]
    if len(individuals) < 2:
        raise SystemExit("fewer than 2 individual speakers available to combine")
    print("\nPick two speakers to combine into a temporary test group:")
    a = await choose(individuals, lambda p: p.name, "First speaker")
    rest = [p for p in individuals if p.player_id != a.player_id]
    b = await choose(rest, lambda p: p.name, "Second speaker")
    group_name = f"MassDroid Sync Test ({a.name} + {b.name})"
    print(f"\nCreating temporary group '{group_name}'...")
    new_group = await client.players.create_group_player("universal_group", group_name,
                                                           [a.player_id, b.player_id])
    await asyncio.sleep(1)
    return new_group, True


PROBE_DURATION = 0.3  # seconds captured per probe attempt
PROBE_TIMEOUT = 5.0   # per attempt — a PipeWire/ALSA device that hangs on open is excluded, not waited on


def _is_monitor_device(name):
    # PipeWire/PulseAudio loopback-of-output naming convention — not a real mic, ever
    return name.lower().endswith(".monitor")


async def probe_device(idx, sr):
    """Actually try to open and record a tiny capture — don't trust what the device claims
    it supports. Tries mono then stereo (some codecs/drivers only do one or the other, and
    PipeWire's ALSA-plugin nodes can hang or fail unpredictably per device). Returns the
    channel count that worked, or None if every attempt errored or timed out."""
    loop = asyncio.get_running_loop()
    for channels in (1, 2):
        try:
            await loop.run_in_executor(
                None, _run_with_timeout, record_seconds, (idx, PROBE_DURATION, sr, channels), PROBE_TIMEOUT)
            return channels
        except Exception:
            continue
    return None


async def pick_mic(sr):
    import sounddevice as sd
    devices = sd.query_devices()
    all_inputs = [(i, d) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
    monitors = [d["name"] for i, d in all_inputs if _is_monitor_device(d["name"])]
    candidates = [(i, d) for i, d in all_inputs if not _is_monitor_device(d["name"])]
    if monitors:
        print(f"\n(hiding {len(monitors)} monitor/loopback device(s) — not a real mic: "
              f"{', '.join(monitors)})")
    if not candidates:
        raise SystemExit("no non-loopback audio input devices found on this host — run this "
                          "script on the machine with the mic you want to use")

    print(f"\nProbing {len(candidates)} candidate input device(s) (an open+record attempt, "
          f"up to {PROBE_TIMEOUT:.0f}s each — devices that claim support but don't actually "
          f"work are excluded, not just listed)...")
    working = []
    for i, d in candidates:
        channels = await probe_device(i, sr)
        if channels is not None:
            working.append((i, d, channels))
            print(f"  [ok]   {d['name']} (opens with {channels} ch)")
        else:
            print(f"  [skip] {d['name']} (errored or didn't respond)")

    if not working:
        raise SystemExit(
            "No input device could actually be opened for recording on this host.\n"
            "Diagnose with:\n"
            "  python3 -c \"import sounddevice as sd; print(sd.query_hostapis())\"\n"
            "  arecord -l"
        )

    print("\nWorking input devices:")
    choice = await choose(working, lambda item: f"{item[1]['name']} ({item[2]} ch, "
                                                  f"{int(item[1]['default_samplerate'])} Hz)",
                           "Pick microphone")
    return choice[0], choice[2]


RECORDING_TIMEOUT_MARGIN = 15.0  # seconds beyond the requested duration before giving up

_RECORDING_TIMEOUT_MSG = (
    "Recording timed out ({elapsed:.0f}s for a {expected:.0f}s capture) — the selected mic "
    "device likely isn't delivering frames to PortAudio/sounddevice on this system.\n"
    "Try a different device from the list (prefer 'default' or 'Default Source' over a raw "
    "alsa_input/alsa_output name — those can be flaky through the PipeWire ALSA plugin).\n"
    "To test a device directly outside this script:\n"
    "  python3 -c \"import sounddevice as sd; sd.rec(int(2*48000), 48000, channels=1, device=<idx>); sd.wait(); print('ok')\""
)


def _run_with_timeout(fn, args, timeout):
    """Run fn(*args) in its own thread and bound the wait to `timeout` seconds.

    Two gotchas ruled out by testing, not assumption:
    1. asyncio.wait_for() does NOT reliably bound a run_in_executor() call — on timeout it
       cancels the wrapped future, but a plain OS thread stuck in a blocking C call (like a
       stuck PortAudio stream) ignores that cancellation, so wait_for can end up waiting for
       it anyway.
    2. concurrent.futures.ThreadPoolExecutor doesn't fix that either: Future.result(timeout=)
       does return/raise on time, but the executor registers an atexit hook that *joins*
       every worker thread before the process can exit — so the whole script hangs on exit
       waiting for the stuck thread even after this function has "moved on".
    A plain daemon threading.Thread is abandoned (not joined) at interpreter exit, so it's
    the only one of the three that actually lets the process exit promptly. Confirmed with a
    deliberately-hung worker: this one exits in exactly `timeout` seconds; the other two
    don't exit at all.
    """
    import queue
    import threading
    q = queue.Queue(maxsize=1)

    def runner():
        try:
            q.put(("ok", fn(*args)))
        except Exception as e:
            q.put(("err", e))

    threading.Thread(target=runner, daemon=True).start()
    try:
        kind, value = q.get(timeout=timeout)
    except queue.Empty:
        raise TimeoutError(f"operation did not complete within {timeout}s")
    if kind == "err":
        raise value
    return value


async def calibrate(mic_idx, channels, target_sr, ssh_host, http_port, client_run_calib_play):
    print("\nCalibrating: measuring ambient noise (stay quiet for 2s)...")
    loop = asyncio.get_running_loop()
    try:
        noise, sr = await loop.run_in_executor(
            None, _run_with_timeout, record_seconds, (mic_idx, 2.0, target_sr, channels),
            2.0 + RECORDING_TIMEOUT_MARGIN)
    except TimeoutError:
        raise SystemExit(_RECORDING_TIMEOUT_MSG.format(elapsed=2.0 + RECORDING_TIMEOUT_MARGIN, expected=2.0))
    noise_rms = float(np.sqrt(np.mean(noise ** 2)))
    peak = float(np.max(np.abs(noise)))
    print(f"  ambient noise RMS={noise_rms:.5f}, peak={peak:.5f}")
    if peak > 0.5:
        print("  WARNING: ambient level is high relative to full scale — check mic gain/placement")
    return noise_rms


async def run_one_pass(client, leader_id, url, mic_idx, channels, sr, run_duration):
    record_duration = LEAD_IN + run_duration + TAIL
    sd_module, frames = start_recording(mic_idx, record_duration, sr, channels)
    await asyncio.sleep(LEAD_IN)
    await client.player_queues.play_media(leader_id, url)
    await asyncio.sleep(record_duration - LEAD_IN)
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(
            None, _run_with_timeout, finish_recording, (sd_module, frames), RECORDING_TIMEOUT_MARGIN)
    except TimeoutError:
        raise SystemExit(_RECORDING_TIMEOUT_MSG.format(
            elapsed=record_duration + RECORDING_TIMEOUT_MARGIN, expected=record_duration))


async def main_async(args):
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    token = await ensure_token(args.ma_host, args.ma_port, args.login)

    async with aiohttp.ClientSession() as session:
        client = MusicAssistantClient(ma_url(args.ma_host, args.ma_port), session, token=token)
        await client.connect()
        ready = asyncio.Event()
        listen_task = asyncio.create_task(client.start_listening(ready))
        await ready.wait()

        target, created_by_us = await pick_target(client)
        print(f"\nTesting on: {target.name}")

        # "Don't stop the music" (autoplay_enabled on the queue) appends similar tracks once
        # the test track ends, leaving speakers playing random songs after the run — see
        # docs/experiment-2026-12-27.md finding #2. Turn it off for the duration, restore
        # whatever it was before in cleanup().
        queue = client.player_queues.get(target.player_id)
        autoplay_was_on = bool(queue and queue.autoplay_enabled)
        if autoplay_was_on:
            print("Turning off \"Don't stop the music\" on this queue for the test...")
            await client.player_queues.dont_stop_the_music(target.player_id, False)

        async def cleanup():
            # Runs on normal completion AND on Ctrl-C / any exception (see the try/finally
            # below) — otherwise a Ctrl-C mid-run leaves the speakers playing and, if we
            # created a temporary group, leaves that group behind too.
            print("\nCleaning up (stopping playback, removing any temporary group)...")
            try:
                await client.players.stop(target.player_id)
            except Exception:
                pass
            if autoplay_was_on:
                try:
                    await client.player_queues.dont_stop_the_music(target.player_id, True)
                    print("Restored \"Don't stop the music\" on this queue")
                except Exception as e:
                    print(f"Warning: could not restore \"Don't stop the music\": {e}")
            if created_by_us:
                try:
                    await client.players.remove_group_player(target.player_id)
                    print(f"Removed temporary group '{target.name}'")
                except Exception as e:
                    print(f"Warning: could not remove temporary group '{target.name}': {e}")
            stop_remote_server(args.ma_ssh_host, args.http_port)
            listen_task.cancel()

        all_run_means = []
        try:
            sr = args.samplerate
            mic_idx, mic_channels = await pick_mic(sr)

            # calibration round-trip: a single chirp on the group, check it's detectable.
            # Track must be >= MIN_TRACK_SECONDS and tagged, or MA treats the URL as a
            # sound_effect and cuts it off at ~15ms with no audio (see docs/experiment-2026-12-27.md).
            chirp_ref = out_dir / "chirp_ref.wav"
            calib_wav_local = out_dir / "calib.wav"
            calib_flac = out_dir / "calib.flac"
            generate_track(str(calib_wav_local), str(chirp_ref), duration=MIN_TRACK_SECONDS,
                            interval=MIN_TRACK_SECONDS, samplerate=sr)
            deploy_and_serve(args.ma_ssh_host, chirp_ref, "chirp_ref.wav", args.http_port, first_call=True)
            await calibrate(mic_idx, mic_channels, sr, args.ma_ssh_host, args.http_port, None)

            tag_as_flac(calib_wav_local, calib_flac, "MassDroid Sync Calibration")
            calib_url = deploy_and_serve(args.ma_ssh_host, calib_flac, "calib.flac", args.http_port, first_call=False)
            print("Running calibration chirp on the group...")
            calib_rec = await run_one_pass(client, target.player_id, calib_url, mic_idx, mic_channels, sr, MIN_TRACK_SECONDS)
            calib_wav = out_dir / "calib_recording.wav"
            save_wav(calib_wav, sr, calib_rec)
            rows, deltas = analyze(str(calib_wav), str(chirp_ref), interval=MIN_TRACK_SECONDS,
                                    start_offset=LEAD_IN, out_csv=str(out_dir / "calib_results.csv"))
            if not rows or len(rows[0]["peak_times_s"].split(";")) < 2:
                print("\nCalibration did NOT detect two distinct speaker peaks.")
                print("Check mic placement/gain, or that both speakers are audibly playing, then rerun.")
                return

            print(f"Calibration OK — detected skew {rows[0]['pairwise_deltas_ms']} ms\n")

            await ainput(">>> Make the room quiet, then press Enter to run the full test... ")

            if args.music:
                music_files = [resolve_music_asset(m.strip()) for m in args.music.split(",")]
            else:
                music_files = [resolve_music_asset(None)]
            run_duration = max(args.duration, MIN_TRACK_SECONDS)
            for i in range(args.runs):
                music = music_files[i % len(music_files)]
                track_wav = out_dir / f"run_{i}_track.wav"
                track_flac = out_dir / f"run_{i}_track.flac"
                generate_track(str(track_wav), str(chirp_ref), run_duration, args.interval,
                                samplerate=sr, music=music, music_gain=args.music_gain)
                tag_as_flac(track_wav, track_flac, f"MassDroid Sync Test {i}")
                url = deploy_and_serve(args.ma_ssh_host, track_flac, f"run_{i}_track.flac", args.http_port, first_call=False)

                print(f"\n[run {i+1}/{args.runs}] playing "
                      f"{Path(music).name if music else '(chirps only)'}...")
                rec = await run_one_pass(client, target.player_id, url, mic_idx, mic_channels, sr, run_duration)
                rec_wav = out_dir / f"run_{i}_recording.wav"
                save_wav(rec_wav, sr, rec)

                rows, deltas = analyze(str(rec_wav), str(chirp_ref), interval=args.interval,
                                        start_offset=LEAD_IN, out_csv=str(out_dir / f"run_{i}_results.csv"))
                if deltas:
                    run_mean = float(np.mean(deltas))
                    all_run_means.append(run_mean)
                    print(f"  run {i+1} mean skew: {run_mean:.2f} ms ({len(deltas)} bursts)")
                else:
                    print(f"  run {i+1}: no peaks detected")
        finally:
            await cleanup()

    print("\n=== Summary ===")
    if all_run_means:
        print(f"{len(all_run_means)}/{args.runs} runs measured a skew")
        print(f"per-run means (ms): {[round(m, 2) for m in all_run_means]}")
        print(f"overall mean {np.mean(all_run_means):.2f} ms, stdev {np.std(all_run_means):.2f} ms")
        if np.std(all_run_means) > 5:
            print("stdev > 5ms across runs — skew doesn't look consistent, investigate")
        else:
            print("skew is consistent across runs")
    else:
        print("no runs produced a measurable skew — check results in", out_dir)
    print(f"all recordings/results saved under {out_dir}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ma-host", default="10.10.10.105")
    ap.add_argument("--ma-port", type=int, default=8095)
    ap.add_argument("--ma-ssh-host", default="ai1", help="ssh alias for the MA host")
    ap.add_argument("--http-port", type=int, default=8799)
    ap.add_argument("--login", action="store_true", help="force re-login even if a token is saved")
    ap.add_argument("--music", help="comma-separated audio files to rotate through across runs "
                                     "(default: downloads a public-domain track from this repo on GitHub)")
    ap.add_argument("--music-gain", type=float, default=0.6)
    ap.add_argument("--duration", type=float, default=45.0,
                     help=f"seconds per run (clamped up to {MIN_TRACK_SECONDS:.0f}s minimum, "
                          "below which MA won't treat the URL as a real track)")
    ap.add_argument("--interval", type=float, default=8.0, help="seconds between chirps within a run")
    ap.add_argument("--runs", type=int, default=4)
    ap.add_argument("--samplerate", type=int, default=48000)
    ap.add_argument("--out-dir", default=f"sync_test_{int(time.time())}")
    args = ap.parse_args()
    _check_portaudio()
    _check_ffmpeg()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
