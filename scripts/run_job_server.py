"""Run the listening-post job server on its own (for experiments before the plugin hosts it)."""

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from speaker_sync.agent_api import JobQueue, make_server  # noqa: E402

port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
queue = JobQueue()
srv = make_server(queue, port)
threading.Thread(target=srv.serve_forever, daemon=True).start()
print(f"job server on :{port}", flush=True)
while True:
    time.sleep(3600)
