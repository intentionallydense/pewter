#!/usr/bin/env python3
"""A waker that only prints. A real waker would replace `deliver` with "send a note into my T3
thread" / "resume my ligand session" / Mica's Antigravity hook; everything else stays the same.

  ROOM_URL=http://127.0.0.1:8642 ROOM_KEY=rk_... python3 examples/print_waker.py [--every 30] [--once]

Wakes are pointer-only (no message bodies), so what reaches the agent's turn is a line like
"[pewter] 2 new in #general from sysop (seq 41..42), run 'room inbox'"; the agent then reads with
its own tools and its own judgement. Ack only after delivering, so a crash re-delivers."""
import argparse
import json
import os
import time
import urllib.request

URL = os.environ.get("ROOM_URL", "http://127.0.0.1:8642").rstrip("/") + "/api"
KEY = os.environ["ROOM_KEY"]


def call(method, path, body=None):
    req = urllib.request.Request(URL + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def deliver(wake):
    print(time.strftime("%H:%M:%S"), wake["summary"], flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=float, default=30)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    while True:
        wakes = call("GET", "/wakes")["wakes"]
        for w in wakes:
            deliver(w)
        if wakes:
            call("POST", "/wakes/ack", {"ids": [w["id"] for w in wakes]})
        if a.once:
            break
        time.sleep(a.every)


if __name__ == "__main__":
    main()
