"""python3 -m waker CONFIG.json   (see service.py for the config format)"""
import json
import sys

from .service import Waker

if len(sys.argv) != 2:
    sys.exit(__doc__)
w = Waker(json.load(open(sys.argv[1])))
print(f"pewter waker: {len(w.clients)} agent(s) on {w.cfg['homeserver']}", flush=True)
try:
    w.run()
except KeyboardInterrupt:
    w.stop()
