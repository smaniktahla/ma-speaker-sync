import io
import sys
import threading
import urllib.request
import wave
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import agent  # noqa: E402

from speaker_sync.agent_api import JobQueue, make_server  # noqa: E402


def fake_wav(seconds: float) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"\x01\x00" * int(8000 * seconds))
    return buf.getvalue()


def test_jobs_go_to_the_right_host_oldest_first_and_only_once():
    q = JobQueue()
    a1, a2, b1 = q.create("a", 5), q.create("a", 6), q.create("b", 7)
    assert q.next_for("a").id == a1.id and q.next_for("a").id == a2.id and q.next_for("a") is None
    assert q.next_for("b").id == b1.id


def test_long_poll_wakes_when_a_job_arrives():
    q = JobQueue()
    threading.Timer(0.2, lambda: q.create("a", 3)).start()
    assert q.next_for("a", wait=3).seconds == 3


def test_result_only_accepted_for_a_taken_job_and_once():
    q = JobQueue()
    job = q.create("a", 2)
    assert not q.submit(job.id, b"x")          # nobody has taken it yet
    q.next_for("a")
    assert q.submit(job.id, b"wav") and not q.submit(job.id, b"again")
    assert q.wait_result(job.id) == b"wav"


def test_bad_jobs_are_refused():
    q = JobQueue()
    for host, secs in (("", 5), ("a", 0), ("a", 1000)):
        with pytest.raises(ValueError):
            q.create(host, secs)


def test_agent_round_trip_over_http_with_a_token():
    q = JobQueue()
    srv = make_server(q, 18911, token="s3cret", bind="127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    stop = threading.Event()
    log = []
    t = threading.Thread(target=agent.run_agent, kwargs=dict(
        server="http://127.0.0.1:18911", name="probook", record=fake_wav, token="s3cret",
        stop=stop.is_set, wait=1.0, log=log.append), daemon=True)
    t.start()
    try:
        req = urllib.request.Request("http://127.0.0.1:18911/jobs", data=b'{"host":"probook","seconds":0.5}', method="POST",
                                     headers={"X-Agent-Token": "s3cret"})
        job_id = __import__("json").load(urllib.request.urlopen(req, timeout=5))["id"]
        wav = q.wait_result(job_id, wait=10)
        assert wav is not None and wave.open(io.BytesIO(wav)).getnframes() == 4000
        assert "probook" in q.hosts()
        with pytest.raises(urllib.error.HTTPError) as err:                      # no token, no entry
            urllib.request.urlopen("http://127.0.0.1:18911/hosts", timeout=5)
        assert err.value.code == 403
    finally:
        stop.set(); srv.shutdown(); srv.server_close()


def test_level_meter_needs_no_numpy_and_reads_levels():
    import array as arr
    # a square wave of +-0.5 full scale has an RMS of 0.5, which is -6.02 dBFS
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(arr.array("h", [16384, -16384] * 400).tobytes())
    assert agent.level_dbfs(buf.getvalue()) == pytest.approx(-6.02, abs=0.05)
    empty = (b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x40\x1f\x00\x00\x80>\x00\x00"
             b"\x02\x00\x10\x00data\x00\x00\x00\x00")
    assert agent.level_dbfs(empty) == -120.0


def test_without_sounddevice_it_records_through_arecord(monkeypatch):
    calls = []
    monkeypatch.setitem(sys.modules, "sounddevice", None)                        # makes `import sounddevice` fail
    monkeypatch.setattr(agent.shutil, "which", lambda name: "/usr/bin/arecord")
    monkeypatch.setattr(agent.subprocess, "run", lambda cmd, **k: calls.append(cmd) or type("R", (), {"returncode": 0, "stdout": fake_wav(0.1), "stderr": b""})())
    out = agent.record_wav(2.0, device="hw:1,0")
    assert out == fake_wav(0.1)
    assert calls[0][:2] == ["arecord", "-q"] and "-D" in calls[0] and "hw:1,0" in calls[0] and "-d" in calls[0]


def test_arecord_failure_gives_a_readable_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    monkeypatch.setattr(agent.shutil, "which", lambda name: "/usr/bin/arecord")
    monkeypatch.setattr(agent.subprocess, "run", lambda cmd, **k: type("R", (), {"returncode": 1, "stdout": b"", "stderr": b"no soundcards found"})())
    with pytest.raises(RuntimeError, match="no soundcards found"):
        agent.record_wav(1.0)


def _wav_of(samples):
    import array as arr
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(arr.array("h", samples).tobytes())
    return buf.getvalue()


def test_a_constant_offset_is_not_counted_as_loudness():
    silent_with_offset = _wav_of([12000] * 4000)                       # a dead-quiet signal riding on 37% DC
    st = agent.level_stats(silent_with_offset)
    assert st["rms_dbfs"] < -100 and st["dc_percent"] == pytest.approx(36.6, abs=0.2)
    assert "harmless" in agent.describe_level(st)


def test_clipping_is_called_out():
    st = agent.level_stats(_wav_of([32767, -32768] * 2000))
    assert st["clipped_percent"] > 90 and "clips" in agent.describe_level(st)


def test_a_sensible_recording_is_ok():
    import math
    tone = [int(8000 * math.sin(i / 5)) for i in range(8000)]
    text = agent.describe_level(agent.level_stats(_wav_of(tone)))
    assert "clips" not in text and "hears almost nothing" not in text


def _tone(peak, n=8000):
    import math
    return _wav_of([int(peak * math.sin(i / 3)) for i in range(n)])


def _run_guided(quiet_wav, speech_wav):
    recordings = iter([quiet_wav, speech_wav])
    lines, prompts = [], []
    agent.guided_mic_test(record=lambda s: next(recordings), prompt=prompts.append, say=lines.append, countdown=1,
                          pause=lambda s: None)
    return "\n".join(lines), prompts


def test_guided_test_prompts_twice_and_says_the_gain_is_good():
    out, prompts = _run_guided(_tone(20), _tone(9000))
    assert len(prompts) == 2 and "STEP 1 of 2" in out and "STEP 2 of 2" in out
    assert "GAIN IS GOOD" in out


def test_guided_test_says_lower_when_the_voice_clips_or_the_quiet_room_is_loud():
    assert "LOWER the gain by about" in _run_guided(_tone(20), _wav_of([32767, -32768] * 4000))[0]
    assert "LOWER the gain by about" in _run_guided(_tone(9000), _tone(12000))[0]


def test_guided_test_says_raise_when_it_barely_hears_you():
    assert "RAISE the gain" in _run_guided(_tone(1), _tone(300))[0]


def test_the_users_own_numbers_get_a_concrete_reduction():
    """Quiet room -34 dBFS and speech peaking at -1.5 dBFS: lower by about 16 dB (the quiet-room target decides)."""
    quiet = {"rms_dbfs": -34.2, "peak_dbfs": -21.1, "dc_percent": 0.0, "clipped_percent": 0.0}
    speech = {"rms_dbfs": -18.1, "peak_dbfs": -1.5, "dc_percent": 0.0, "clipped_percent": 0.0}
    text = " ".join(agent.verdict(quiet, speech))
    assert "LOWER the gain by about 16 dB" in text and "Mic Boost" in text


def test_a_modest_gap_between_voice_and_room_noise_is_not_a_reason_to_change_anything():
    """The user's real numbers after adjusting: quiet -44.6, voice peak -10.9, only 17 dB apart. That is good."""
    quiet = {"rms_dbfs": -44.6, "peak_dbfs": -32.4, "dc_percent": 0.0, "clipped_percent": 0.0}
    speech = {"rms_dbfs": -27.4, "peak_dbfs": -10.9, "dc_percent": 0.0, "clipped_percent": 0.0}
    assert "GAIN IS GOOD" in " ".join(agent.verdict(quiet, speech))
