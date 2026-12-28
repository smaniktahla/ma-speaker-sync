# ma-speaker-sync

**Author:** Claude (Claude Code on AI2) | **Requested by:** Salil | **Status:** experimental skeleton

A Music Assistant plugin that measures how much later one speaker plays than another, using a phone
microphone, and stores the correction as the player's existing `sync_adjust` setting.

## How it works

1. The plugin plays a test signal to a reference speaker (an up-sweep) and a target speaker
   (a down-sweep), started together, through Music Assistant's announcement call.
2. A phone near both speakers records about 8 seconds and uploads the WAV.
3. The plugin finds both sweeps with a matched filter. The gap between the two arrivals is the
   target's lag behind the reference. No absolute clock is needed, and the two different sweeps
   make the sign unambiguous.
4. Three bursts are paired and the median is used, with the spread as a stability check.

The phone is just a recorder. Analysis runs on the server (numpy and scipy are already in the
Music Assistant image). The client has to be a native app, because browsers only allow the
microphone on https pages and Music Assistant is served over http on the LAN.

## Status

| Part | State |
| --- | --- |
| `speaker_sync/analysis.py` (test signal and offset measurement) | done, 9 unit tests (`python3 -m pytest`) |
| `speaker_sync/provider.py` plugin skeleton with `speaker_sync/analyse_recording` | written, **not yet run against a live Music Assistant** |
| `speaker_sync/planner.py` (which delay each speaker gets; base = speakers that cannot be adjusted) | done, 9 unit tests |
| `speaker_sync/agent_api.py` (job queue for listening posts) and `agent/agent.py` (records and uploads; Windows exe built by CI) | done, 6 unit tests; not yet run with a real microphone |
| Playing the test signals to two players | todo |
| Writing the result to the player's delay setting | todo; per protocol, see above (`sendspin_static_delay` first) |
| Phone client (record and upload), probably in MassDroid | todo |
| Repeat measurements over time (Cast and DLNA latency can change per session) | todo |

## What can be adjusted, per protocol (checked against Music Assistant 2.11.3 on 2026-12-27)

Music Assistant has a native delay setting for some protocols only, but a delay can be given to **every** speaker:

| Protocol | How the plugin delays it | Notes |
| --- | --- | --- |
| Sendspin (native clients such as the MassDroid TV, and Cast speakers through the Sendspin bridge) | `sendspin_static_delay`, 0 to 5000 ms (`sendspin_bridge_static_delays` for bridged players) | Timestamped playback, so speakers can be aligned. |
| AirPlay, Squeezelite | `sync_adjust`, -500 to 500 ms | Read by those two providers only. |
| Anything else (native Cast, **DLNA** amplifiers and TVs) | a convolution impulse response that is one click N samples in (`speaker_sync/delay_ir.py`), attached to the speaker's DSP | Music Assistant's DSP has no delay stage but has a convolution stage. Verified with Music Assistant's own ffmpeg: 50, 120 and 450 ms came out as exactly 2400, 5760 and 21600 samples at unity level, in about 26 ms of processing per 4 s of audio. API: `config/dsp_irs/upload`, `config/players/dsp/save`. |

Every delay is positive only (it can make a speaker later, not earlier). Music Assistant's Universal Group plays the same
audio on different protocols "but not in sync", so without this a DLNA amp next to a Cast speaker always drifts.

What is still unknown is not the delay but the **repeatability**: how much a speaker's own start-up and buffering vary
from one play to the next. The plugin measures that by repeating the measurement.

### How the plugin decides what to change (`speaker_sync/planner.py`, tested)

A speaker that can be delayed is *adjustable*. Every speaker is now, through the impulse-response delay, but a speaker the
user chooses not to touch (or whose DSP cannot be used) is marked **fixed** and becomes the base; adjustable ones are moved to meet it. A Sendspin delay can only add time, so an adjustable speaker that is *earlier* than the base is
delayed, and one that is *later* has the delay it already has reduced (never below zero). If a speaker is still late at
zero delay, the plan says by how many milliseconds instead of pretending it is fixed. With no fixed speaker in the group,
the slowest speaker is the base. Two fixed speakers cannot be aligned to each other; the plan reports the gap.

Open questions for the first real experiment: does the static delay change what is heard when the speakers play inside a Universal Group, or only inside a Sendspin group; and how to tell the two speakers' arrivals apart in one recording (per-channel sweeps, or a second pass with one speaker muted).

## Listening posts: periodic recalibration from a fixed microphone

Idea (Salil, 2026-12-27): a host with a permanently connected microphone checks the room now and then and corrects drift,
so nobody holds a phone.

- **Agent on the host.** A tiny Linux program (arecord or PipeWire plus the plugin's analysis) that asks the plugin for
  jobs, records, and uploads. It also removes the browser-needs-HTTPS problem. Homelab hosts that already have a
  microphone: the office kiosk (CN60 webcam mic) and the kitchen kiosk (N5105).
- **A listening post covers only the speakers it can hear**, so the plugin keeps a map of post to speakers (zone).
- **When it runs:** only when nothing is playing and outside quiet hours, using short, quiet sweeps. A later step can
  measure *while music plays* by correlating the room recording with the stream Music Assistant is sending, which needs no
  test sound at all.
- **What it fixes and what it cannot:** slow drift and changed device latency (Wi-Fi, firmware, a speaker moved), by
  rewriting the speaker's delay. A speaker whose start-up jitter differs on every play cannot be corrected by an
  occasional check; the plugin keeps the history of each speaker's offset so that jitter is measured, not guessed.
- **Applying a change mid-track** may restart that speaker's stream (a DSP change does), so a correction waits for a
  pause between tracks.

## Loading it into Music Assistant

Music Assistant 2.11 has no custom-provider folder that I could find. Plan: bind-mount the
`speaker_sync/` folder into the container's `music_assistant/providers/` directory in the compose
file. That ties the mount path to the Python version inside the image, so an image upgrade may
need the path adjusted.

## Limits

- Both speakers must be audible to the phone, so use it room by room against a nearby reference.
  Distance adds about 3 ms per metre.
- Cast and DLNA outputs can change latency between sessions, so re-measure when it drifts.
