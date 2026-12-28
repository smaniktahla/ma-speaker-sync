#!/usr/bin/env python3
"""Auto-tune a delay correction on one group member toward another, iteratively.

Unlike massdroid_sync_test.py (pure measurement), this *changes* a real device's delay
setting and leaves the final correction in place — it does not revert on exit, because the
whole point is to leave a lasting fix.

Two delay mechanisms, used automatically depending on which member is picked:

- Any provider except sendspin/airplay/squeezelite: Music Assistant's generic
  convolution-impulse-response DSP mechanism (config/dsp_irs/upload +
  config/players/dsp/save) — confirmed live against this server, works on a native
  Chromecast player. 0..5000ms.
- sendspin (the MassDroid TV app): adb-triggered local calibration via
  massdroid-TV's TvOutputDelayReceiver (debug builds only) — this value is never visible in
  Music Assistant's own config (a deliberate choice in that app's own code, confirmed by
  reading its Sendspin provider source), so this script can't read it back; it only tracks
  what it has set. 0..1000ms (that app's own MANUAL_OUTPUT_DELAY_MAX_MS).
  Needs: adb reachable to the TV, and that debug build installed and running.

airplay/squeezelite have their own delay setting (sync_adjust, -500..500ms) but no adjuster
is implemented for them here yet.

Reuses massdroid_sync_test.py's login/mic/deploy/measurement machinery and
speaker_sync/delay_ir.py's tested impulse-response generator.

Usage:
  python3 autotune_delay.py
"""
import asyncio
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for speaker_sync

import aiohttp
from music_assistant_client.client import MusicAssistantClient
from music_assistant_models.dsp import ConvolutionFilter, DSPConfig, DSPFilterType
from speaker_sync.delay_ir import MAX_DELAY_MS as DSP_MAX_DELAY_MS, delay_ir_upload_payload

from audio_sync_gen import generate_track
from audio_sync_analyze import analyze
from massdroid_sync_test import (
    _check_ffmpeg, _check_portaudio, ainput, calibrate, choose,
    deploy_and_serve, ensure_token, ma_url, pick_mic,
    run_one_pass, save_wav, stop_remote_server, tag_as_flac, MIN_TRACK_SECONDS, LEAD_IN,
)

MAX_ITERATIONS = 4
CONVERGE_TOLERANCE_MS = 15.0
PROBE_DELAY_MS = 300.0  # deliberately large, easy to recognize, used once to identify peaks
ADJUSTABLE_PROTOCOLS_EXCLUDED = {"airplay", "squeezelite"}  # no adjuster implemented for these yet

TV_ADB_SERIAL_DEFAULT = "10.10.10.11:5555"
TV_RECEIVER_COMPONENT = (
    "net.asksakis.massdroidv2.tv.debug/net.asksakis.massdroidv2.tv.debug.TvOutputDelayReceiver"
)
TV_ACTION_SET_OUTPUT_DELAY = "net.asksakis.massdroidv2.debug.SET_OUTPUT_DELAY"
TV_MAX_DELAY_MS = 1000  # massdroid-TV's own SettingsRepository.MANUAL_OUTPUT_DELAY_MAX_MS


async def upload_and_attach_delay(client, player_id, delay_ms, previous_ir_id=None):
    """Upload a new delay IR, attach it via DSP, remove the previous one. Returns the new ir_id,
    or None if delay_ms <= 0 (DSP disabled instead)."""
    if delay_ms <= 0:
        await client.send_command("config/players/dsp/save", player_id=player_id,
                                   config=DSPConfig(enabled=False, filters=[]))
        if previous_ir_id:
            await client.send_command("config/dsp_irs/remove", ir_id=previous_ir_id)
        return None

    payload = delay_ir_upload_payload(delay_ms)
    record = await client.send_command("config/dsp_irs/upload", **payload)
    ir_id = record["ir_id"]
    config = DSPConfig(enabled=True, filters=[
        ConvolutionFilter(enabled=True, type=DSPFilterType.CONVOLUTION, ir_id=ir_id, gain=0.0)
    ])
    await client.send_command("config/players/dsp/save", player_id=player_id, config=config)
    if previous_ir_id and previous_ir_id != ir_id:
        await client.send_command("config/dsp_irs/remove", ir_id=previous_ir_id)
    return ir_id


def adb_device_reachable(serial):
    result = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=10)
    return any(line.startswith(serial) and "device" in line for line in result.stdout.splitlines())


def adb_set_tv_output_delay(delay_ms, adb_serial):
    ms = max(0, min(TV_MAX_DELAY_MS, round(delay_ms)))
    subprocess.run(
        ["adb", "-s", adb_serial, "shell", "am", "broadcast",
         "-a", TV_ACTION_SET_OUTPUT_DELAY, "--ei", "ms", str(ms),
         "-n", TV_RECEIVER_COMPONENT],
        check=True, capture_output=True, timeout=15,
    )


class DspAdjuster:
    """Applies delay via Music Assistant's DSP convolution-impulse-response mechanism."""

    max_delay_ms = DSP_MAX_DELAY_MS

    def __init__(self, client, player_id):
        self.client = client
        self.player_id = player_id
        self.ir_id = None

    async def apply(self, delay_ms):
        self.ir_id = await upload_and_attach_delay(
            self.client, self.player_id, delay_ms, previous_ir_id=self.ir_id)


class AdbTvAdjuster:
    """Applies delay via massdroid-TV's adb-triggered TvOutputDelayReceiver (local-only;
    never visible in Music Assistant's own config — see the module docstring)."""

    max_delay_ms = TV_MAX_DELAY_MS

    def __init__(self, adb_serial=TV_ADB_SERIAL_DEFAULT):
        if not adb_device_reachable(adb_serial):
            raise SystemExit(
                f"adb device {adb_serial} not reachable (check `adb devices`) — "
                "can't drive the TV's output delay without it"
            )
        self.adb_serial = adb_serial

    async def apply(self, delay_ms):
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, adb_set_tv_output_delay, delay_ms, self.adb_serial)


def match_assignment(prev_target, prev_other, new_peaks, expected_target_shift_s):
    """Given the previous (target, other) absolute peak times and a new unordered pair of
    peaks, return (new_target, new_other) by picking whichever assignment best matches the
    predicted shift — by value, not by sorted slot (earlier/later can swap between
    measurements as a correction converges)."""
    a, b = new_peaks
    pred_target = prev_target + expected_target_shift_s
    pred_other = prev_other
    err_a_is_target = abs(a - pred_target) + abs(b - pred_other)
    err_b_is_target = abs(b - pred_target) + abs(a - pred_other)
    return (a, b) if err_a_is_target <= err_b_is_target else (b, a)


def identify_initial(baseline_peaks, probe_peaks, probe_shift_s):
    """Which of the two baseline peaks was the one we then shifted by probe_shift_s?
    Returns (target_value, other_value), both from baseline_peaks."""
    a, b = baseline_peaks
    pa, pb = probe_peaks
    pred_a_is_target = sorted([a + probe_shift_s, b])
    err_a = abs(pred_a_is_target[0] - pa) + abs(pred_a_is_target[1] - pb)
    pred_b_is_target = sorted([a, b + probe_shift_s])
    err_b = abs(pred_b_is_target[0] - pa) + abs(pred_b_is_target[1] - pb)
    return (a, b) if err_a <= err_b else (b, a)


async def pick_pair(client):
    all_players = list(client.players)
    groups = [p for p in all_players
              if p.available and len(set(p.group_members) | set(p.static_group_members)) >= 1]
    if not groups:
        raise SystemExit("no multi-member group found to tune")
    print("\nGroups available to tune:")
    group = await choose(groups, lambda p: f"{p.name} ({len(set(p.group_members) | set(p.static_group_members))} member(s))",
                          "Pick the group to tune")
    member_ids = list(set(group.static_group_members) | set(group.group_members))
    members = [client.players.get(pid) for pid in member_ids]
    members = [m for m in members if m is not None]

    adjustable = [m for m in members if m.provider not in ADJUSTABLE_PROTOCOLS_EXCLUDED]
    if not adjustable:
        raise SystemExit(
            f"no adjustable member in this group — all of {[m.provider for m in members]} "
            f"are in the excluded set {ADJUSTABLE_PROTOCOLS_EXCLUDED} (no adjuster implemented)"
        )

    def method_for(m):
        return "adb_tv (massdroid-TV, local-only)" if m.provider == "sendspin" else "DSP convolution"

    print("\nAdjustable member(s) in this group:")
    target_member = await choose(adjustable, lambda m: f"{m.name} ({m.provider}, via {method_for(m)})",
                                  "Pick which member to apply the correction to")
    return group, target_member


def build_adjuster(client, target_member):
    if target_member.provider == "sendspin":
        return AdbTvAdjuster()
    return DspAdjuster(client, target_member.player_id)


async def measure_once(client, group, mic_idx, mic_channels, sr, out_dir, label, chirp_ref,
                        duration=MIN_TRACK_SECONDS, music=None):
    track_wav = out_dir / f"{label}.wav"
    track_flac = out_dir / f"{label}.flac"
    generate_track(str(track_wav), str(chirp_ref), duration, duration, samplerate=sr, music=music)
    tag_as_flac(track_wav, track_flac, f"Autotune {label}")
    url = deploy_and_serve("ai1", track_flac, f"{label}.flac", 8799, first_call=False)
    rec = await run_one_pass(client, group.player_id, url, mic_idx, mic_channels, sr, duration)
    rec_wav = out_dir / f"{label}_recording.wav"
    save_wav(rec_wav, sr, rec)
    rows, deltas = analyze(str(rec_wav), str(chirp_ref), interval=duration, start_offset=LEAD_IN,
                            out_csv=str(out_dir / f"{label}_results.csv"))
    if not rows or len(rows[0]["peak_times_s"].split(";")) < 2:
        return None
    peak_times = [float(t) for t in rows[0]["peak_times_s"].split(";")]
    return sorted(peak_times)  # [earlier, later]


async def main():
    import time
    out_dir = Path(f"autotune_{int(time.time())}")
    out_dir.mkdir(parents=True, exist_ok=True)
    sr = 48000

    token = await ensure_token("10.10.10.105", 8095, force_login=False)
    async with aiohttp.ClientSession() as session:
        client = MusicAssistantClient(ma_url("10.10.10.105", 8095), session, token=token)
        await client.connect()
        ready = asyncio.Event()
        listen_task = asyncio.create_task(client.start_listening(ready))
        await ready.wait()

        group, target_member = await pick_pair(client)
        adjuster = build_adjuster(client, target_member)
        print(f"\nTuning: {target_member.name} ({target_member.provider}) within group {group.name}, "
              f"max {adjuster.max_delay_ms}ms")

        mic_idx, mic_channels = await pick_mic(sr)

        chirp_ref = out_dir / "chirp_ref.wav"
        calib_wav = out_dir / "calib.wav"
        generate_track(str(calib_wav), str(chirp_ref), duration=MIN_TRACK_SECONDS,
                        interval=MIN_TRACK_SECONDS, samplerate=sr)
        deploy_and_serve("ai1", chirp_ref, "chirp_ref.wav", 8799, first_call=True)
        await calibrate(mic_idx, mic_channels, sr, "ai1", 8799, None)

        probe_delay_ms = min(PROBE_DELAY_MS, adjuster.max_delay_ms)
        try:
            await ainput("\n>>> Make the room quiet, then press Enter to identify which peak "
                          f"is {target_member.name}... ")

            print(f"\n[identify] baseline pass (no correction)...")
            baseline_peaks = await measure_once(client, group, mic_idx, mic_channels, sr,
                                                 out_dir, "identify_baseline", chirp_ref)
            if baseline_peaks is None:
                raise SystemExit("baseline pass found no two-peak chirp — check mic/placement")
            print(f"  baseline peaks: {baseline_peaks}")

            print(f"[identify] applying a recognizable {probe_delay_ms:.0f}ms test delay to "
                  f"{target_member.name}...")
            await adjuster.apply(probe_delay_ms)
            await asyncio.sleep(1)
            probe_peaks = await measure_once(client, group, mic_idx, mic_channels, sr,
                                              out_dir, "identify_probe", chirp_ref)
            if probe_peaks is None:
                raise SystemExit("probe pass found no two-peak chirp — check mic/placement")
            print(f"  probe peaks: {probe_peaks}")

            # Identify which baseline value was the target by predicted absolute position, not
            # sort order (earlier/later slot can swap between measurements — verified by hand:
            # a naive "did the earlier slot or later slot move more" comparison gives the wrong
            # answer whenever the pre-existing skew exceeds about half the probe delay, which
            # our own data has shown happens — 229ms skews seen against a 300ms probe).
            probe_shift_s = probe_delay_ms / 1000.0
            baseline_target, baseline_other = identify_initial(baseline_peaks, probe_peaks, probe_shift_s)
            target_val, other_val = match_assignment(baseline_target, baseline_other, probe_peaks, probe_shift_s)
            print(f"  -> {target_member.name}'s peak identified at {target_val:.4f}s "
                  f"(other member at {other_val:.4f}s)")

            current_delay_ms = probe_delay_ms
            expected_shift_s = 0.0  # no further change applied since the probe measurement yet
            for i in range(MAX_ITERATIONS):
                peaks = await measure_once(client, group, mic_idx, mic_channels, sr,
                                            out_dir, f"iter_{i}", chirp_ref)
                if peaks is None:
                    print(f"[iter {i+1}] no two-peak chirp found, stopping")
                    break
                target_val, other_val = match_assignment(target_val, other_val, peaks, expected_shift_s)
                target_later_by_ms = (target_val - other_val) * 1000.0
                print(f"[iter {i+1}] {target_member.name} is "
                      f"{'later' if target_later_by_ms > 0 else 'earlier'} by "
                      f"{abs(target_later_by_ms):.2f} ms; current correction {current_delay_ms:.1f} ms")

                if abs(target_later_by_ms) < CONVERGE_TOLERANCE_MS:
                    print(f"  within {CONVERGE_TOLERANCE_MS:.0f}ms tolerance — converged")
                    break

                new_delay_ms = max(0.0, min(adjuster.max_delay_ms, current_delay_ms - target_later_by_ms))
                if abs(new_delay_ms - current_delay_ms) < 0.5:
                    # Stuck at the 0ms floor or the max_delay_ms ceiling and still outside
                    # tolerance: delay is additive-only (can't go negative) and capped, so this
                    # may be physically uncorrectable this way rather than a bug.
                    print(f"  stuck at {new_delay_ms:.0f}ms (floor/ceiling) and still "
                          f"{target_later_by_ms:.1f}ms off tolerance — stopping (residual is real)")
                    break
                print(f"  adjusting correction: {current_delay_ms:.1f} -> {new_delay_ms:.1f} ms")
                await adjuster.apply(new_delay_ms)
                expected_shift_s = (new_delay_ms - current_delay_ms) / 1000.0
                current_delay_ms = new_delay_ms
                await asyncio.sleep(1)
            else:
                print(f"reached {MAX_ITERATIONS} iterations without converging")

            print(f"\n=== Final: {target_member.name} delay = {current_delay_ms:.1f} ms "
                  f"(left in place, not reverted) ===")

        finally:
            try:
                await client.players.stop(group.player_id)
            except Exception:
                pass
            stop_remote_server("ai1", 8799)
            listen_task.cancel()


if __name__ == "__main__":
    _check_portaudio()
    _check_ffmpeg()
    asyncio.run(main())
