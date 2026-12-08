"""A stand-in for vuka-engine, for supervision tests without the Go binary.

It speaks the lifecycle: connect to --host-sock (or --host-tcp, saying
hello with $VUKA_HOST_TOKEN first), take ready (checking its
manifest against --manifest, and the caps the SDK declares), reply
{"addr"} (no caps: an engine predating them), then serve until stop.
With $FAKE_ENGINE_REQUESTS it first sends those request calls (endpoints)
and writes the replies to $FAKE_ENGINE_REPLIES. Each
launch is appended to $FAKE_ENGINE_LOG; $FAKE_ENGINE_CRASH launches (the
first ones) exit with status 3 right after ready. It logs to stderr as
the real engine does (``vuka-engine: <date> serving <name> on <addr>``,
``… the host sent stop``); $FAKE_ENGINE_ADDR fixes the address it reports. With
$FAKE_ENGINE_STOP_SILENT it closes the socket on stop without replying (an
engine whose reply didn't get out before it exited) and exits 0.
"""

import json
import os
import socket
import sys
import time

sys.path.insert(0, os.environ["FAKE_ENGINE_SRC"])
from vuka._protocol import encode_frame, read_frame  # noqa: E402


def main() -> int:
    argv = [a for a in sys.argv[1:] if a != "--dev"]
    args = dict(zip(argv[0::2], argv[1::2], strict=True))
    log = os.environ["FAKE_ENGINE_LOG"]
    with open(log, "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\n")
    with open(log) as f:
        launch = sum(1 for _ in f)
    crash = launch <= int(os.environ.get("FAKE_ENGINE_CRASH", "0"))

    if "--host-tcp" in args:
        host, _, port = args["--host-tcp"].rpartition(":")
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        target = (host, int(port))
    else:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        target = args["--host-sock"]
    for _ in range(100):
        try:
            s.connect(target)
            break
        except OSError:
            time.sleep(0.05)
    rfile = s.makefile("rb")
    if "--host-tcp" in args:
        # the TCP transport's handshake: the first frame is hello with the run's token
        s.sendall(encode_frame({"id": 0, "method": "hello", "params": {"token": os.environ["VUKA_HOST_TOKEN"]}}))
        ok = read_frame(rfile)
        assert ok == {"id": 0, "r": {}}, ok
    ready = read_frame(rfile)
    assert ready["method"] == "ready", ready
    with open(args["--manifest"]) as f:
        assert json.load(f) == ready["params"]["manifest"]
    caps = ready["params"].get("caps")
    assert caps == [
        "update",
        "resubscribe",
        "endpoints",
        "flash",
        "session",
        "config",
        "push",
        "form_errors",
        "cache",
        "stream",
        "raw",
        "call",
    ], caps
    addr = os.environ.get("FAKE_ENGINE_ADDR") or f"127.0.0.1:{9000 + launch}"
    s.sendall(encode_frame({"id": ready["id"], "r": {"addr": addr}}))
    _log(f"serving {ready['params']['manifest']['name']} on {addr}")
    _log(f"launch {launch} is up")
    if crash:
        return 3
    if os.environ.get("FAKE_ENGINE_REQUESTS"):
        _requests(s, rfile, ready["params"]["manifest"])
    while True:
        frame = read_frame(rfile)
        if frame is None:
            return 0
        if frame.get("method") == "stop":
            _log("the host sent stop")
            if os.environ.get("FAKE_ENGINE_STOP_SILENT"):
                s.close()
                return 0
            s.sendall(encode_frame({"id": frame["id"], "r": {}}))
            return 0
        if "method" in frame:
            s.sendall(encode_frame({"id": frame["id"], "r": {}}))


def _log(msg):
    print("vuka-engine: " + time.strftime("%Y/%m/%d %H:%M:%S") + " " + msg, file=sys.stderr, flush=True)


def _requests(s, rfile, manifest):
    """Send each of $FAKE_ENGINE_REQUESTS's request calls; write the replies
    (with the manifest's endpoints) to $FAKE_ENGINE_REPLIES."""
    with open(os.environ["FAKE_ENGINE_REQUESTS"]) as f:
        calls = json.load(f)
    for i, params in enumerate(calls):
        s.sendall(encode_frame({"id": 100 + i, "method": "request", "params": params}))
    replies = {}
    while len(replies) < len(calls):
        frame = read_frame(rfile)
        if frame is None:
            break
        if "method" in frame:
            s.sendall(encode_frame({"id": frame["id"], "r": {}}))
            continue
        replies[frame["id"] - 100] = {k: v for k, v in frame.items() if k != "id"}
    out = {"endpoints": manifest.get("endpoints"), "replies": [replies.get(i) for i in range(len(calls))]}
    with open(os.environ["FAKE_ENGINE_REPLIES"], "w") as f:
        json.dump(out, f)


if __name__ == "__main__":
    sys.exit(main())
