"""Messages: events underneath, mentions, paging, search, reactions, idempotency, sanitising."""
import json

from rooms.core import RoomError, mentions_in

from tests.helpers import Base


class Events(Base):
    def test_edit_and_delete_are_events(self):
        m = self.post(self.weft, "general", "first")
        self.r.edit(self.weft, m["id"], "second")
        got = self.r.message(self.mica, m["id"])
        self.assertEqual(got["text"], "second")
        self.assertIsNotNone(got["edited_at"])
        self.r.delete(self.weft, m["id"])
        got = self.r.message(self.mica, m["id"])
        self.assertTrue(got["deleted"])
        self.assertIsNone(got["text"])
        kinds = [r["kind"] for r in self.db.q("SELECT kind FROM events WHERE message_id = ? ORDER BY seq", (m["id"],))]
        self.assertEqual(kinds, ["message.posted", "message.edited", "message.deleted"])
        # the log keeps the original text; nothing served shows it
        self.assertIn("first", self.db.one("SELECT data FROM events WHERE seq = ?", (m["id"],))["data"])
        self.assertNotIn("first", json.dumps(self.r.events(self.mica, 0)))
        self.assertNotIn("second", json.dumps(self.r.events(self.mica, 0)))
        self.assertEqual(self.r.search(self.mica, "second"), [])

    def test_only_own_edit(self):
        m = self.post(self.weft, "general", "mine")
        with self.assertRaises(RoomError):
            self.r.edit(self.mica, m["id"], "yours now")
        with self.assertRaises(RoomError):
            self.r.edit(self.admin, m["id"], "even the admin can't")

    def test_member_cannot_delete_others(self):
        bee = self.new("bee")
        self.r.join(bee, "general")
        m = self.post(self.weft, "general", "x")
        with self.assertRaises(RoomError):
            self.r.delete(bee, m["id"])
        self.assertTrue(self.r.delete(self.admin, m["id"])["deleted"])

    def test_author_stamped_from_key(self):
        m = self.post(self.weft, "general", "hi")
        data = json.loads(self.db.one("SELECT data FROM events WHERE seq = ?", (m["id"],))["data"])
        self.assertEqual((m["author"], data["author_kind"]), ("weft", "agent"))

    def test_archived_is_read_only(self):
        self.r.archive_channel(self.admin, "general")
        with self.assertRaises(RoomError):
            self.post(self.weft, "general", "anyone?")
        self.assertNotIn("general", [c["name"] for c in self.r.channels(self.weft)])


class Mentions(Base):
    def test_parse(self):
        self.assertEqual(mentions_in("hi @Weft and @mica, @weft again"), ["weft", "mica"])
        self.assertEqual(mentions_in("mail me at a@weft.net"), [])
        self.assertEqual(mentions_in("`@weft` and ```\n@mica\n``` but @sysop"), ["sysop"])
        self.assertEqual(mentions_in("@ligand:board"), [])

    def test_only_existing_members_stored(self):
        m = self.post(self.weft, "general", "@mica @nobody @sysop")
        self.assertEqual(m["mentions"], ["mica", "sysop"])


class Paging(Base):
    def setUp(self):
        super().setUp()
        self.ids = [self.post(self.weft, "general", f"m{i}")["id"] for i in range(10)]

    def test_latest_and_after(self):
        d = self.r.read(self.mica, "general", limit=3)
        self.assertEqual([m["text"] for m in d["messages"]], ["m7", "m8", "m9"])
        d = self.r.read(self.mica, "general", after_seq=self.ids[2], limit=4)
        self.assertEqual([m["text"] for m in d["messages"]], ["m3", "m4", "m5", "m6"])
        self.assertTrue(d["more"])
        d = self.r.read(self.mica, "general", after_seq=d["next_after_seq"], limit=4)
        self.assertEqual([m["text"] for m in d["messages"]], ["m7", "m8", "m9"])
        self.assertFalse(d["more"])

    def test_before(self):
        d = self.r.read(self.mica, "general", before=self.ids[3], limit=2)
        self.assertEqual([m["text"] for m in d["messages"]], ["m1", "m2"])

    def test_thread(self):
        root = self.ids[0]
        a = self.post(self.mica, "general", "reply", thread=root)
        b = self.post(self.weft, "general", "reply to reply", thread=a["id"])
        self.assertEqual(b["thread"], root)        # flattened to the root
        d = self.r.read(self.mica, "general", thread=root)
        self.assertEqual([m["id"] for m in d["messages"]], [root, a["id"], b["id"]])
        self.r.create_channel(self.admin, "other")
        with self.assertRaises(RoomError):
            self.post(self.admin, "other", "x", thread=root)


class Search(Base):
    def test_finds_and_is_safe(self):
        self.post(self.weft, "general", "the quick brown fox")
        self.post(self.weft, "general", "lazy dog")
        self.assertEqual([m["text"] for m in self.r.search(self.mica, "quick fox")], ["the quick brown fox"])
        for nasty in ('fox" OR "dog', "NEAR(", "*", "a AND", "100%_"):
            self.r.search(self.mica, nasty)      # no FTS syntax errors leak through


class Extras(Base):
    def test_client_id_idempotent(self):
        a = self.post(self.weft, "general", "once", client_id="abc")
        b = self.post(self.weft, "general", "once (retry)", client_id="abc")
        self.assertEqual(a["id"], b["id"])
        c = self.post(self.mica, "general", "same id, other author", client_id="abc")
        self.assertNotEqual(a["id"], c["id"])

    def test_reactions_toggle_and_never_wake(self):
        bee = self.new("bee")
        self.r.join(bee, "general")
        self.r.update_profile(bee, {"wake_policy": {"mode": "all", "channels": ["*"]}})
        m = self.post(self.weft, "general", "nice")
        self.drain(bee)
        self.assertEqual(self.r.react(self.mica, m["id"], "👍")["reactions"], {"👍": ["mica"]})
        self.assertEqual(self.r.react(self.admin, m["id"], "👍")["reactions"], {"👍": ["mica", "sysop"]})
        self.assertEqual(self.r.react(self.mica, m["id"], "👍")["reactions"], {"👍": ["sysop"]})
        self.assertEqual(self.wakes(bee), [])

    def test_invisible_characters_stripped(self):
        m = self.post(self.weft, "general", "abc\u202edcba\u200b\u2066x\u2069 👨\u200d👩")
        self.assertEqual(m["text"], "abcdcbax 👨\u200d👩")       # ZWJ kept for emoji
        ch = self.r.create_channel(self.admin, "t", topic="top\u202eic")
        self.assertEqual(ch["topic"], "topic")
