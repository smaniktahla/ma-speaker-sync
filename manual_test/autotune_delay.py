#!/usr/bin/env python3
"""Auto-tune a DSP delay correction on one group member toward another, iteratively.

Unlike massdroid_sync_test.py (pure measurement), this *changes* a real player's DSP
config on your Music Assistant server and leaves the final correction in place — it does
not revert on exit, because the whole point is to leave a lasting fix. It only works on a
member whose provider isn't sendspin/airplay/squeezelite (those have their own delay
settings, not exposed the same way) — confirmed live against this server: MA's generic
convolution-impulse-response DSP mechanism (config/dsp_irs/upload + config/players/dsp/save)
works on a native Chromecast player regardless of whether the *other* group member supports
Sendspin sync at all.

Reuses massdroid_sync_test.py's login/mic/deploy/measurement machinery and
speaker_sync/delay_ir.py's tested impulse-response generator.

Usage:
  python3 autotune_delay.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for speaker_sync

import aiohttp
from music_assistant_client.client import MusicAssistantClient
from music_assistant_models.dsp import ConvolutionFilter, DSPConfig, DSPFilterType
from speaker_sync.delay_ir import delay_ir_upload_payload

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
ADJUSTABLE_PROTOCOLS_EXCLUDED = {"sendspin", "airplay", "squeezelite"}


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
            f"are in the excluded set {ADJUSTABLE_PROTOCOLS_EXCLUDED} (their delay isn't set "
            "via the generic DSP mechanism)"
        )
    print(f"\nAdjustable member(s) in this group (provider not in {ADJUSTABLE_PROTOCOLS_EXCLUDED}):")
    target_member = await choose(adjustable, lambda m: f"{m.name} ({m.provider})",
                                  "Pick which member to apply the correction to")
    return group, target_member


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
        print(f"\nTuning: {target_member.name} ({target_member.provider}) within group {group.name}")

        mic_idx, mic_channels = await pick_mic(sr)

        chirp_ref = out_dir / "chirp_ref.wav"
        calib_wav = out_dir / "calib.wav"
        generate_track(str(calib_wav), str(chirp_ref), duration=MIN_TRACK_SECONDS,
                        interval=MIN_TRACK_SECONDS, samplerate=sr)
        deploy_and_serve("ai1", chirp_ref, "chirp_ref.wav", 8799, first_call=True)
        await calibrate(mic_idx, mic_channels, sr, "ai1", 8799, None)

        current_ir_id = None
        try:
            await ainput("\n>>> Make the room quiet, then press Enter to identify which peak "
                          f"is {target_member.name}... ")

            print(f"\n[identify] baseline pass (no correction)...")
            baseline_peaks = await measure_once(client, group, mic_idx, mic_channels, sr,
                                                 out_dir, "identify_baseline", chirp_ref)
            if baseline_peaks is None:
                raise SystemExit("baseline pass found no two-peak chirp — check mic/placement")
            print(f"  baseline peaks: {baseline_peaks}")

            print(f"[identify] applying a recognizable {PROBE_DELAY_MS:.0f}ms test delay to "
                  f"{target_member.name}...")
            current_ir_id = await upload_and_attach_delay(client, target_member.player_id, PROBE_DELAY_MS)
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
            probe_shift_s = PROBE_DELAY_MS / 1000.0
            baseline_target, baseline_other = identify_initial(baseline_peaks, probe_peaks, probe_shift_s)
            target_val, other_val = match_assignment(baseline_target, baseline_other, probe_peaks, probe_shift_s)
            print(f"  -> {target_member.name}'s peak identified at {target_val:.4f}s "
                  f"(other member at {other_val:.4f}s)")

            current_delay_ms = PROBE_DELAY_MS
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

                new_delay_ms = max(0.0, current_delay_ms - target_later_by_ms)
                if abs(new_delay_ms - current_delay_ms) < 0.5:
                    # Already at the 0ms floor and still later than tolerance: delay is
                    # additive-only, so this direction is physically uncorrectable this way.
                    print(f"  at the 0ms floor and still {target_later_by_ms:.1f}ms later than "
                          f"tolerance — delay can't go negative, stopping (residual is real)")
                    break
                print(f"  adjusting correction: {current_delay_ms:.1f} -> {new_delay_ms:.1f} ms")
                current_ir_id = await upload_and_attach_delay(
                    client, target_member.player_id, new_delay_ms, previous_ir_id=current_ir_id)
                expected_shift_s = (new_delay_ms - current_delay_ms) / 1000.0
                current_delay_ms = new_delay_ms
                await asyncio.sleep(1)
            else:
                print(f"reached {MAX_ITERATIONS} iterations without converging")

            print(f"\n=== Final: {target_member.name} DSP delay = {current_delay_ms:.1f} ms "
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
