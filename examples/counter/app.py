import os

import api  # noqa: F401 — its endpoints register on import
import ticker
import vuka

if __name__ == "__main__":
    every = float(os.environ.get("FEED_TICK", "10"))
    if every > 0:
        ticker.start(every)
    vuka.run()
