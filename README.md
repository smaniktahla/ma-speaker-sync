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
| Playing the test signals to two players | todo |
| Writing the result to the player's delay setting | todo; per protocol, see above (`sendspin_static_delay` first) |
| Phone client (record and upload), probably in MassDroid | todo |
| Repeat measurements over time (Cast and DLNA latency can change per session) | todo |

## What can be adjusted, per protocol (checked against Music Assistant 2.11.3 on 2026-12-27)

The plugin can only correct a speaker that has a delay setting, and that depends on the protocol it plays over:

| Protocol | Delay setting | Notes |
| --- | --- | --- |
| Sendspin (native clients such as the MassDroid TV, and **Cast speakers through the Sendspin bridge**) | `sendspin_static_delay`, 0 to 5000 ms (`sendspin_bridge_static_delays` for bridged players) | Timestamped playback, so speakers can be aligned. Only a positive delay exists, so the *earlier* speaker is delayed to match the later one. |
| AirPlay, Squeezelite | `sync_adjust`, -500 to 500 ms | Read by those two providers only. |
| Chromecast (native), DLNA | none | Music Assistant's Universal Group plays the same audio on them "but not in sync"; there is nothing to write. A DLNA-only speaker (for example an amplifier) cannot be aligned by any plugin. |

Every Cast speaker on the author's server also exposes Sendspin, so measuring and aligning Cast speakers means using their Sendspin output.

### How the plugin decides what to change (`speaker_sync/planner.py`, tested)

Speakers whose protocol has no delay setting (DLNA, native Cast) are **fixed**: they are the base. Adjustable ones are
moved to meet the base. A Sendspin delay can only add time, so an adjustable speaker that is *earlier* than the base is
delayed, and one that is *later* has the delay it already has reduced (never below zero). If a speaker is still late at
zero delay, the plan says by how many milliseconds instead of pretending it is fixed. With no fixed speaker in the group,
the slowest speaker is the base. Two fixed speakers cannot be aligned to each other; the plan reports the gap.

Open questions for the first real experiment: does the static delay change what is heard when the speakers play inside a Universal Group, or only inside a Sendspin group; and how to tell the two speakers' arrivals apart in one recording (per-channel sweeps, or a second pass with one speaker muted).

## Loading it into Music Assistant

Music Assistant 2.11 has no custom-provider folder that I could find. Plan: bind-mount the
`speaker_sync/` folder into the container's `music_assistant/providers/` directory in the compose
file. That ties the mount path to the Python version inside the image, so an image upgrade may
need the path adjusted.

## Limits

- Both speakers must be audible to the phone, so use it room by room against a nearby reference.
  Distance adds about 3 ms per metre.
- Cast and DLNA outputs can change latency between sessions, so re-measure when it drifts.
