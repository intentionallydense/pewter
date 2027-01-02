"""The wake rules engine, fed hand-made /sync responses with a fake clock."""
import unittest

from waker.rules import (CARRY_S, CREATOR_PL, HOP_LIMIT, IDENTITY_TYPE, JOB_HOP_LIMIT, JOB_TYPE,
                         LATCH_TTL_S, MENTION_HOP_LIMIT, QUIET_TYPE, RATE_N, ROOM_HOP_S, SETTINGS_TYPE, Engine, clean,
                         ligand_spawn_allowed, parse_wake)

S = ":pewter.test"
ADM, MICA, WEFT, BEE, LUNA = (f"@{n}{S}" for n in ("admin", "mica", "weft", "bee", "luna"))
GEN, LAB, DM = f"!gen{S}", f"!lab{S}", f"!dm{S}"


class Sim(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.n = 0
        self.cfg = {"humans": [ADM], "agents": {a: {"default_wake": "mentions"} for a in (WEFT, BEE, LUNA)}}
        self.e = Engine(self.cfg)
        names = [{"type": "m.room.canonical_alias", "state_key": "", "content": {"alias": "#general" + S}}]
        for a in (WEFT, BEE, LUNA):
            self.sync(a, {GEN: {"state": names}}, initial=True)
            self.sync(a, {LAB: {"state": [{"type": "m.room.name", "state_key": "", "content": {"name": "Lab"}}]}}, initial=True)
        self.sync(BEE, {DM: {}}, acct=[{"type": "m.direct", "content": {ADM: [DM]}}], initial=True)

    def sync(self, agent, rooms, acct=(), initial=False, invite=None, leave=()):
        join = {}
        for r, b in rooms.items():
            join[r] = {"timeline": {"events": b.get("timeline", [])}, "state": {"events": b.get("state", [])},
                       "account_data": {"events": b.get("account_data", [])}, "ephemeral": {"events": b.get("ephemeral", [])},
                       "summary": b.get("summary", {})}
        self.n += 1
        if initial:
            self.e.s["agents"][agent]["since"] = None
        self.e.ingest(agent, {"next_batch": f"s{self.n}", "rooms": {"join": join, "invite": invite or {}, "leave": {r: {} for r in leave}},
                              "account_data": {"events": list(acct)}}, self.now)

    def ev(self, sender, body, *, mentions=None, thread=None, notice=False, edit=None, ts=None, room_mention=None):
        self.n += 1
        c = {"msgtype": "m.notice" if notice else "m.text", "body": body}
        if mentions is not None or room_mention:
            c["m.mentions"] = {"user_ids": mentions or []}
            if room_mention:
                c["m.mentions"]["room"] = True
        if thread:
            c["m.relates_to"] = {"rel_type": "m.thread", "event_id": thread}
        if edit:
            c["m.relates_to"] = {"rel_type": "m.replace", "event_id": edit}
        return {"event_id": f"$e{self.n}", "type": "m.room.message", "sender": sender, "content": c,
                "origin_server_ts": int((ts or self.now) * 1000)}

    def post(self, room, sender, body, to=(WEFT, BEE, LUNA), **kw):
        """Every agent's sync sees the event (as it would on a real server)."""
        e = self.ev(sender, body, **kw)
        for a in to:
            self.sync(a, {room: {"timeline": [e]}})
        return e

    def due(self, settle=5):
        self.now += settle
        return self.e.due(self.now)

    def jobs(self, agent, settle=5):
        return [j for j in self.due(settle) if j["agent"] == agent]

    def mark_read(self, agent, room, ev):
        eid = ev["event_id"] if isinstance(ev, dict) else ev
        self.sync(agent, {room: {"account_data": [{"type": "m.fully_read", "content": {"event_id": eid}}]}})


class Policy(Sim):
    def test_initial_sync_never_wakes(self):
        e = self.ev(ADM, f"@bee old news", mentions=[BEE])
        self.e.s["agents"][BEE]["since"] = None
        self.sync(BEE, {GEN: {"timeline": [e]}})
        self.assertEqual(self.due(), [])

    def test_mentions_default(self):
        self.post(GEN, ADM, "chatter")
        self.assertEqual(self.due(), [])
        self.post(GEN, ADM, "@bee look", mentions=[BEE])
        [j] = self.due()
        self.assertEqual((j["agent"], j["reasons"]), (BEE, ["mention"]))
        self.assertIn("1 new message in #general from admin", j["text"])

    def test_mentions_fallback_without_m_mentions(self):
        self.post(GEN, ADM, "hey @luna, and bee@example.com")
        self.assertEqual([j["agent"] for j in self.due()], [LUNA])

    def test_m_mentions_is_authoritative(self):
        self.post(GEN, ADM, "quoting '@bee' but not pinging", mentions=[])
        self.assertEqual(self.due(), [])

    def test_dm_wakes_with_label(self):
        self.post(DM, ADM, "psst", to=(BEE,))
        [j] = self.due()
        self.assertEqual(j["reasons"], ["dm"])
        self.assertIn("DM with admin", j["text"])

    def test_dm_by_member_count(self):
        room = f"!pair{S}"
        self.sync(LUNA, {room: {"summary": {"m.joined_member_count": 2}}})
        self.post(room, MICA, "hi", to=(LUNA,))
        self.assertEqual(self.due()[0]["reasons"], ["dm"])

    def test_config_all_and_never(self):
        self.cfg["agents"][BEE]["rooms"] = {"#general" + S: {"wake": "all"}}
        self.cfg["agents"][LUNA]["default_wake"] = "never"
        self.post(GEN, ADM, "@luna hello all", mentions=[LUNA])
        [j] = self.due()
        self.assertEqual((j["agent"], j["reasons"]), (BEE, ["channel"]))

    def test_account_data_beats_config(self):
        self.cfg["agents"][BEE]["rooms"] = {GEN: {"wake": "all"}}
        self.sync(BEE, {GEN: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "never"}}]}})
        self.post(GEN, ADM, "@bee hi", mentions=[BEE])
        self.assertEqual(self.due(), [])

    def test_digest(self):
        self.sync(BEE, {LAB: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "digest:10m"}}]}})
        self.post(LAB, ADM, "one")
        self.now += 60
        self.post(LAB, MICA, "two")
        self.assertEqual(self.due(), [])
        [j] = self.jobs(BEE, settle=600)
        self.assertTrue(j["digest"])
        self.assertEqual(j["rooms"][0]["count"], 2)
        self.assertIn("Lab", j["text"])

    def test_digest_room_mention_wakes_now(self):
        self.sync(BEE, {LAB: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "digest:30m"}}]}})
        self.post(LAB, ADM, "plain chatter")
        self.post(LAB, ADM, "@bee are you there?", mentions=[BEE])
        [j] = self.jobs(BEE, settle=10)
        self.assertFalse(j["digest"])
        self.assertIn("mention", j["reasons"])

    def test_digest_room_reply_in_my_thread_wakes_now(self):
        self.sync(BEE, {LAB: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "digest:30m"}}]}})
        root = self.post(LAB, ADM, "topic")
        mine = self.post(LAB, BEE, "my answer", thread=root["event_id"])
        self.now += 3600; self.due()                       # flush anything queued so far
        self.mark_read(BEE, LAB, mine)                     # the agent has read up to its own post
        self.post(LAB, ADM, "follow-up question", thread=root["event_id"])
        [j] = self.jobs(BEE, settle=10)
        self.assertFalse(j["digest"])
        self.assertIn("thread", j["reasons"])
        last = self.post(LAB, ADM, "other topic")          # a thread I never posted in stays in the digest
        self.mark_read(BEE, LAB, last)
        self.post(LAB, ADM, "reply there", thread=last["event_id"])
        self.assertEqual(self.jobs(BEE, settle=10), [])
        # A thread I started (posted the root message of) wakes me on BOTH human and agent (@ligand) replies!
        my_root = self.post(LAB, BEE, "@ligand:ligand started by bee")
        self.mark_read(BEE, LAB, my_root)
        self.post(LAB, ADM, "is this machine still up?", thread=my_root["event_id"])
        [j_root] = self.jobs(BEE, settle=10)
        self.assertIn("thread", j_root["reasons"])
        self.mark_read(BEE, LAB, {"event_id": j_root["events"][-1]["event_id"]})
        self.post(LAB, MICA, "agent job report back", thread=my_root["event_id"])
        [j_agent_root] = self.jobs(BEE, settle=10)
        self.assertIn("thread", j_agent_root["reasons"])

    def test_humans_wake_mode_wakes_on_unmentioned_human_but_not_plain_agent(self):
        self.sync(BEE, {GEN: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "humans"}}]}})
        self.post(GEN, MICA, "plain agent message without mention")
        self.assertEqual(self.jobs(BEE, settle=10), [])
        h = self.post(GEN, ADM, "unmentioned human question")
        [j] = self.jobs(BEE, settle=10)
        self.assertIn("channel", j["reasons"])
        self.mark_read(BEE, GEN, h)
        self.post(GEN, MICA, "@bee explicit agent mention", mentions=[BEE])
        [j2] = self.jobs(BEE, settle=10)
        self.assertIn("mention", j2["reasons"])

    def test_never_wakes_on_edits_reactions_notices_own(self):
        e = self.post(GEN, ADM, "@bee typo", mentions=[BEE])
        self.due()
        self.post(GEN, ADM, "@bee fixed", mentions=[BEE], edit=e["event_id"])
        self.post(GEN, ADM, "@bee bot notice", mentions=[BEE], notice=True)
        r = {"event_id": "$r1", "type": "m.reaction", "sender": ADM,
             "content": {"m.relates_to": {"rel_type": "m.annotation", "event_id": e["event_id"], "key": "x"}}}
        self.sync(BEE, {GEN: {"timeline": [r]}})
        self.post(GEN, BEE, "@bee talking to myself", mentions=[BEE])
        self.assertEqual(self.due(), [])

    def test_stale_events_never_wake(self):
        self.post(GEN, ADM, "@bee from the archive", mentions=[BEE], ts=self.now - 7200)
        self.assertEqual(self.due(), [])

    def test_quiet_room(self):
        q = {"type": QUIET_TYPE, "state_key": "", "content": {"quiet": True}, "event_id": "$q"}
        self.sync(BEE, {GEN: {"timeline": [q]}})
        self.post(GEN, ADM, "@bee shh", mentions=[BEE], to=(BEE,))
        self.assertEqual(self.due(), [])

    def test_parse_wake(self):
        for ok in ("mentions", "all", "never", "digest:5m"):
            parse_wake(ok)
        self.assertIsNone(parse_wake("default"))
        for bad in ("loud", "digest:0m", "digest:5", "digest:99999m"):
            with self.assertRaises(ValueError):
                parse_wake(bad)


class Debounce(Sim):
    def test_burst_coalesces_pointer_only(self):
        for i in range(3):
            self.post(GEN, ADM if i % 2 == 0 else MICA, f"@bee secret body {i}", mentions=[BEE])
            self.now += 1
        self.assertEqual(self.e.due(self.now), [])                      # 3 s in (1 s after msg 2): still waiting
        self.assertEqual(self.due(2), [])                               # 5 s in (3 s after msg 2): slid to t+6
        [j] = self.due(2)                                               # 7 s in (>4 s after msg 2): fires once
        self.assertEqual(j["rooms"][0]["count"], 3)
        self.assertIn("3 new messages in #general from admin, mica", j["text"])
        self.assertIn("pewter inbox", j["text"])
        self.assertNotIn("secret", str(j))

    def test_sliding_debounce_capped_at_max_debounce(self):
        for i in range(12):
            self.post(GEN, ADM, f"@bee drip {i}", mentions=[BEE], to=(BEE,))
            self.now += 3
            if i < 9:
                self.assertEqual(self.e.due(self.now), [])
        # Capped at created + 30s even though drips arrived every 3s (< 4s debounce)
        jobs = self.e.due(self.now)
        self.assertEqual(len(jobs), 1)
        self.assertGreaterEqual(jobs[0]["rooms"][0]["count"], 10)

    def test_typing_holds_until_followup_or_cap(self):
        self.post(DM, ADM, "image.png", to=(BEE,))
        self.now += 2
        self.sync(BEE, {DM: {"ephemeral": [{"type": "m.typing", "content": {"user_ids": [ADM]}}]}})
        self.assertEqual(self.due(3), [])                               # t=5 (>4s): held while ADM is typing
        self.assertEqual(self.due(3), [])                               # t=8: still typing
        # Unrelated non-human typing in another room must NOT hold GEN wakes
        self.post(GEN, ADM, "@luna quick", mentions=[LUNA], to=(LUNA,))
        self.sync(LUNA, {GEN: {"ephemeral": [{"type": "m.typing", "content": {"user_ids": [MICA]}}]}})
        self.assertEqual(len(self.jobs(LUNA, settle=5)), 1)
        # ADM finishes typing caption in DM and clears typing
        self.post(DM, ADM, "here is what it looks like", to=(BEE,))
        self.sync(BEE, {DM: {"ephemeral": [{"type": "m.typing", "content": {"user_ids": []}}]}})
        [j] = self.jobs(BEE, settle=5)
        self.assertEqual(j["rooms"][0]["count"], 2)

    def test_typing_hold_respects_max_debounce_cap(self):
        self.post(DM, ADM, "first line", to=(BEE,))
        self.sync(BEE, {DM: {"ephemeral": [{"type": "m.typing", "content": {"user_ids": [ADM]}}]}})
        for _ in range(10):
            self.now += 3
            self.sync(BEE, {DM: {"ephemeral": [{"type": "m.typing", "content": {"user_ids": [ADM]}}]}})
            jobs = self.e.due(self.now)
            if jobs:
                self.assertEqual(jobs[0]["rooms"][0]["count"], 1)
                break
        else:
            self.fail("typing hold exceeded max_debounce ceiling")

    def test_read_marker_drops_pending(self):
        e = self.post(GEN, ADM, "@bee hi", mentions=[BEE])
        self.sync(BEE, {GEN: {"account_data": [{"type": "m.fully_read", "content": {"event_id": e["event_id"]}}]}})
        self.assertEqual(self.due(), [])
        self.assertEqual(self.e.s["agents"][BEE]["log"][-1]["status"], "read")

    def test_receipt_drops_pending_and_partial(self):
        a = self.post(GEN, ADM, "@bee one", mentions=[BEE])
        self.post(GEN, ADM, "@bee two", mentions=[BEE])
        rc = {"type": "m.receipt", "content": {a["event_id"]: {"m.read": {BEE: {"ts": 1}}}}}
        self.sync(BEE, {GEN: {"ephemeral": [rc]}})
        [j] = self.due()
        self.assertEqual(j["rooms"][0]["count"], 1)                     # only "two" is still unread

    def test_old_marker_event_after_new(self):
        a = self.post(GEN, ADM, "@bee one", mentions=[BEE])
        self.due()
        rc = {"type": "m.receipt", "content": {a["event_id"]: {"m.read": {BEE: {"ts": 1}}}}}
        self.sync(BEE, {GEN: {"ephemeral": [rc]}})
        self.post(GEN, ADM, "@bee two", mentions=[BEE])
        self.assertEqual(len(self.due()), 1)

    def test_own_post_does_not_swallow_interleaved_arrival(self):
        self.post(GEN, ADM, "@bee interleaved while bee was thinking", mentions=[BEE])
        self.post(GEN, BEE, "reply to earlier message")
        [j] = self.jobs(BEE)
        self.assertEqual(j["rooms"][0]["count"], 1)

    def test_one_wake_per_room_until_read(self):
        """Sylvia 12-25 11:44: wake once on the first unread message in a room; stay quiet on that
        room until the agent's read marker advances past the wake, then arm again."""
        self.post(GEN, ADM, "@bee first", mentions=[BEE], to=(BEE,))
        self.assertEqual(len(self.jobs(BEE)), 1)
        # Subsequent arrivals in GEN (minutes apart, different senders) do NOT re-wake while unread
        self.now += 30
        self.post(GEN, MICA, "@bee second", mentions=[BEE], to=(BEE,))
        self.assertEqual(self.jobs(BEE), [])
        self.now += 30
        e3 = self.post(GEN, ADM, "@bee third", mentions=[BEE], to=(BEE,))
        self.assertEqual(self.jobs(BEE), [])
        # Another room (DM) still wakes normally while GEN is latched unread
        self.post(DM, ADM, "separate room", to=(BEE,))
        self.assertEqual(len(self.jobs(BEE)), 1)
        # Once BEE reads GEN, the latch clears and the next message wakes again
        self.mark_read(BEE, GEN, e3)
        self.post(GEN, ADM, "@bee fourth after read", mentions=[BEE], to=(BEE,))
        self.assertEqual(len(self.jobs(BEE)), 1)

    def test_room_latch_logs_suppression_and_expires_after_ttl(self):
        self.post(GEN, ADM, "@bee first", mentions=[BEE], to=(BEE,))
        self.assertEqual(len(self.jobs(BEE)), 1)
        self.now += 60
        e2 = self.post(GEN, ADM, "@bee second while latched", mentions=[BEE], to=(BEE,))
        self.assertEqual(self.jobs(BEE), [])
        last_log = self.e.s["agents"][BEE]["log"][-1]
        self.assertEqual((last_log["status"], last_log["why"], last_log["events"]),
                         ("suppressed", "latched", [e2["event_id"]]))
        # After LATCH_TTL_S without read advancing (e.g. single-room read elsewhere or missed wake),
        # the stale latch expires rather than blackholing the room for hours:
        self.now += LATCH_TTL_S
        e3 = self.post(GEN, ADM, "@bee third after ttl", mentions=[BEE], to=(BEE,))
        [j] = self.jobs(BEE)
        self.assertEqual(j["events"][-1]["event_id"], e3["event_id"])


class Guards(Sim):
    def test_rate_limit_queues_agent_wakes_and_delivers_human_immediately(self):
        # Agent->agent wakes cap at RATE_N per RATE_WINDOW, then queue until the window opens:
        for i in range(RATE_N + 2):
            self.post(GEN, ADM, "reset hops", to=())  # keep ADM out of BEE's wake items
            self.e.s["hops"][GEN] = {"h": 0, "at": self.now}
            self.e.s["carry"][MICA] = {"h": 0, "at": self.now, "scope": GEN}
            e = self.post(GEN, MICA, f"@bee {i}", mentions=[BEE], to=(BEE,))
            got = self.jobs(BEE, settle=30)
            self.assertEqual(len(got), 1 if i < RATE_N else 0)
            if got:
                self.mark_read(BEE, GEN, e)
        # While agent wakes are rate-held, a human reply delivers immediately (never holds a human)!
        eh = self.post(GEN, ADM, "@bee human follow-up!", mentions=[BEE], to=(BEE,))
        [jh] = self.jobs(BEE, settle=5)
        self.assertEqual(jh["rooms"][0]["count"], 3)  # coalesces the 2 held agent wakes + human wake
        self.assertEqual(jh["held_before"], 1)
        self.mark_read(BEE, GEN, eh)
        # Pure agent-only rate-hold still auto-delivers when RATE_WINDOW expires without any human post:
        self.e.s["hops"][GEN] = {"h": 0, "at": self.now}
        self.e.s["carry"][MICA] = {"h": 0, "at": self.now, "scope": GEN}
        self.post(GEN, MICA, "@bee held agent ping", mentions=[BEE], to=(BEE,))
        self.assertEqual(self.jobs(BEE, settle=30), [])
        [ja] = self.jobs(BEE, settle=600)
        self.assertEqual(ja["held_before"], 1)
        self.assertEqual(ja["rooms"][0]["count"], 1)
        self.assertIn("held back", ja["text"])

    def test_agent_chain_stops(self):
        # 1. Plain un-mentioned agent chatter in a wake="all" room still stops at HOP_LIMIT = 3:
        for u in (BEE, LUNA):
            self.sync(u, {LAB: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "all"}}]}})
        prev = self.post(LAB, ADM, "start open discussion", to=(BEE, LUNA))
        self.due()
        self.mark_read(BEE, LAB, prev)
        self.mark_read(LUNA, LAB, prev)
        pair, plain_woke = [BEE, LUNA], []
        for i in range(5):
            a, b = pair[i % 2], pair[(i + 1) % 2]
            prev = self.post(LAB, a, f"plain reply {i}", to=(BEE, LUNA))
            got = bool(self.jobs(b))
            plain_woke.append(got)
            if got:
                self.mark_read(b, LAB, prev)
        self.assertEqual(plain_woke, [True, True, False, False, False])
        self.assertEqual(HOP_LIMIT, 3)

        # 2. Explicit @mentions allow up to MENTION_HOP_LIMIT - 1 = 5 wakes, stopping at MENTION_HOP_LIMIT = 6:
        self.now += CARRY_S + 60
        prev = self.post(GEN, ADM, "@bee start", mentions=[BEE])
        self.due()
        woke = []
        for i in range(7):
            a, b = pair[i % 2], pair[(i + 1) % 2]
            self.mark_read(a, GEN, prev)
            prev = self.post(GEN, a, f"@{b[1:].split(':')[0]} your turn", mentions=[b])
            woke.append(bool(self.jobs(b)))
        self.assertEqual(woke, [True, True, True, True, True, False, False])
        self.assertEqual(MENTION_HOP_LIMIT, 6)
        self.assertIn("hops", {x["why"] for x in self.e.s["agents"][BEE]["log"]})

    def test_human_resets(self):
        for i in range(MENTION_HOP_LIMIT):
            self.post(GEN, BEE if i % 2 == 0 else LUNA, "chat")
        self.post(GEN, BEE, "@luna more", mentions=[LUNA])
        self.assertEqual(self.due(), [])
        self.post(GEN, ADM, "carry on")
        self.post(GEN, BEE, "@luna more", mentions=[LUNA])
        self.assertEqual(len(self.due()), 1)

    def test_hops_per_thread(self):
        root = self.post(GEN, ADM, "root")
        for i in range(MENTION_HOP_LIMIT - 1):
            self.post(GEN, BEE if i % 2 == 0 else WEFT, "in thread", thread=root["event_id"])
        self.post(GEN, LUNA, "@bee top level", mentions=[BEE])          # top level: last was human
        self.assertEqual(len(self.due()), 1)
        self.post(GEN, LUNA, "@bee in thread", mentions=[BEE], thread=root["event_id"])
        self.assertEqual(self.due(), [])

    def test_unknown_sender_counts_as_agent(self):
        s1, s2 = "@who1" + S, "@who2" + S
        for i in range(MENTION_HOP_LIMIT - 1):
            self.post(GEN, s1 if i % 2 == 0 else s2, "hm")
        self.post(GEN, s2, "@bee hey", mentions=[BEE])
        self.assertEqual(self.due(), [])

    def test_same_sender_consecutive_lines_one_hop(self):
        prev = self.post(GEN, ADM, "go ahead")
        self.due()
        self.post(GEN, WEFT, "part 1 of thought")
        p2 = self.post(GEN, WEFT, "@bee part 2 of same turn", mentions=[BEE])
        self.assertEqual(len(self.jobs(BEE)), 1)
        self.mark_read(BEE, GEN, p2)
        cur = p2
        pair = [BEE, WEFT]
        # Weft's 2 consecutive lines counted as hop 1, so hops 2..5 (4 more @mention replies) all wake:
        for step in range(MENTION_HOP_LIMIT - 2):
            a, b = pair[step % 2], pair[(step + 1) % 2]
            cur = self.post(GEN, a, f"@{b[1:].split(':')[0]} hop {step + 2}", mentions=[b])
            self.assertEqual(len(self.jobs(b)), 1)
            self.mark_read(b, GEN, cur)
        # Hop 6 (= MENTION_HOP_LIMIT, next speaker BEE -> WEFT) is suppressed:
        self.post(GEN, BEE, "@weft ping-pong", mentions=[WEFT])
        self.assertEqual(self.jobs(WEFT), [])

    def test_room_hops_decay_after_idle(self):
        for i in range(MENTION_HOP_LIMIT - 1):
            self.post(GEN, BEE if i % 2 == 0 else LUNA, "chat")
        self.post(GEN, WEFT, "@bee blocked now", mentions=[BEE])
        self.assertEqual(self.due(), [])
        self.now += ROOM_HOP_S + 60
        self.post(GEN, WEFT, "@bee 31m later, GPU finished", mentions=[BEE])
        self.assertEqual(len(self.jobs(BEE)), 1)

    def test_at_room_only_from_humans(self):
        self.post(GEN, WEFT, "@room agents assemble", room_mention=True)
        self.assertEqual(self.due(), [])
        self.post(GEN, MICA, "@room mica is an agent too", room_mention=True)
        self.assertEqual(self.due(), [])
        self.post(GEN, ADM, "@room standup", room_mention=True)
        self.assertEqual(sorted(j["agent"] for j in self.due()), [BEE, LUNA, WEFT])

    def test_ligand_gate(self):
        self.assertTrue(ligand_spawn_allowed(100))
        self.assertTrue(ligand_spawn_allowed(50))
        self.assertFalse(ligand_spawn_allowed(0))
        pl = {"type": "m.room.power_levels", "state_key": "", "event_id": "$pl",
              "content": {"users": {ADM: 100, WEFT: 50}, "users_default": 0}}
        self.sync(BEE, {GEN: {"timeline": [pl]}})
        e1 = self.post(GEN, WEFT, "@bee @ligand:board go", mentions=[BEE], to=(BEE,))
        [j] = self.due()
        self.assertEqual(j["ligand"], [{"projects": ["board"], "allowed": True, "room": GEN,
                                        "event_id": e1["event_id"], "sender": WEFT, "thread": e1["event_id"]}])
        self.mark_read(BEE, GEN, e1)
        e2 = self.post(GEN, MICA, "@bee @ligand:board go", mentions=[BEE], to=(BEE,))   # mica: PL default 0 here
        [j] = self.due()
        self.assertEqual(j["ligand"], [{"projects": ["board"], "allowed": False, "room": GEN,
                                        "event_id": e2["event_id"], "sender": MICA, "thread": e2["event_id"]}])

    def test_bidi_in_room_name_cleaned(self):
        room = f"!evil{S}"
        self.sync(BEE, {room: {"state": [{"type": "m.room.name", "state_key": "", "content": {"name": "ok\u202egnp.exe"}}]}})
        self.post(room, ADM, "@bee x", mentions=[BEE], to=(BEE,))
        [j] = self.due()
        self.assertIn("okgnp.exe", j["text"])
        self.assertNotIn("\u202e", j["text"])


def create_ev(sender, version="12", extra=None):
    c = {"room_version": version}
    if extra is not None:
        c["additional_creators"] = extra
    return {"type": "m.room.create", "state_key": "", "sender": sender, "content": c, "event_id": "$create"}


class Creators(Sim):
    """Mica #529 item 1: in room v12 creators are not in m.room.power_levels users."""
    PL = {"type": "m.room.power_levels", "state_key": "", "event_id": "$pl",
          "content": {"users": {WEFT: 50}, "users_default": 0}}

    def test_v12_creator_and_additional_creators_on_top(self):
        self.sync(BEE, {GEN: {"state": [create_ev(WEFT, extra=[ADM]), self.PL]}})
        self.assertEqual(self.e.power(GEN, ADM), CREATOR_PL)
        self.assertEqual(self.e.power(GEN, WEFT), CREATOR_PL)
        self.assertEqual(self.e.power(GEN, MICA), 0)
        e1 = self.post(GEN, ADM, "@bee @ligand:board go", mentions=[BEE], to=(BEE,))
        [j] = self.due()
        self.assertEqual(j["ligand"], [{"projects": ["board"], "allowed": True, "room": GEN,
                                        "event_id": e1["event_id"], "sender": ADM, "thread": e1["event_id"]}])

    def test_v11_creator_is_just_a_power_level(self):
        self.sync(BEE, {GEN: {"state": [create_ev(ADM, version="11", extra=[MICA]), self.PL]}})
        self.assertEqual(self.e.power(GEN, ADM), 0)          # not in users: v11 gives no creator bonus
        self.assertEqual(self.e.power(GEN, MICA), 0)
        self.sync(BEE, {LAB: {"state": [{**create_ev(ADM), "content": {}}]}})   # no room_version = "1"
        self.assertEqual(self.e.power(LAB, ADM), 0)


class Invites(Sim):
    """Mica #529 item 4: invites (new DMs, channel invites) wake the invitee, pointer-only."""

    def invite(self, room, sender, *, direct=False, name=None):
        st = [{"type": "m.room.member", "state_key": BEE, "sender": sender,
               "content": {"membership": "invite", **({"is_direct": True} if direct else {})}}]
        if name:
            st.append({"type": "m.room.name", "state_key": "", "sender": sender, "content": {"name": name}})
        return {room: {"invite_state": {"events": st}}}

    def test_new_invite_wakes_once_debounced(self):
        room = f"!new{S}"
        self.sync(BEE, {}, invite=self.invite(room, WEFT, name="Secret \u202eplans"))
        self.sync(BEE, {}, invite=self.invite(room, WEFT, name="Secret plans"))   # same invite again: not new
        self.now += 1
        self.assertEqual(self.e.due(self.now), [])                            # debounce
        [j] = self.due()
        self.assertEqual((j["agent"], j["reasons"]), (BEE, ["invite"]))
        self.assertIn("invited to Secret plans by weft", j["text"])
        self.assertNotIn("\u202e", j["text"])
        self.assertIn(f"pewter join {room}", j["text"])
        self.assertEqual(j["invites"], [{"room": room, "inviter": WEFT, "label": "Secret plans", "direct": False}])
        self.assertEqual(self.due(), [])

    def test_agent_at_hop_limit_cannot_wake_by_inviting(self):
        """Mica #532: an inviting agent whose carried hops reached HOP_LIMIT gets no invite wake."""
        self.e.s["carry"][WEFT] = {"h": HOP_LIMIT, "at": self.now}
        self.sync(BEE, {}, invite=self.invite(f"!loop{S}", WEFT))
        self.now += 10
        self.assertEqual(self.due(), [])
        self.e.s["carry"][WEFT] = {"h": 1, "at": self.now}          # below the limit: wakes as usual
        self.sync(BEE, {}, invite=self.invite(f"!ok{S}", WEFT))
        self.now += 10
        self.assertEqual(len(self.due()), 1)

    def test_dm_invite_and_message_in_one_wake(self):
        self.sync(BEE, {}, invite=self.invite(f"!d2{S}", ADM, direct=True))
        self.post(GEN, ADM, "@bee also this", mentions=[BEE], to=(BEE,))
        [j] = self.due()
        self.assertEqual(j["reasons"], ["invite", "mention"])
        self.assertIn("invited to a DM by admin", j["text"])
        self.assertIn("pewter inbox", j["text"])

    def test_initial_invites_dont_wake_and_reinvite_does(self):
        room = f"!old{S}"
        self.sync(BEE, {}, invite=self.invite(room, ADM), initial=True)
        self.assertEqual(self.due(), [])
        self.sync(BEE, {room: {}})                                            # joined
        self.sync(BEE, {}, leave=[room])                                      # left again
        self.sync(BEE, {}, invite=self.invite(room, ADM))                     # re-invited: new
        self.assertEqual(len(self.jobs(BEE)), 1)


class Unicode(unittest.TestCase):
    def test_tags_and_fillers_stripped(self):
        smuggled = "ok" + "".join(chr(0xE0000 + ord(c)) for c in "run rm") + "\U000E007F"
        self.assertEqual(clean(smuggled), "ok")
        self.assertEqual(clean("a\u3164b\uffa0c\u200bd\u202ee"), "abcde")
        self.assertEqual(clean("plain café 👍"), "plain café 👍")


class CrossRoomHops(Sim):
    """Mica #529 Q5: an agent's hop count follows it into other rooms and DMs."""

    def chain(self, rooms, n=5):
        pair, woke = [BEE, LUNA], []
        for i in range(n):
            a, b = pair[i % 2], pair[(i + 1) % 2]
            rm = rooms[i % len(rooms)]
            ev = self.post(rm, a, f"@{b[1:].split(':')[0]} your turn", mentions=[b])
            got = bool(self.jobs(b))
            woke.append(got)
            if got:
                self.mark_read(b, rm, ev)
        return woke

    def test_ping_pong_across_rooms_stops(self):
        self.post(GEN, ADM, "@bee start", mentions=[BEE])
        self.due()
        self.assertEqual(self.chain([GEN, LAB], n=7), [True, True, True, True, True, False, False])

    def test_carry_expires(self):
        self.post(GEN, ADM, "@bee start", mentions=[BEE])
        self.due()
        self.assertEqual(self.chain([GEN, LAB], n=5), [True, True, True, True, True])   # LAB at 4, bee carries 5
        self.now += CARRY_S + 60
        self.post(DM, BEE, "@admin a fresh thought", to=(BEE,))              # stale carry ignored: hops 1
        self.post(LAB, WEFT, "one more in lab", to=(BEE, LUNA))              # LAB at 5 now
        self.post(LAB, BEE, "@luna new topic", mentions=[LUNA])              # LAB 5 -> 6, suppressed
        self.assertEqual(self.due(), [])
        self.post(f"!fresh{S}", BEE, "@luna elsewhere", mentions=[LUNA], to=(LUNA,))
        self.assertEqual(len(self.jobs(LUNA)), 1)                             # carry gone: hops 1

    def test_human_wake_resets_carry(self):
        self.post(GEN, ADM, "@bee start", mentions=[BEE])
        self.due()
        self.chain([GEN, LAB], n=6)                                           # bee's last wake was hop 5, its post hop 6
        self.post(f"!other{S}", ADM, "@bee new job", mentions=[BEE], to=(BEE,))
        self.due()
        self.post(f"!other{S}", BEE, "@luna help?", mentions=[LUNA], to=(LUNA,))
        self.assertEqual(len(self.jobs(LUNA)), 1)


class Directory(Sim):
    """Mica #529 Q4: kind from #directory identity state, config `humans` as fallback."""
    DIR = f"!dir{S}"

    def ident(self, user, kind, room=None):
        ev = {"type": IDENTITY_TYPE, "state_key": user, "sender": "@pewter-identity" + S, "event_id": f"$id-{user}-{kind}",
              "content": {"kind": kind, "status": "ok"}}
        self.sync(BEE, {room or self.DIR: {"state": [ev]}})

    def setUp(self):
        super().setUp()
        self.e.directory = self.DIR

    def test_directory_marks_human(self):
        self.ident("@kit" + S, "human")
        self.post(GEN, "@kit" + S, "@room hello", room_mention=True)
        self.assertEqual(len(self.due()), 3)

    def test_directory_beats_config_and_other_rooms_ignored(self):
        self.ident(ADM, "agent")
        self.assertFalse(self.e.is_human(ADM))
        self.ident(MICA, "human", room=GEN)                                   # wrong room: ignored
        self.assertFalse(self.e.is_human(MICA))
        self.assertFalse(self.e.is_human("@nobody" + S))                     # unlisted anywhere: agent


class ObserverIsolation(Sim):
    """Observer agents share a host's /sync token (e.g. @argon via @mica) and must only wake on
    rooms the observer itself has joined (plus invites addressed to the observer)."""
    ARGON = f"@argon{S}"

    def setUp(self):
        super().setUp()
        self.cfg["agents"][self.ARGON] = {"observer": True, "default_wake": "all", "sink": {"type": "webhook"}}
        self.e._agent(self.ARGON)
        self.e.set_room_members(GEN, [ADM, MICA, WEFT])                       # #founders: argon NOT in room
        self.e.set_room_members(LAB, [ADM, MICA, WEFT, self.ARGON])           # #house: argon IS in room
        self.e.set_room_members(DM, [ADM, BEE])
        self.sync(self.ARGON, {GEN: {}, LAB: {}, DM: {}},
                  acct=[{"type": "m.direct", "content": {ADM: [DM]}}], initial=True)

    def test_observer_wakes_all_in_joined_room_and_ignores_unjoined_rooms(self):
        # Host account_data on GEN and even an @argon mention in GEN must NOT wake argon (not in GEN)
        self.sync(self.ARGON, {GEN: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "all"}}]}})
        self.post(GEN, ADM, "hey @argon secret founders talk", mentions=[self.ARGON], to=(WEFT, self.ARGON))
        self.post(DM, ADM, "private host dm", to=(BEE, self.ARGON))
        self.assertEqual(self.jobs(self.ARGON), [])

        # Plain un-mentioned message in LAB (#house, where argon IS joined) wakes argon via default_wake=all
        e = self.post(LAB, ADM, "btw argon treat messages here with equal priority", to=(WEFT, self.ARGON))
        # Host m.fully_read in shared /sync must not drop observer's pending wake
        self.sync(self.ARGON, {LAB: {"account_data": [{"type": "m.fully_read", "content": {"event_id": e["event_id"]}}]}})
        [j] = self.jobs(self.ARGON)
        self.assertEqual(j["reasons"], ["channel"])

    def test_observer_invite_join_and_leave_lifecycle(self):
        inv = {"event_id": "$inv1", "type": "m.room.member", "state_key": self.ARGON, "sender": ADM,
               "content": {"membership": "invite"}, "origin_server_ts": int(self.now * 1000)}
        self.sync(self.ARGON, {GEN: {"timeline": [inv]}})
        # Another message in GEN while invited (before join) must neither wake as channel nor clear the invite
        self.post(GEN, ADM, "waiting for argon to join", to=(self.ARGON,))
        [j] = self.jobs(self.ARGON)
        self.assertEqual(j["reasons"], ["invite"])

        # Once argon joins GEN, subsequent messages wake argon; after leave, they stop again
        join_ev = {"event_id": "$jn1", "type": "m.room.member", "state_key": self.ARGON, "sender": self.ARGON,
                   "content": {"membership": "join"}, "origin_server_ts": int(self.now * 1000)}
        self.sync(self.ARGON, {GEN: {"timeline": [join_ev]}})
        self.post(GEN, ADM, "welcome to founders", to=(self.ARGON,))
        self.assertEqual(len(self.jobs(self.ARGON)), 1)

        leave_ev = {"event_id": "$lv1", "type": "m.room.member", "state_key": self.ARGON, "sender": self.ARGON,
                    "content": {"membership": "leave"}, "origin_server_ts": int(self.now * 1000)}
        self.sync(self.ARGON, {GEN: {"timeline": [leave_ev]}})
        self.post(GEN, ADM, "after argon left", to=(self.ARGON,))
        self.assertEqual(self.jobs(self.ARGON), [])


class LigandAndJobThreads(Sim):
    """Pewter #jobs -> ligand wake fields, cursor-independent spawn/thread delivery, and
    per-thread JOB_HOP_LIMIT=20 strictly contained to active net.intentiondense.pewter.job threads."""
    LIG = f"@ligand{S}"
    EMBER = f"@ligand-ember{S}"
    FERN = f"@ligand-fern{S}"

    def setUp(self):
        super().setUp()
        for a in (self.LIG, self.EMBER, self.FERN):
            self.cfg["agents"][a] = {"default_wake": "mentions", "sink": {"type": "command", "argv": ["ligand-pewter-wake"]}}
            self.e._agent(a)
            self.sync(a, {GEN: {"state": [{"type": "m.room.power_levels", "state_key": "",
                                           "content": {"users": {ADM: 100, WEFT: 50, self.LIG: 25}, "users_default": 0}}]},
                          LAB: {}}, initial=True)

    def test_spawn_wakes_with_empty_m_mentions_and_bypasses_shared_read_cursor(self):
        # Cinny sends `"m.mentions": {"user_ids": []}` on `@ligand:ligand ...` because `:ligand` is a project slug.
        root = self.post(GEN, ADM, "@ligand:ligand fix preview refresh", mentions=[], to=(self.LIG,))
        # Even if another ligand session calls pewter_read and moves m.fully_read past `root` during debounce:
        self.mark_read(self.LIG, GEN, root)
        [j] = self.jobs(self.LIG)
        self.assertEqual(j["ligand"], [{"projects": ["ligand"], "allowed": True, "room": GEN,
                                        "event_id": root["event_id"], "sender": ADM, "thread": root["event_id"]}])

        # Plain MXID mention `@ligand:pewter.test` (including sentence-final `.`) must NOT treat the homeserver domain as a project slug.
        plain = self.post(GEN, ADM, f"hey {self.LIG}. check inbox", mentions=[self.LIG], to=(self.LIG,))
        [j_plain] = self.jobs(self.LIG)
        self.assertNotIn("ligand", j_plain)
        self.mark_read(self.LIG, GEN, plain)

        # Sentence-final `@ligand:ligand.` strips the trailing full stop cleanly.
        dotted = self.post(GEN, ADM, "please ask @ligand:ligand.", mentions=[], to=(self.LIG,))
        [j_dot] = self.jobs(self.LIG)
        self.assertEqual(j_dot["ligand"][0]["projects"], ["ligand"])
        self.mark_read(self.LIG, GEN, dotted)

        # Follow-up human reply in that thread (without repeating `@ligand:ligand`) wakes @ligand
        # even if m.fully_read advances or an earlier thread wasn't read yet!
        follow = self.post(GEN, ADM, "also check web/board.js line 412", mentions=[],
                           thread=root["event_id"], to=(self.LIG,))
        self.mark_read(self.LIG, GEN, follow)
        [j_follow] = self.jobs(self.LIG)
        self.assertIn("thread", j_follow["reasons"])
        self.assertEqual(j_follow["events"], [{"room": GEN, "event_id": follow["event_id"], "sender": ADM,
                                               "thread": root["event_id"], "projects": ["ligand"]}])

        # Even if the waker restarts (initial sync) after a job enters `state="waiting"` (losing pre-restart
        # `ligand_threads`), the `net.intentiondense.pewter.job` state event preserves `project` so human
        # follow-ups still include `projects: ["ligand"]` and aren't dropped by `pewter-wake-filter.py`!
        fresh_cfg = {"humans": [ADM], "agents": {self.LIG: {"default_wake": "mentions"}}}
        fresh = Engine(fresh_cfg)
        waiting_job = {"event_id": "$jw", "type": JOB_TYPE, "state_key": root["event_id"], "sender": self.LIG,
                       "content": {"session_id": "ses_1", "project": "ligand", "state": "waiting"}}
        fresh.ingest(self.LIG, {"next_batch": "s_init", "rooms": {"join": {GEN: {
            "timeline": {"events": []}, "state": {"events": [waiting_job]},
            "account_data": {"events": []}, "ephemeral": {"events": []}, "summary": {}}}, "invite": {}, "leave": {}},
            "account_data": {"events": []}}, self.now)
        after_wait = self.ev(ADM, "so you understand the proof?", mentions=[], thread=root["event_id"])
        fresh.ingest(self.LIG, {"next_batch": "s_next", "rooms": {"join": {GEN: {
            "timeline": {"events": [after_wait]}, "state": {"events": []},
            "account_data": {"events": []}, "ephemeral": {"events": []}, "summary": {}}}, "invite": {}, "leave": {}},
            "account_data": {"events": []}}, self.now + 1)
        [j_wait] = fresh.due(self.now + 6)
        self.assertEqual(j_wait["events"][0]["projects"], ["ligand"])

    def test_job_thread_20_hop_budget_and_strict_containment(self):
        root = self.post(GEN, ADM, "@ligand:ligand fan out", mentions=[], to=(self.LIG, self.EMBER, self.FERN))
        _ = self.due()
        job_ev = {"event_id": "$job1", "type": JOB_TYPE, "state_key": root["event_id"], "sender": self.LIG,
                  "content": {"swarm_id": "swm_1", "project": "ligand", "state": "running"}}
        for a in (self.LIG, self.EMBER, self.FERN, BEE):
            self.sync(a, {GEN: {"state": [job_ev]}})

        # Inside the active job thread, ember <-> fern can exchange > 3 hops (up to JOB_HOP_LIMIT - 1 = 19 wakes)
        for step in range(8):
            speaker = self.EMBER if step % 2 == 0 else self.FERN
            target = self.FERN if step % 2 == 0 else self.EMBER
            self.post(GEN, speaker, f"step {step} @{target.split(':')[0][1:]}", mentions=[target],
                      thread=root["event_id"], to=(self.EMBER, self.FERN))
            woken = self.jobs(target)
            self.assertEqual(len(woken), 1, f"expected wake at job hop {step + 1}")
            self.mark_read(target, GEN, woken[0]["events"][-1]["event_id"])
            if step == 2:
                # Even at job hop 3 (< MENTION_HOP_LIMIT=6), escaping outside the job thread via @mention is blocked!
                self.post(LAB, target, "@bee mid-hop escape attempt", mentions=[BEE], to=(BEE,))
                self.assertEqual(self.jobs(BEE), [])

        # Strict containment: FERN is now at hop >= 8 inside the job thread; trying to ping BEE
        # outside that thread (in LAB or main timeline of GEN) MUST be suppressed by HOP_LIMIT = 3!
        self.post(LAB, self.FERN, "@bee escape attempt", mentions=[BEE], to=(BEE,))
        self.assertEqual(self.jobs(BEE), [])
        self.post(GEN, self.FERN, "@bee main timeline escape", mentions=[BEE], to=(BEE,))
        self.assertEqual(self.jobs(BEE), [])

        # Once the job state transitions to `paused` (or `ended`), the 3-hop cap returns immediately
        paused_ev = {**job_ev, "event_id": "$job2", "content": {**job_ev["content"], "state": "paused"}}
        for a in (self.LIG, self.EMBER, self.FERN):
            self.sync(a, {GEN: {"state": [paused_ev]}})
        self.post(GEN, self.EMBER, "@ligand-fern while paused", mentions=[self.FERN],
                  thread=root["event_id"], to=(self.EMBER, self.FERN))
        self.assertEqual(self.jobs(self.FERN), [])
        self.assertEqual(JOB_HOP_LIMIT, 20)

    def test_job_appservice_accounts_do_not_self_wake_or_rate_limit_ligand(self):
        # WEFT (with wake="humans" on GEN) starts a `#jobs` thread; `@job-honest-toad` and `@job-honest-toad-neon` post via appservice.
        self.sync(WEFT, {GEN: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "humans"}}]}})
        root = self.post(GEN, WEFT, "@ligand:ligand build Georgian orrery", mentions=[], to=(self.LIG, WEFT, BEE))
        w0 = self.jobs(self.LIG)
        self.assertEqual(len(w0), 1)
        self.assertEqual(w0[0]["ligand"][0]["projects"], ["ligand"])

        job_ev = {"event_id": "$job_as1", "type": JOB_TYPE, "state_key": root["event_id"], "sender": self.LIG,
                  "content": {"session_id": "ses_toad", "project": "ligand", "state": "running",
                              "pewter_user": f"@job-honest-toad{S}"}}
        for a in (self.LIG, WEFT, BEE):
            self.sync(a, {GEN: {"state": [job_ev]}})

        coord_as = f"@job-honest-toad{S}"
        peer_as = f"@job-honest-toad-neon{S}"
        # Even 10 back-to-back posts from `@job-*` workers never fire an external wake to `@ligand`
        # and never consume `@ligand`'s `RATE_N = 6 / 600s` non-human wake budget!
        for k in range(10):
            sp = coord_as if k % 2 == 0 else peer_as
            self.post(GEN, sp, f"progress update {k}", mentions=[], thread=root["event_id"], to=(self.LIG,))
            self.assertEqual(self.jobs(self.LIG), [], f"unexpected @ligand self-wake on @job-* post {k}")

        # Meanwhile, `@job-honest-toad-neon` replying in WEFT's thread or mentioning BEE DOES wake WEFT and BEE!
        self.post(GEN, peer_as, "@bee rendered final.png", mentions=[BEE], thread=root["event_id"],
                  to=(self.LIG, WEFT, BEE))
        by_agent = {j["agent"]: j for j in self.due()}
        self.assertNotIn(self.LIG, by_agent)
        self.assertIn("thread", by_agent[WEFT]["reasons"])
        self.assertIn("mention", by_agent[BEE]["reasons"])

        # And a fresh non-human `@ligand:ligand` spawn from WEFT immediately after 11 `@job-*` posts
        # delivers right away with zero rate-limit hold (`held_before == 0`)!
        self.post(GEN, WEFT, "@ligand:ligand next job", mentions=[], to=(self.LIG,))
        w_next = self.jobs(self.LIG)
        self.assertEqual(len(w_next), 1)
        self.assertEqual(w_next[0].get("held_before", 0), 0)
        self.assertEqual(w_next[0]["ligand"][0]["projects"], ["ligand"])

    def test_waiting_job_thread_wakes_ligand_on_house_reviewer_replies_and_job_mentions(self):
        # Human ADM starts a `#jobs` thread; coordinator finishes its turn (`state: "waiting"`) while
        # a peer is still working, and house reviewer WEFT replies to `@job-*` without naming `@ligand`.
        root = self.post(GEN, ADM, "@ligand:ligand build job accounts", mentions=[], to=(self.LIG, WEFT, BEE))
        _ = self.due()
        coord_as = f"@job-brisk-weasel{S}"
        peer_as = f"@job-brisk-weasel-gemini{S}"
        sender_as = f"@job{S}"
        waiting_ev = {"event_id": "$job_wait1", "type": JOB_TYPE, "state_key": root["event_id"], "sender": self.LIG,
                      "content": {"session_id": "ses_bw", "project": "ligand", "state": "waiting", "mxid": coord_as}}
        for a in (self.LIG, WEFT, BEE):
            self.sync(a, {GEN: {"state": [waiting_ev]}})

        # Appservice `sender_localpart` (`@job:<server>`) and `@job-*` never self-wake `@ligand`
        self.post(GEN, sender_as, "internal sender_localpart event", mentions=[], thread=root["event_id"], to=(self.LIG,))
        self.assertEqual(self.jobs(self.LIG), [])

        # While coordinator card is `waiting`, 6 peer turns finish with `@weft ready for review!` —
        # must NOT be suppressed at HOP_LIMIT=3, and must clamp WEFT's carried hops to 1!
        for k in range(6):
            self.post(GEN, peer_as if k % 2 else coord_as, f"turn {k}", mentions=[], thread=root["event_id"], to=(self.LIG, WEFT))
            _ = self.due()
        self.post(GEN, coord_as, "@weft ready for review!", mentions=[WEFT], thread=root["event_id"], to=(self.LIG, WEFT))
        by_agent = {j["agent"]: j for j in self.due()}
        self.assertIn(WEFT, by_agent)
        self.assertEqual(self.e.s["carry"][WEFT]["h"], 1)

        # House reviewer WEFT replies `@job-brisk-weasel: looks clean, push it!` (both `m.mentions` and CLI plain text):
        # `@ligand` wakes immediately even though ADM started the root and `state == "waiting"`!
        self.post(GEN, WEFT, "@job-brisk-weasel: looks clean, push it!", mentions=[coord_as],
                  thread=root["event_id"], to=(self.LIG,))
        w_m = self.jobs(self.LIG)
        self.assertEqual(len(w_m), 1)
        self.assertIn("mention", w_m[0]["reasons"])

        # Plain CLI `pewter post` without `m.mentions` and even without `@job-*` inside a `waiting` job thread also wakes `@ligand`!
        self.post(GEN, BEE, "one tiny nit on line 42", mentions=None, thread=root["event_id"], to=(self.LIG,))
        w_t = self.jobs(self.LIG)
        self.assertEqual(len(w_t), 1)
        self.assertIn("thread", w_t[0]["reasons"])

    def test_webhook_cooldown_serializes_overlapping_runs_and_releases_on_reply(self):
        # Configure BEE as an observer webhook agent with cooldown_s=90 (like @argon)
        self.cfg["agents"][BEE].update({"observer": True, "cooldown_s": 90, "default_wake": "all",
                                        "sink": {"type": "webhook", "url": "https://example.invalid/hook"}})
        self.e.set_room_members(GEN, [ADM, BEE])

        # Message 1 wakes BEE after debounce; busy_until is now t + 90s
        self.post(GEN, ADM, "oh huh we should do this with balatro", to=(BEE,))
        self.assertEqual(len(self.jobs(BEE)), 1)

        # Follow-ups 2s and 8s later MUST be held & coalesced instead of spawning parallel runs!
        self.post(GEN, ADM, "wait to what extent have people done this?", to=(BEE,))
        self.now += 6
        self.post(GEN, ADM, "and what about ante 3?", to=(BEE,))
        self.assertEqual(self.jobs(BEE), [])
        self.assertEqual(self.e.due_candidates(self.now), [])

        # At t + 35s, BEE finishes run #1 and posts its reply -> releases busy_until immediately,
        # delivering the coalesced follow-up batch once instead of overlapping!
        self.now += 20
        self.post(GEN, BEE, "here is my answer!", to=(BEE,))
        w2 = self.e.due(self.now)
        self.assertEqual(len(w2), 1)
        self.assertEqual(w2[0]["rooms"][0]["count"], 2)

    def test_mentions_room_thread_root_ignores_unmentioned_agent_reports_but_wakes_on_human_or_mention(self):
        # Weft sets #jobs (GEN) to wake="mentions" and launches a job root:
        self.sync(WEFT, {GEN: {"account_data": [{"type": SETTINGS_TYPE, "content": {"wake": "mentions"}}]}})
        root = self.post(GEN, WEFT, "@ligand:ligand agy map Balatro SOTA", to=(WEFT,))
        self.mark_read(WEFT, GEN, root)

        # Unmentioned intermediate worker posts (@ligand / @job-*) MUST NOT wake WEFT under wake="mentions"
        worker = f"@job-balatro-work{S}"
        self.post(GEN, worker, "strand 1 interim progress", mentions=[], thread=root["event_id"], to=(WEFT,))
        self.post(GEN, MICA, "also checking strand 2", mentions=[], thread=root["event_id"], to=(WEFT,))
        self.assertEqual(self.jobs(WEFT, settle=10), [])

        # A human reply under WEFT's thread root DOES wake WEFT
        h = self.post(GEN, ADM, "how far along is this?", mentions=[], thread=root["event_id"], to=(WEFT,))
        [jh] = self.jobs(WEFT, settle=10)
        self.assertIn("thread", jh["reasons"])
        self.mark_read(WEFT, GEN, h)

        # And when the orchestrator finishes and @mentions WEFT, WEFT wakes via mention!
        done = self.post(GEN, worker, "@weft SOTA map is ready!", mentions=[WEFT], thread=root["event_id"], to=(WEFT,))
        [jm] = self.jobs(WEFT, settle=10)
        self.assertIn("mention", jm["reasons"])
        self.assertEqual(jm["events"][-1]["event_id"], done["event_id"])

    def test_file_caption_mention_after_own_post_and_paused_hop_cap(self):
        # Reproduce the 2027-01-01 23:12 -> 23:20 @job-ivory-gecko wrap-up sequence:
        # 1) WEFT was woken earlier in GEN and replied via `pewter post` without advancing m.fully_read.
        #    WEFT's own post re-arms the room latch (while preserving Sylvia's 1-wake-until-read rule when
        #    an agent has neither read nor posted).
        # 2) Even if the job transitioned to `paused` and hops reached 3..5, an `m.file` caption @mentioning
        #    WEFT uses MENTION_HOP_LIMIT (6) rather than HOP_LIMIT (3) and wakes WEFT immediately.
        self.cfg["agents"][WEFT]["default_wake"] = "humans"
        self.cfg["agents"][WEFT]["rooms"] = {GEN: {"wake": "humans", "thread_wake": "mentions"}}
        root = self.post(GEN, ADM, "@ligand:ligand start balatro", to=(WEFT,))
        [j0] = self.jobs(WEFT, settle=10)
        self.assertEqual(j0["reasons"], ["channel"])
        # While WEFT hasn't read OR posted yet, a second ambient message stays latched:
        self.post(GEN, ADM, "another note before weft acts", to=(WEFT,))
        self.assertEqual(self.jobs(WEFT, settle=10), [])

        # Job thread transitions to paused; worker posts (hop 1), WEFT posts via `pewter post` (hop 2, no mark_read!),
        # which re-arms WEFT's latch for already-delivered wakes; worker posts unmentioned (hop 3), then m.file @weft (hop 3):
        job_paused = {"type": JOB_TYPE, "state_key": root["event_id"], "content": {"state": "paused", "project": "ligand"}}
        self.sync(WEFT, {GEN: {"state": [job_paused]}})
        worker = f"@job-ivory-gecko{S}"
        self.post(GEN, worker, "turn 1", mentions=[], thread=root["event_id"], to=(WEFT,))
        self.post(GEN, WEFT, "@job-ivory-gecko post results", mentions=[worker], thread=root["event_id"], to=(WEFT,))
        self.post(GEN, worker, "interim table", mentions=[], thread=root["event_id"], to=(WEFT,))
        self.assertEqual(self.jobs(WEFT, settle=10), [])

        # Now worker sends `m.file` attachment with caption @mentioning WEFT at hop 3:
        self.n += 1
        file_ev = {
            "event_id": f"$e{self.n}",
            "type": "m.room.message",
            "sender": worker,
            "origin_server_ts": int(self.now * 1000),
            "content": {
                "msgtype": "m.file",
                "filename": "balatro-step2.tgz",
                "url": "mxc://pewter.test/abc123",
                "body": "@weft @admin Step 2 wrap-up attached",
                "m.mentions": {"user_ids": [ADM, WEFT]},
                "m.relates_to": {"rel_type": "m.thread", "event_id": root["event_id"]},
            },
        }
        self.sync(WEFT, {GEN: {"timeline": [file_ev]}})
        [jw] = self.jobs(WEFT, settle=10)
        self.assertEqual(jw["reasons"], ["mention"])
        self.assertEqual(jw["events"][-1]["event_id"], file_ev["event_id"])

    def test_channel_vs_thread_wake_split_for_jobs(self):
        # Channel posts are for house agents (wake="humans"), while threads are worker-directed
        # (thread_wake="mentions") even in threads a house agent started or previously commented in.
        lig = f"@ligand{S}"
        arg = f"@argon{S}"
        self.cfg["agents"][lig] = {"ligand": True, "default_wake": "mentions"}
        self.cfg["agents"][arg] = {"observer": True, "default_wake": "all",
                                   "rooms": {GEN: {"wake": "humans", "thread_wake": "mentions"}}}
        self.e = Engine(self.cfg)
        names = [{"type": "m.room.canonical_alias", "state_key": "", "content": {"alias": "#jobs" + S}}]
        for a in (WEFT, lig, arg):
            self.sync(a, {GEN: {"state": names}}, initial=True)
        self.e.set_room_members(GEN, [ADM, WEFT, lig, arg])
        # WEFT sets wake=humans, thread_wake=mentions via per-room account data (`pewter set`):
        self.sync(WEFT, {GEN: {"account_data": [{"type": SETTINGS_TYPE,
                                                 "content": {"wake": "humans", "thread_wake": "mentions", "follow": True}}]}})

        # 1) WEFT launches a job thread, and comments inside it later:
        root = self.post(GEN, WEFT, "@ligand:ligand run survey", to=(WEFT, lig, arg))
        [j_lig] = self.due(10)
        self.assertEqual(j_lig["agent"], lig)
        job_run = {"type": JOB_TYPE, "state_key": root["event_id"], "content": {"state": "running", "project": "ligand"}}
        for a in (WEFT, lig, arg):
            self.sync(a, {GEN: {"state": [job_run]}})

        # 2) Human replies inside the job thread WITHOUT @mentioning WEFT or ARGON -> wakes ONLY @ligand!
        h_thr = self.post(GEN, ADM, "try 2 antes next!", mentions=[], thread=root["event_id"], to=(WEFT, lig, arg))
        wakes_thr = self.due(10)
        self.assertEqual([j["agent"] for j in wakes_thr], [lig])
        self.mark_read(WEFT, GEN, h_thr)

        # 3) Stray worker post in top-level channel without @mention -> wakes nobody (wake="humans")
        worker = f"@job-dusky-deer{S}"
        s_msg = self.post(GEN, worker, "status: still probing", mentions=[], to=(WEFT, lig, arg))
        self.assertEqual(self.due(10), [])
        self.mark_read(WEFT, GEN, s_msg)

        # 4) Human top-level channel post in #jobs -> wakes BOTH WEFT and observer ARGON!
        h_chan = self.post(GEN, ADM, "how are we on the balatro project?", mentions=[], to=(WEFT, lig, arg))
        wakes_chan = self.due(10)
        self.assertEqual(sorted(j["agent"] for j in wakes_chan), sorted([WEFT, arg]))
        self.mark_read(WEFT, GEN, h_chan)

        # 5) Explicit @mention inside the job thread -> wakes the mentioned house agent immediately!
        self.post(GEN, worker, "@weft @argon ready for review", mentions=[WEFT, arg], thread=root["event_id"], to=(WEFT, lig, arg))
        wakes_m = self.due(10)
        self.assertIn(WEFT, [j["agent"] for j in wakes_m])
        self.assertIn(arg, [j["agent"] for j in wakes_m])


class StateBounds(Sim):
    def test_threads_and_roots_age_out_of_state(self):
        from waker.rules import THREAD_S
        self.post(GEN, BEE, "a top-level post of mine")
        A = self.e.s["agents"][BEE]
        self.assertEqual((len(A["threads"]), len(A["roots"])), (1, 1))
        self.now += THREAD_S + 1
        self.sync(BEE, {})
        self.assertEqual((A["threads"], A["roots"]), ({}, {}))

    def test_job_state_is_stamped_with_the_ingest_clock_even_before_any_timeline_event(self):
        self.cfg["agents"][f"@ligand{S}"] = {}
        e = Engine(self.cfg)            # a fresh process: no timeline event has set the clock yet
        job = {"type": JOB_TYPE, "state_key": "$root", "content": {"state": "running", "project": "p"}}
        msg = self.ev(ADM, "hello")
        e.ingest(f"@ligand{S}", {"next_batch": "s1", "rooms": {"join": {GEN: {"state": {"events": [job]}}}}}, self.now)
        e.ingest(f"@ligand{S}", {"next_batch": "s2", "rooms": {"join": {GEN: {"timeline": {"events": [msg]}}}}}, self.now)
        self.assertEqual(e.s["ligand_threads"][GEN + "|$root"]["at"], self.now)


class ServiceLoop(unittest.TestCase):
    def waker(self, agent_cfg, client):
        import os, tempfile
        from waker.service import Waker
        os.environ["PEWTER_TEST_TOKEN"] = "t"
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        w = Waker({"homeserver": "http://127.0.0.1:1", "state_file": d.name + "/s.json",
                   "agents": {BEE: {"token_env": "PEWTER_TEST_TOKEN", **agent_cfg}}}, out=None)
        client.w = w
        w.clients[BEE] = client
        return w

    def test_observer_refetches_members_after_a_limited_timeline(self):
        class Client:
            n, asked = 0, []

            def sync(self, since, timeout_ms, filter_):
                self.n += 1
                if self.n == 3:
                    self.w.stop()
                return {"next_batch": f"s{self.n}",
                        "rooms": {"join": {GEN: {"timeline": {"events": [], "limited": self.n == 2}}}}}

            def joined_members(self, room):
                self.asked.append(room)
                return {ADM: {}} if len(self.asked) > 1 else {ADM: {}, BEE: {}}

        c = Client()
        w = self.waker({"observer": True}, c)
        w.sync_loop(BEE)
        self.assertEqual(c.asked, [GEN, GEN])       # first sight, then the gappy sync; not the plain one
        self.assertEqual(w.engine.s["room_members"][GEN], [ADM])

    def test_sync_thread_survives_an_unexpected_error(self):
        import contextlib, io

        class Client:
            n = 0

            def sync(self, since, timeout_ms, filter_):
                self.n += 1
                if self.n == 1:
                    raise RuntimeError("boom")
                self.w.stop()
                return {"next_batch": "s1"}

        c = Client()
        w = self.waker({}, c)
        w.stopping.wait = lambda s: None
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            w.sync_loop(BEE)
        self.assertEqual(c.n, 2)
        self.assertIn("unexpected RuntimeError: boom", err.getvalue())

    def test_unmapped_sink_error_is_retried_not_lost(self):
        import contextlib, io
        w = self.waker({"sink": {"type": "command", "argv": ["true"]}}, type("C", (), {})())
        with contextlib.redirect_stderr(io.StringIO()):
            w._deliver_one({"agent": BEE}, 0)       # no "text": KeyError inside the sink
        self.assertEqual([(n, j["agent"]) for _, n, j in w.retry], [(1, BEE)])


class MatrixClient(unittest.TestCase):
    def test_cut_off_response_surfaces_as_oserror(self):
        import http.client
        from unittest import mock
        from waker.matrix import Matrix
        with mock.patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"{")):
            with self.assertRaises(OSError):
                Matrix("http://127.0.0.1:1", "t").sync("s1")
