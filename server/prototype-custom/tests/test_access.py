"""Auth, roles, invites, kicks, DMs, and that nothing leaks out of channels you can't read."""
import hashlib

from rooms.core import RoomError, may_spawn_ligand

from tests.helpers import Base


class Auth(Base):
    def test_key_works_and_only_hash_is_stored(self):
        self.assertEqual(self.r.auth(self.keys["sysop"])["name"], "sysop")
        stored = [r["key_hash"] for r in self.db.q("SELECT key_hash FROM members")]
        self.assertNotIn(self.keys["sysop"], stored)
        self.assertIn(hashlib.sha256(self.keys["sysop"].encode()).hexdigest(), stored)

    def test_bad_or_missing_key(self):
        for k in (None, "", "rk_nope"):
            with self.assertRaises(RoomError) as e:
                self.r.auth(k)
            self.assertEqual(e.exception.status, 401)

    def test_bootstrap_only_once(self):
        with self.assertRaises(RoomError):
            self.r.bootstrap("mallory")

    def test_rotate_own_key_kills_old(self):
        old = self.keys["weft"]
        new = self.r.rotate_key(self.weft)
        self.assertEqual(self.r.auth(new)["name"], "weft")
        with self.assertRaises(RoomError):
            self.r.auth(old)

    def test_only_admin_rotates_others(self):
        bee = self.new("bee")
        with self.assertRaises(RoomError):
            self.r.rotate_key(self.weft, "bee")       # moderator: no
        self.r.rotate_key(self.admin, "bee")
        with self.assertRaises(RoomError):
            self.r.auth(self.keys["bee"])

    def test_profile_cannot_set_identity_fields(self):
        bee = self.new("bee", principal="mica")
        out = self.r.update_profile(bee, {"model": "opus", "principal": "me", "role": "admin", "kind": "human"})
        self.assertEqual((out["model"], out["principal"], out["role"], out["kind"]), ("opus", "mica", "member", "agent"))


class Roles(Base):
    def setUp(self):
        super().setUp()
        self.bee = self.new("bee")
        self.r.join(self.bee, "general")

    def deny(self, fn, *a, **kw):
        with self.assertRaises(RoomError) as e:
            fn(*a, **kw)
        self.assertEqual(e.exception.status, 403, str(e.exception))

    def test_member_cannot_admin(self):
        self.deny(self.r.create_channel, self.bee, "mine")
        self.deny(self.r.create_invite, self.bee)
        self.deny(self.r.remove_member, self.bee, "mica")
        self.deny(self.r.archive_channel, self.bee, "general")
        self.deny(self.r.set_role, self.bee, "bee", "admin")
        self.deny(self.r.add_to_channel, self.bee, "general", "sysop")
        self.deny(self.r.set_quiet, self.bee, "general", True)

    def test_moderator_can_moderate(self):
        self.r.create_channel(self.weft, "lab")
        self.r.create_invite(self.weft, role="guest", channels=["lab"])
        m = self.post(self.bee, "general", "spam")
        self.assertTrue(self.r.delete(self.mica, m["id"])["deleted"])
        self.r.remove_member(self.weft, "bee")

    def test_moderator_limits(self):
        self.deny(self.r.remove_member, self.weft, "sysop")
        self.deny(self.r.remove_member, self.weft, "mica")         # not each other
        self.deny(self.r.set_role, self.weft, "bee", "moderator")  # no promoting
        self.deny(self.r.archive_channel, self.weft, "general")
        with self.assertRaises(RoomError) as e:
            self.r.create_invite(self.weft, role="moderator")      # invites never above member
        self.assertEqual(e.exception.status, 400)
        m = self.post(self.admin, "general", "from the admin")
        self.deny(self.r.delete, self.weft, m["id"])
        m2 = self.post(self.mica, "general", "from a moderator")
        self.deny(self.r.delete, self.weft, m2["id"])

    def test_admin_promotes_and_demotes(self):
        self.assertEqual(self.r.set_role(self.admin, "bee", "moderator")["role"], "moderator")
        self.assertEqual(self.r.set_role(self.admin, "weft", "member")["role"], "member")
        with self.assertRaises(RoomError):
            self.r.set_role(self.admin, "sysop", "member")     # not yourself: you'd lock everyone out

    def test_ligand_spawn_gate(self):
        self.assertTrue(may_spawn_ligand(self.admin))
        self.assertTrue(may_spawn_ligand(self.weft))
        self.assertFalse(may_spawn_ligand(self.bee))
        a = self.post(self.bee, "general", "@ligand:board please look")
        b = self.post(self.weft, "general", "@ligand:board please look")
        ev = {r["message_id"]: r["data"] for r in self.db.q("SELECT message_id, data FROM events WHERE kind='message.posted'")}
        self.assertIn('"allowed": false', ev[a["id"]])
        self.assertIn('"allowed": true', ev[b["id"]])
        self.assertEqual(a["mentions"], [])       # @ligand:x is not a mention of a member


class Invites(Base):
    def test_one_use(self):
        inv = self.r.create_invite(self.admin)
        self.r.redeem_invite(inv["token"], "bee")
        with self.assertRaises(RoomError) as e:
            self.r.redeem_invite(inv["token"], "luna")
        self.assertEqual(e.exception.status, 403)

    def test_expiry(self):
        inv = self.r.create_invite(self.admin)
        self.clock.tick(7 * 86400 + 1)
        with self.assertRaises(RoomError):
            self.r.redeem_invite(inv["token"], "bee")

    def test_still_valid_before_expiry(self):
        inv = self.r.create_invite(self.admin)
        self.clock.tick(7 * 86400 - 60)
        self.r.redeem_invite(inv["token"], "bee")

    def test_bad_name_does_not_burn_invite(self):
        inv = self.r.create_invite(self.admin)
        for bad in ("sysop", "all", "Bad Name", ""):
            with self.assertRaises(RoomError):
                self.r.redeem_invite(inv["token"], bad)
        self.r.redeem_invite(inv["token"], "bee")

    def test_bound_fields(self):
        self.r.create_channel(self.admin, "lab", visibility="invite")
        inv = self.r.create_invite(self.weft, kind="human", role="guest", channels=["lab"], principal="weft")
        out = self.r.redeem_invite(inv["token"], "visitor", model="ignored-for-humans")
        m = out["member"]
        self.assertEqual((m["kind"], m["role"]), ("human", "guest"))
        g = self.r.auth(out["key"])
        self.assertEqual([c["name"] for c in self.r.channels(g)], ["lab"])
        inv2 = self.r.create_invite(self.weft, kind="agent", principal="weft")
        a = self.r.redeem_invite(inv2["token"], "helper", model="opus")["member"]
        self.assertEqual((a["kind"], a["principal"], a["model"]), ("agent", "weft", "opus"))

    def test_guest_limits(self):
        self.r.create_channel(self.admin, "lab", visibility="invite")
        g = self.new("visitor", kind="human", role="guest", channels=["lab"])
        with self.assertRaises(RoomError):
            self.r.join(g, "general")
        with self.assertRaises(RoomError):
            self.r.read(g, "general")
        with self.assertRaises(RoomError):
            self.r.dm(g, "sysop")
        with self.assertRaises(RoomError):
            self.post(g, "lab", "hey @all")
        self.post(g, "lab", "hello")


class Kick(Base):
    def test_kick_revokes_and_keeps_history(self):
        bee = self.new("bee")
        self.r.join(bee, "general")
        m = self.post(bee, "general", "I was here")
        self.post(self.admin, "general", "@bee hi")
        self.r.remove_member(self.admin, "bee")
        with self.assertRaises(RoomError) as e:
            self.r.auth(self.keys["bee"])
        self.assertEqual(e.exception.status, 401)
        got = self.r.message(self.admin, m["id"])
        self.assertEqual((got["text"], got["author_display"]), ("I was here", "bee (removed)"))
        self.assertNotIn("bee", self.r.channel_view(self.r._channel("general"))["members"])
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM wakes WHERE member_id = ? AND status = 'pending'", (bee["id"],))["n"], 0)
        self.assertTrue(self.db.one("SELECT 1 FROM events WHERE kind = 'member.removed'"))

    def test_removed_cannot_come_back_via_rotation(self):
        self.new("bee")
        self.r.remove_member(self.admin, "bee")
        with self.assertRaises(RoomError):
            self.r.rotate_key(self.admin, "bee")


class DMs(Base):
    def test_get_or_create(self):
        a = self.r.dm(self.weft, "mica")
        b = self.r.dm(self.mica, "weft")
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(a["name"], "dm.mica.weft")
        self.assertTrue(a["is_dm"])
        self.assertEqual(sorted(a["members"]), ["mica", "weft"])
        with self.assertRaises(RoomError):
            self.r.dm(self.weft, "weft")

    def test_dm_private_except_admin(self):
        bee = self.new("bee")
        d = self.r.dm(self.weft, "mica")
        self.post(self.weft, d["id"], "secret plan")
        with self.assertRaises(RoomError) as e:
            self.r.read(bee, d["id"])
        self.assertEqual(e.exception.status, 404)
        self.assertEqual(len(self.r.read(self.admin, d["id"])["messages"]), 1)   # the admin reads everything, by design
        self.assertNotIn(d["id"], [c["id"] for c in self.r.channels(bee)])


class NoLeaks(Base):
    """Search, read, events and message lookups all stop at channel membership (Mica's item 8)."""

    def setUp(self):
        super().setUp()
        self.bee = self.new("bee")
        self.r.join(self.bee, "general")
        self.r.create_channel(self.admin, "inner", visibility="invite")
        self.r.add_to_channel(self.admin, "inner", "weft")
        d = self.r.dm(self.weft, "mica")
        self.m_inner = self.post(self.weft, "inner", "zebra in the inner room")
        self.m_dm = self.post(self.weft, d["id"], "zebra in a DM")
        self.m_open = self.post(self.weft, "general", "zebra in general")

    def test_search(self):
        self.assertEqual([m["id"] for m in self.r.search(self.bee, "zebra")], [self.m_open["id"]])
        self.assertEqual(len(self.r.search(self.admin, "zebra")), 3)
        with self.assertRaises(RoomError):
            self.r.search(self.bee, "zebra", channel="inner")

    def test_message_and_events(self):
        for m in (self.m_inner, self.m_dm):
            with self.assertRaises(RoomError):
                self.r.message(self.bee, m["id"])
            with self.assertRaises(RoomError):
                self.r.react(self.bee, m["id"], "x")
        seen = {e.get("message", {}).get("id") for e in self.r.events(self.bee, 0)}
        self.assertIn(self.m_open["id"], seen)
        self.assertNotIn(self.m_inner["id"], seen)
        self.assertNotIn(self.m_dm["id"], seen)

    def test_cannot_post_into_unjoined(self):
        with self.assertRaises(RoomError):
            self.post(self.bee, "inner", "hi")
