"""Jobs for listening-post agents: "record N seconds now". Pure Python, no Music Assistant imports.

The agent on a host with a microphone long-polls ``GET /next``, records, and uploads the WAV. The plugin (or a test
script) creates jobs and waits for the recording. The agent only makes outgoing requests, so no inbound firewall rule
is needed on the laptop or kiosk. Stdlib HTTP, so the same module serves the plugin and the standalone experiment.

    POST /jobs            {"host": "probook", "seconds": 12}   -> {"id": "..."}
    GET  /next?host=NAME&wait=25                                -> {"id", "seconds"} or 204 when idle
    POST /result/<id>     body = WAV                            -> {"ok": true}
    GET  /jobs/<id>/wav?wait=60                                 -> the WAV, or 204 while not ready
    GET  /hosts                                                 -> {"probook": seconds since it last asked, ...}
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MAX_SECONDS = 60
MAX_BODY = 40 * 1024 * 1024


@dataclass
class Job:
    id: str
    host: str
    seconds: float
    taken: bool = False
    wav: bytes | None = None
    created: float = field(default_factory=time.time)


class JobQueue:
    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._jobs: dict[str, Job] = {}
        self._seen: dict[str, float] = {}

    def create(self, host: str, seconds: float) -> Job:
        if not host or not 0 < seconds <= MAX_SECONDS:
            raise ValueError(f"need a host and 0 < seconds <= {MAX_SECONDS}")
        job = Job(id=uuid.uuid4().hex[:12], host=host, seconds=float(seconds))
        with self._cv:
            self._jobs[job.id] = job
            self._cv.notify_all()
        return job

    def next_for(self, host: str, wait: float = 0.0) -> Job | None:
        """The oldest waiting job for this host, blocking up to ``wait`` seconds for one to appear."""
        deadline = time.monotonic() + wait
        with self._cv:
            while True:
                self._seen[host] = time.time()
                waiting = [j for j in self._jobs.values() if j.host == host and not j.taken]
                if waiting:
                    job = min(waiting, key=lambda j: j.created)
                    job.taken = True
                    return job
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(remaining)

    def submit(self, job_id: str, wav: bytes) -> bool:
        with self._cv:
            job = self._jobs.get(job_id)
            if job is None or not job.taken or job.wav is not None:
                return False
            job.wav = wav
            self._cv.notify_all()
            return True

    def wait_result(self, job_id: str, wait: float = 0.0) -> bytes | None:
        deadline = time.monotonic() + wait
        with self._cv:
            while True:
                job = self._jobs.get(job_id)
                if job is None:
                    raise KeyError(job_id)
                if job.wav is not None:
                    return job.wav
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(remaining)

    def hosts(self) -> dict[str, float]:
        now = time.time()
        with self._cv:
            return {h: round(now - t, 1) for h, t in self._seen.items()}


def make_server(queue: JobQueue, port: int, token: str | None = None, bind: str = "0.0.0.0") -> ThreadingHTTPServer:  # noqa: S104
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes = b"", ctype: str = "application/json") -> None:
            self.send_response(code)
            if body:
                self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj).encode())

        def _authorized(self) -> bool:
            return token is None or self.headers.get("X-Agent-Token") == token

        def do_GET(self):
            if not self._authorized():
                return self._send(403)
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            wait = min(float(q.get("wait", 0) or 0), 60.0)
            if url.path == "/next":
                job = queue.next_for(q.get("host", ""), wait)
                return self._json(200, {"id": job.id, "seconds": job.seconds}) if job else self._send(204)
            if url.path == "/hosts":
                return self._json(200, queue.hosts())
            if url.path.startswith("/jobs/") and url.path.endswith("/wav"):
                try:
                    wav = queue.wait_result(url.path.split("/")[2], wait)
                except KeyError:
                    return self._send(404)
                return self._send(200, wav, "audio/wav") if wav is not None else self._send(204)
            self._send(404)

        def do_POST(self):
            if not self._authorized():
                return self._send(403)
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._send(413)
            body = self.rfile.read(length) if length else b""
            path = urlparse(self.path).path
            if path == "/jobs":
                try:
                    data = json.loads(body or b"{}")
                    job = queue.create(str(data.get("host", "")), float(data.get("seconds", 0)))
                except (ValueError, TypeError) as err:
                    return self._json(400, {"error": str(err)})
                return self._json(200, {"id": job.id})
            if path.startswith("/result/"):
                ok = queue.submit(path.rsplit("/", 1)[1], body)
                return self._json(200 if ok else 404, {"ok": ok})
            self._send(404)

    return ThreadingHTTPServer((bind, port), Handler)
