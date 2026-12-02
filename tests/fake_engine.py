"""A stand-in for vuka-engine, for supervision tests without the Go binary.

It speaks the lifecycle: connect to --host-sock, take ready (checking its
manifest against --manifest, and the caps the SDK declares), reply
{"addr"} (no caps: an engine predating them), then serve until stop. Each
launch is appended to $FAKE_ENGINE_LOG; $FAKE_ENGINE_CRASH launches (the
first ones) exit with status 3 right after ready.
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

    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    for _ in range(100):
        try:
            s.connect(args["--host-sock"])
            break
        except OSError:
            time.sleep(0.05)
    rfile = s.makefile("rb")
    ready = read_frame(rfile)
    assert ready["method"] == "ready", ready
    with open(args["--manifest"]) as f:
        assert json.load(f) == ready["params"]["manifest"]
    assert ready["params"].get("caps") == ["update", "resubscribe"], ready["params"].get("caps")
    s.sendall(encode_frame({"id": ready["id"], "r": {"addr": "127.0.0.1:%d" % (9000 + launch)}}))
    if crash:
        return 3
    while True:
        frame = read_frame(rfile)
        if frame is None:
            return 0
        if frame.get("method") == "stop":
            s.sendall(encode_frame({"id": frame["id"], "r": {}}))
            return 0
        if "method" in frame:
            s.sendall(encode_frame({"id": frame["id"], "r": {}}))


if __name__ == "__main__":
    sys.exit(main())
