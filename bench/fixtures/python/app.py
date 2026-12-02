"""The benchmark's Python fixture: examples/counter's two pages, no ticker.

BENCH_PUBLISH (host:port) serves POST /publish?seq=N, which publishes
{"id": N, "text": "~SN~"} on "feed" and answers once vuka.publish returned:
the driver's broadcast trigger, the same endpoint the Go fixture serves.

At exit it prints "host calls: {method: n}" and "handler seconds:
{method: s}": the calls the engine made and the time the worker spent in
them (building the instance, the handler, dumping the state — not the
protocol's framing or JSON), so a run shows what share of it was Python.
"""

import atexit
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import vuka
from vuka import _worker

calls: dict[str, int] = {}
seconds: dict[str, float] = {}
_handle = _worker.Worker.handle


def _counted(self, method, params):
    t = time.perf_counter()
    try:
        return _handle(self, method, params)
    finally:
        calls[method] = calls.get(method, 0) + 1
        seconds[method] = seconds.get(method, 0.0) + time.perf_counter() - t


_worker.Worker.handle = _counted


@atexit.register
def _report():
    print("host calls:", json.dumps(calls), flush=True)
    print("handler seconds:", json.dumps({k: round(v, 4) for k, v in seconds.items()}), flush=True)


class Publish(BaseHTTPRequestHandler):
    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/publish":
            self.send_error(404)
            return
        try:
            seq = int(parse_qs(u.query)["seq"][0])
        except (KeyError, ValueError):
            self.send_error(400)
            return
        vuka.publish("feed", {"id": seq, "text": f"~S{seq}~"})
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    pub = os.environ.get("BENCH_PUBLISH", "127.0.0.1:18101")
    host, port = pub.rsplit(":", 1)
    srv = ThreadingHTTPServer((host, int(port)), Publish)
    threading.Thread(target=srv.serve_forever, name="publish", daemon=True).start()
    vuka.run(name="bench")
