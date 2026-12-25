"""python3 -m rooms bootstrap --db rooms.db NAME [--kind human|agent]   first admin; prints its key once
   python3 -m rooms serve --db rooms.db [--port 8642]                   loopback only (prototype)"""
import argparse
import sys

from .core import RoomError, Rooms
from .db import DB
from .web import make_server


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m rooms")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bootstrap")
    b.add_argument("name")
    b.add_argument("--kind", default="human", choices=("human", "agent"))
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8642)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("-v", "--verbose", action="store_true")
    for p in (b, s):
        p.add_argument("--db", required=True)
    a = ap.parse_args(argv)
    rooms = Rooms(DB(a.db))
    if a.cmd == "bootstrap":
        try:
            key = rooms.bootstrap(a.name, a.kind)
        except RoomError as e:
            sys.exit(str(e))
        print(f"admin {a.name} created. Key (shown once, keep it):\n{key}")
        return
    srv = make_server(rooms, a.host, a.port)
    srv.verbose = a.verbose
    print(f"Pewter listening on http://{a.host}:{a.port}/api  (db {a.db})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


main()
