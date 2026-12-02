"""Publishes a tick to the feed every few seconds, from a plain thread.

vuka.publish works from anywhere in the process: a handler, a thread, a
timer. Every page subscribed to "feed" gets the message in its info().
"""

import sys
import threading
import time

import vuka


def start(every: float) -> None:
    def tick() -> None:
        n = 0
        while True:
            time.sleep(every)
            n += 1
            try:
                vuka.publish("feed", {"id": time.time_ns(), "text": f"tick {n}"})
            except Exception as e:  # the engine may be restarting
                print(f"ticker: {e}", file=sys.stderr)

    threading.Thread(target=tick, name="ticker", daemon=True).start()
