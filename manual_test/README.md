# manual_test

**Author:** Claude (Claude Code on AI2) | **Requested by:** Salil

A simpler, standalone alternative to the `speaker_sync` plugin's dual-sweep/job-server/phone-agent
design. That design's precise two-sweep coordination (via `agent_api.py` + `agent/agent.py`) proved
unreliable in practice. This instead plays one real song with a single embedded broadband chirp on
a Music Assistant sync group, records it on whatever mic is local to wherever you run the script,
and matched-filters the recording to find both speakers' chirp arrivals — same idea, no coordination
between two separate devices required.

## Usage

```bash
# Debian/Ubuntu: the one system library that genuinely can't be pip-bundled, plus venv support
sudo apt install -y libportaudio2 python3-venv

python3 massdroid_sync_test.py
```

The script creates its own `.venv` next to itself and installs its Python deps into it on first
run, then re-execs itself there — no manual `pip`/`venv` steps needed. It also detects and rebuilds
a broken/partial venv (e.g. left over from a system missing `ensurepip`) rather than trying to run
with it. ffmpeg is bundled too, via the `static-ffmpeg` package (downloads a static binary on first
use if the system doesn't already have one on PATH) — no `apt`/`brew` needed for that one.
`libportaudio2` is the one thing that genuinely can't be gotten this way: `sounddevice`'s PyPI
wheel bundles PortAudio on macOS/Windows but not on Linux, where it links the system `.so` — needs
`sudo` once; it'll tell you if that's missing. Set `MASSDROID_SYNC_NO_VENV=1` to skip the self-venv
and use the current interpreter's packages instead.

Reuses the MA token at `~/.config/ma-ytmusic/token` if present (same convention as
`scripts/exp_trial.py`); otherwise logs in interactively once and saves its own token.

Walks through: pick an existing multi-speaker group/player (an "A + B" entry, shown with its
member count), or pick "create a new temporary group" and choose two individual speakers — the
script creates a `universal_group` player for them (`players/create_group_player`, the same
mechanism behind every existing "A + B" entry — confirmed against the real server) and removes it
again when the test finishes. It never uses `players/cmd/group` to live-sync two arbitrary players:
that hung indefinitely on a mixed-protocol pair (a Sendspin TV + a Cast speaker) — see
`docs/experiment-2026-12-27.md`, which already found mixed protocols need a group player, not ad
hoc pairing. The matched filter doesn't need to know in advance which member is "first" — it just
finds however many distinct chirp arrivals are in the recording.

Then picks a local mic — but only after actually probing every candidate device with a real
open+record attempt (mono, then stereo; up to 5s each). A device that merely *claims* support
(via `sounddevice.query_devices()`) is not trusted: on one real laptop, PipeWire's "pipewire" and
"default" virtual devices both failed immediately with `PortAudioError: Invalid number of
channels` despite reporting 128 max input channels, while the real hardware device worked but
only in stereo (downmixed to mono afterward). `.monitor` devices (PipeWire/Pulse loopback-of-
output, never a real mic) are excluded by name before probing even starts. Only devices that
actually passed the probe are offered in the menu.

Then calibrates ambient noise, and plays/records several passes (default 4, rotating through
`--music` files, or a bundled public-domain track fetched from GitHub by default) to report the
inter-speaker skew and whether it's consistent run to run.

Test tracks are padded to >= 32s and tagged (artist/title/album) before being served to MA — a URL
under ~30s or without tags gets classified as a `sound_effect` and cut off at ~15ms with no audio,
per `docs/experiment-2026-12-27.md`.

Ctrl-C at any point stops playback and removes any temporary group before exiting (verified: a
`finally` block wraps the whole picking/calibration/run-loop section, and `asyncio.run()` does
deliver the cancellation to it on SIGINT) — it won't leave a speaker playing or a temporary group
dangling.

## autotune_delay.py

Goes one step further than measuring: picks a group member whose provider isn't
sendspin/airplay/squeezelite (those have their own delay settings, not this one) and iteratively
corrects its timing using Music Assistant's convolution-impulse-response DSP mechanism
(`config/dsp_irs/upload` + `config/players/dsp/save` — confirmed live against this server; not
wrapped by the installed `music-assistant-client` version, called directly via `send_command`).
Reuses `speaker_sync/delay_ir.py` for the impulse response itself. 0..5000ms.

**Also** drives massdroid-TV's own adb-triggered `TvOutputDelayReceiver` (see the sibling
`massdroid-TV` repo, `atv/src/debug/`) for a `sendspin` member — confirmed end to end against
a real device, including reading the applied value back from the live playback engine. This
value is *never* visible in Music Assistant's own player config (a deliberate choice in that
app's own code — `set_output_delay` isn't declared as a supported command — confirmed by
reading the Sendspin provider's own source on the MA server), so this script can't read it
back either; it only tracks what it has itself set. 0..1000ms (that app's own
`MANUAL_OUTPUT_DELAY_MAX_MS`), and needs `adb` reachable to the TV with that debug build
installed and running. airplay/squeezelite have their own delay setting (`sync_adjust`,
-500..500ms) but no adjuster is implemented for them yet, so they're excluded from the
"adjustable member" menu.

**Unlike `massdroid_sync_test.py`, this leaves its change in place — it does not revert on
exit.** That's the point: it's making a real, lasting correction, not just measuring.

It first applies a large, easily-recognized test delay (300ms, or less if the chosen member's
own max is lower) to identify which of the two measured chirp peaks belongs to the member being
tuned, then iterates: measure skew, compute a new delay, apply it, re-measure. Peak identity is
tracked by predicted absolute position each step, not by sort order — the earlier/later slot
can swap between measurements (confirmed: a naive "which slot moved more" comparison gives the
wrong answer once the pre-existing skew exceeds about half the probe delay, which real
measurements on this setup have shown happens). Delay is additive-only (can't go negative) and
capped per member, so a correction that would need to go below 0 or above that cap correctly
reports it can't fully converge, rather than oscillating or looping forever (verified by
simulation for both the floor and the ceiling).

```bash
python3 autotune_delay.py
```
