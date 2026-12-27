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
| Playing the test signals to two players | todo |
| Writing the result to each player's `sync_adjust` | todo; the sign convention of `sync_adjust` must be checked first |
| Phone client (record and upload), probably in MassDroid | todo |
| Repeat measurements over time (Cast and DLNA latency can change per session) | todo |

## Loading it into Music Assistant

Music Assistant 2.11 has no custom-provider folder that I could find. Plan: bind-mount the
`speaker_sync/` folder into the container's `music_assistant/providers/` directory in the compose
file. That ties the mount path to the Python version inside the image, so an image upgrade may
need the path adjusted.

## Limits

- Both speakers must be audible to the phone, so use it room by room against a nearby reference.
  Distance adds about 3 ms per metre.
- Cast and DLNA outputs can change latency between sessions, so re-measure when it drifts.
