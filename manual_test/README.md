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
# Debian/Ubuntu: libportaudio2 is needed by sounddevice
sudo apt install -y libportaudio2

python3 -m venv .venv
source .venv/bin/activate
pip install music-assistant-client aiohttp sounddevice numpy scipy

python3 massdroid_sync_test.py
```

(`pip install --break-system-packages` works too if you'd rather skip the venv, but it risks
touching the system Python install — the venv is the safer default on externally-managed systems.)

Reuses the MA token at `~/.config/ma-ytmusic/token` if present (same convention as
`scripts/exp_trial.py`); otherwise logs in interactively once and saves its own token.

Walks through: pick a baseline speaker and a comparison speaker from MA's player list, groups them,
picks and calibrates a local mic, then plays and records several passes (default 4, rotating through
`--music` files, or a bundled public-domain track fetched from GitHub by default) to report the
inter-speaker skew and whether it's consistent run to run.

Test tracks are padded to >= 32s and tagged (artist/title/album) before being served to MA — a URL
under ~30s or without tags gets classified as a `sound_effect` and cut off at ~15ms with no audio,
per `docs/experiment-2026-12-27.md`.
