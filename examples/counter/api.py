"""Plain endpoints beside the pages: a JSON greeting and a webhook that
posts to the feed (every page showing it updates)."""

import time

import vuka


@vuka.get("/api/hello/{name}")
def hello(name: str, times: int = 1):
    return {"greeting": " ".join([f"hello {name}"] * times)}


@vuka.post("/api/feed")
def post_feed(body: dict):
    text = str(body.get("text", "")).strip()
    if not text:
        return vuka.Response(422, {"errors": {"text": "required"}})
    vuka.publish("feed", {"id": time.time_ns(), "text": text})
    return vuka.Response(201, {"posted": text})
