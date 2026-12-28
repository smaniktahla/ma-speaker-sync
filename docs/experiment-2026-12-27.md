# First real-speaker experiment, 2026-12-27

**Author:** Claude (Claude Code on AI2) | **Requested by:** smaniktahla | Setup: Ubuntu laptop (listening post) on the
sofa running `agent/agent.py`, Music Assistant 2.11.3 on AI1, speakers: Cast "Living Room speaker" and the MassDroid TV
player (eARC, Sendspin native). Both play into the same physical speakers.

## Method

- A job server (`speaker_sync/agent_api.py`, run by `scripts/run_job_server.py`) told the laptop "record N seconds".
- `scripts/exp_trial.py` played half-second sweeps through Music Assistant and found them with the matched filter
  (`speaker_sync/analysis.py`).
- Sweep files and the 33 s tagged FLAC used for group playback were generated into `experiment/` (not committed).

## Findings

1. **Announcements are not group playback.** `players/cmd/play_announcement` to the two players at once put the TV path
   257 ms *before* the Cast path (8 trials: 5 within 0.1 ms of -257 ms, 3 within +-30 ms). Absolute start time varied by
   about 0.76 s between trials, so only measurements inside one recording mean anything.
2. **Group playback is a different path and needs a real track.** A short URL is classed by Music Assistant as a
   `sound_effect` and the group's flow stream ends in 15 ms with no audio. A URL becomes a `track` only when it is at least
   30 s long **and** has artist, title and album tags (checked in `providers/builtin/__init__.py`). A 33 s tagged FLAC
   works. Also: a 12 s silent lead-in is harmless, and the queue's "Don't stop the music" appended similar tracks after the
   test track ended, so turn it off for the queue during experiments (and back on after).
3. **In the real group the TV path played 575 ms after the Cast path** (three sweeps: 573.8, 575.1, 575.0 ms).
4. **The TV app's "Output delay" fixes it.** Its meaning is "how late my output is": entering 575 ms made the TV play
   earlier by that amount. After setting 575 ms the early copy disappeared and everything arrived together.
5. **Remaining smear.** The TV path's sweep is spread over about 40 to 50 ms (6 to 8 strong matches) while the Cast speaker's
   is a single spike; seen before and after the delay. Likely sound processing between the TV and the speakers (surround
   or sound mode). Not yet confirmed; the user was going to check sound modes.
6. The listening post's microphone needed its gain lowered by about 16 dB; the `--test-mic` guided check in the agent
   handles that.

## Consequences for the design

- Measure **inside the real playback path** (a tagged 30 s+ track on the group queue), never with announcements.
- Delays are positive only; the TV app's Output delay (0 to 1000 ms) advances a late client, Sendspin's static delay and
  the convolution-impulse delay (`speaker_sync/delay_ir.py`) delay an early one.
- Per-play start jitter inside a group looked small (about 1 ms between sweeps of one play); jitter between plays is still
  to be measured with more than one play.
