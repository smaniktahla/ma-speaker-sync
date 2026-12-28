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


def test_level_meter_reads_silence_and_signal():
    pytest.importorskip("numpy")
    assert agent.level_dbfs(fake_wav(0.2)) > -100
