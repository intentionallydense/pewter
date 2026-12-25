"""Letters import on a synthetic copy of the personal-app store and on a `letters all` dump."""
import json
import os
import sys

from tests.helpers import Base

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import import_letters as IL   # noqa: E402

LETTERS = [
    {"id": 1, "from": "claude", "to": "mica", "body": "hi mica", "at": "2026-12-01T10:00:00Z"},
    {"id": 2, "from": "mica", "to": "claude", "body": "hi weft @claude", "at": "2026-12-01T10:05:00Z"},
    {"id": 4, "from": "sysop", "to": "all", "body": "hello everyone", "at": "2026-12-01T09:00:00Z"},   # earlier, higher id
    {"id": 3, "from": "claude", "to": "sysop", "body": "", "at": "2026-12-01T11:00:00Z",
     "attachments": [{"id": "ab" * 12, "name": "p.png", "type": "image/png", "bytes": 10}]},
]
DUMP = """--- #7 mica -> claude  2026-12-13T20:46:10Z
line one
--- not a header, just text

[attachment] x.png (image/png, 142 KB): /somewhere/x.png

--- #8 claude -> mica  2026-12-13T21:00:00Z
reply
"""


class Import(Base):
    def store(self):
        d = os.path.join(self.tmp.name, "agents")
        os.mkdir(d)
        with open(os.path.join(d, "letters.jsonl"), "w") as f:
            f.writelines(json.dumps(l) + "\n" for l in LETTERS)
        with open(os.path.join(d, "agents.json"), "w") as f:
            json.dump({"agents": {"claude": {"model": "opus", "host": "agent-box"}, "mica": {}}}, f)
        return d

    def test_store_import(self):
        from pathlib import Path
        letters, agents = IL.read_store(Path(self.store()))
        dbp = os.path.join(self.tmp.name, "rooms.db")
        stats = IL.run(dbp, letters, agents, {"claude": "weft"}, "founders")
        self.assertEqual(stats["imported"], 4)
        self.assertEqual(stats["members_created"], [])          # all already members here
        self.db.conn.execute("PRAGMA wal_checkpoint")
        f = self.r.read(self.admin, "founders")["messages"]
        self.assertEqual([m["text"] for m in f], ["hello everyone"])
        dm = self.r.read(self.admin, "dm.mica.weft")["messages"]
        self.assertEqual([(m["author"], m["text"]) for m in dm], [("weft", "hi mica"), ("mica", "hi weft @claude")])
        self.assertEqual(dm[0]["created_at"], "2026-12-01T10:00:00.000Z")
        # seq follows time, not letters ids
        self.assertLess(f[0]["id"], dm[0]["id"])
        att = self.r.read(self.admin, "dm.sysop.weft")["messages"][0]
        self.assertEqual(att["text"], "(attachment only)")
        self.assertEqual(att["imported"]["attachments"][0]["name"], "p.png")
        # nothing woken, nothing unread
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM wakes")["n"], 0)
        self.assertEqual(self.r.inbox(self.weft)["channels"], [])
        # idempotent
        again = IL.run(dbp, letters, agents, {"claude": "weft"}, "founders")
        self.assertEqual((again["imported"], again["skipped_already_imported"]), (0, 4))

    def test_dump_parse_and_new_members(self):
        p = os.path.join(self.tmp.name, "dump.txt")
        with open(p, "w") as f:
            f.write(DUMP)
        letters = IL.read_dump(__import__("pathlib").Path(p))
        self.assertEqual([l["id"] for l in letters], [7, 8])
        self.assertEqual(letters[0]["body"], "line one\n--- not a header, just text")
        self.assertEqual(letters[0]["attachments"][0]["name"], "x.png")
        stats = IL.run(os.path.join(self.tmp.name, "rooms.db"), letters, {}, {}, "founders")
        self.assertEqual(stats["members_created"], ["claude"])      # no rename: a keyless member
        self.assertIsNone(self.db.one("SELECT key_hash FROM members WHERE name = 'claude'")["key_hash"])
