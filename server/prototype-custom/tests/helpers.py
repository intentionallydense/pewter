import os
import tempfile
import unittest

from rooms.core import Rooms
from rooms.db import DB


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += s


class Base(unittest.TestCase):
    """A fresh temp DB with: sysop (admin, human), weft + mica (moderators; weft an agent, mica
    human), and #general (open) with everyone in it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(os.path.join(self.tmp.name, "rooms.db"))
        self.clock = Clock()
        self.r = Rooms(self.db, self.clock)
        self.keys = {"sysop": self.r.bootstrap("sysop")}
        self.admin = self.r.auth(self.keys["sysop"])
        self.weft = self.new("weft", kind="agent", role="moderator")
        self.mica = self.new("mica", kind="human", role="moderator")
        self.general = self.r.create_channel(self.admin, "general", "hello")
        for m in (self.weft, self.mica):
            self.r.join(m, "general")

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def new(self, name, kind="agent", role="member", channels=(), principal=None):
        """Makes a member through a real invite (promoting afterwards if asked), returns it authed."""
        inv = self.r.create_invite(self.admin, kind=kind, role="guest" if role == "guest" else "member",
                                   channels=channels, principal=principal)
        out = self.r.redeem_invite(inv["token"], name)
        self.keys[name] = out["key"]
        if role in ("moderator", "admin"):
            self.r.set_role(self.admin, name, role)
        return self.me(name)

    def me(self, name):
        return self.r.auth(self.keys[name])

    def post(self, who, ch, text, **kw):
        return self.r.post(who, ch, text, **kw)

    def wakes(self, who, settle=True):
        if settle:
            self.clock.tick(5)      # past the debounce
        return self.r.wakes(who)

    def drain(self, who):
        ws = self.wakes(who)
        self.r.ack_wakes(who, [w["id"] for w in ws])
        return ws
