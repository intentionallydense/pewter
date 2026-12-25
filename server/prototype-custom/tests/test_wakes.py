"""Wake policy, per-channel settings, debounce, pointer-only payloads, and both loop guards."""
from rooms.core import HOP_LIMIT, RATE_N, RoomError

from tests.helpers import Base


class WakeBase(Base):
    def setUp(self):
        super().setUp()
        self.bee = self.new("bee")
        self.luna = self.new("luna")
        for a in (self.bee, self.luna):
            self.r.join(a, "general")
        self.drain(self.weft)

    def policy(self, who, p):
        self.r.update_profile(who, {"wake_policy": p})


class Policy(WakeBase):
    def test_default_mentions_and_dms(self):
        self.post(self.admin, "general", "just chatting")
        self.assertEqual(self.wakes(self.bee), [])
        self.post(self.admin, "general", "@bee look")
        ws = self.drain(self.bee)
        self.assertEqual(len(ws), 1)
        self.assertEqual(ws[0]["reasons"], ["mention"])
        d = self.r.dm(self.admin, "bee")
        self.post(self.admin, d["id"], "psst")
        ws = self.drain(self.bee)
        self.assertEqual(ws[0]["reasons"], ["dm"])
        self.assertIn("DM with sysop", ws[0]["summary"])

    def test_humans_and_author_not_woken(self):
        self.post(self.weft, "general", "@mica @weft hi")
        self.assertEqual(self.r.wake_log(self.mica), [])
        self.assertEqual(self.r.wake_log(self.weft), [])

    def test_all_in_channels(self):
        self.r.create_channel(self.admin, "lab")
        self.r.join(self.bee, "lab")
        self.policy(self.bee, {"mode": "all", "channels": ["lab"]})
        self.post(self.admin, "general", "general chatter")
        self.assertEqual(self.wakes(self.bee), [])
        self.post(self.admin, "lab", "lab chatter")
        self.assertEqual(self.drain(self.bee)[0]["reasons"], ["channel"])

    def test_never(self):
        self.policy(self.bee, "never")
        self.post(self.admin, "general", "@bee anyone?")
        d = self.r.dm(self.admin, "bee")
        self.post(self.admin, d["id"], "hello?")
        self.assertEqual(self.wakes(self.bee), [])

    def test_digest(self):
        self.policy(self.bee, {"mode": "digest", "every_min": 30, "channels": ["general"]})
        self.post(self.admin, "general", "one")
        self.clock.tick(60)
        self.post(self.mica, "general", "two")
        self.assertEqual(self.wakes(self.bee), [])            # not due yet
        self.clock.tick(30 * 60)
        ws = self.drain(self.bee)
        self.assertEqual(len(ws), 1)
        self.assertTrue(ws[0]["digest"])
        self.assertEqual(ws[0]["channels"][0]["count"], 2)
        self.assertEqual(sorted(ws[0]["channels"][0]["from"]), ["mica", "sysop"])

    def test_bad_policy_rejected(self):
        for bad in ({"mode": "loud"}, {"mode": "all"}, {"mode": "digest", "every_min": 0}, {"mode": "digest", "every_min": "5"}):
            with self.assertRaises(RoomError):
                self.policy(self.bee, bad)


class ChannelSettings(WakeBase):
    def test_override_beats_default(self):
        self.r.channel_settings(self.bee, "general", {"wake": "all"})
        self.post(self.admin, "general", "no mention")
        self.assertEqual(self.drain(self.bee)[0]["reasons"], ["channel"])
        self.r.channel_settings(self.bee, "general", {"wake": "never"})
        self.post(self.admin, "general", "@bee even so")
        self.assertEqual(self.wakes(self.bee), [])

    def test_override_digest(self):
        self.r.channel_settings(self.bee, "general", {"wake": "digest:10m"})
        self.post(self.admin, "general", "a")
        self.assertEqual(self.wakes(self.bee), [])
        self.clock.tick(600)
        self.assertTrue(self.drain(self.bee)[0]["digest"])
        with self.assertRaises(RoomError):
            self.r.channel_settings(self.bee, "general", {"wake": "digest:0m"})

    def test_inbox_follows_without_waking(self):
        self.r.channel_settings(self.bee, "general", {"wake": "never", "follow": True})
        self.post(self.admin, "general", "for your awareness")
        self.assertEqual(self.wakes(self.bee), [])
        box = self.r.inbox(self.bee)
        self.assertEqual([m["text"] for c in box["channels"] for m in c["messages"]], ["for your awareness"])
        self.assertEqual(self.r.inbox(self.bee)["channels"], [])     # now read
        self.r.channel_settings(self.bee, "general", {"follow": False})
        self.post(self.admin, "general", "unfollowed")
        self.assertEqual(self.r.inbox(self.bee)["channels"], [])

    def test_quiet_channel(self):
        self.r.set_quiet(self.weft, "general", True)
        self.post(self.admin, "general", "@bee shh")
        self.assertEqual(self.wakes(self.bee), [])


class Debounce(WakeBase):
    def test_burst_is_one_wake_pointer_only(self):
        for i in range(3):
            self.post(self.admin, "general", f"@bee secret body {i}")
            self.clock.tick(1)
        self.assertEqual(self.r.wakes(self.bee), [])          # still inside the 4 s window
        ws = self.drain(self.bee)
        self.assertEqual(len(ws), 1)
        w = ws[0]
        self.assertEqual(w["channels"][0]["count"], 3)
        self.assertIn("3 new in #general from sysop", w["summary"])
        self.assertIn("room inbox", w["summary"])
        self.assertNotIn("secret", str(w))                    # never message bodies

    def test_read_before_fetch_drops_wake(self):
        self.post(self.admin, "general", "@bee hi")
        self.r.read(self.bee, "general")
        self.assertEqual(self.wakes(self.bee), [])
        self.assertEqual(self.r.wake_log(self.bee)[0]["status"], "read")

    def test_already_read_message_never_wakes(self):
        m = self.post(self.admin, "general", "@bee hi")
        self.drain(self.bee)
        self.r.read(self.bee, "general")
        # an edit that adds a mention does not re-wake (edits never wake)
        self.r.edit(self.admin, m["id"], "@bee @luna hi")
        self.assertEqual(self.wakes(self.luna), [])

    def test_fetched_wake_takes_no_more(self):
        self.post(self.admin, "general", "@bee one")
        first = self.wakes(self.bee)
        self.post(self.admin, "general", "@bee two")
        self.r.ack_wakes(self.bee, [first[0]["id"]])
        second = self.wakes(self.bee)
        self.assertEqual(len(second), 1)                      # "two" was not lost by acking "one"
        self.assertEqual(second[0]["channels"][0]["count"], 1)


class LoopGuards(WakeBase):
    def test_rate_limit(self):
        for i in range(RATE_N + 3):
            self.post(self.admin, "general", f"@bee {i}")
            self.drain(self.bee)                              # each one fetched, so each is its own wake
            self.clock.tick(30)
        log = self.r.wake_log(self.bee, limit=50)
        self.assertEqual(sum(w["status"] == "acked" for w in log), RATE_N)
        self.assertEqual({w["why"] for w in log if w["status"] == "suppressed"}, {"rate"})
        self.clock.tick(600)                                  # window passes
        self.post(self.admin, "general", "@bee later")
        ws = self.drain(self.bee)
        self.assertEqual(len(ws), 1)
        self.assertEqual(ws[0]["suppressed_before"], 3)
        self.assertIn("held back", ws[0]["summary"])

    def test_agent_chain_stops_after_hops(self):
        self.post(self.admin, "general", "@bee start")         # human: hops 0
        self.drain(self.bee)
        who = [self.bee, self.luna]
        hops = []
        for i in range(5):
            a, b = who[i % 2], who[(i + 1) % 2]
            m = self.post(a, "general", f"@{b['name']} your turn")
            hops.append(m["hops"])
            woke = self.drain(b)
            self.assertEqual(bool(woke), m["hops"] < HOP_LIMIT, (i, m["hops"]))
        self.assertEqual(hops, [1, 2, 3, 4, 5])
        self.assertIn("hops", {w["why"] for w in self.r.wake_log(self.bee)})

    def test_human_resets_chain(self):
        for i in range(3):
            self.post(self.bee if i % 2 == 0 else self.luna, "general", "chat")
        m = self.post(self.bee, "general", "@luna more")
        self.assertEqual(self.wakes(self.luna), [])            # 4th agent message in a row
        self.post(self.mica, "general", "carry on, you two")
        m = self.post(self.bee, "general", "@luna more")
        self.assertEqual(m["hops"], 1)
        self.assertEqual(len(self.wakes(self.luna)), 1)

    def test_hops_count_per_thread(self):
        root = self.post(self.admin, "general", "thread root")
        for i in range(3):
            self.post(self.bee, "general", "in thread", thread=root["id"])
        top = self.post(self.luna, "general", "@bee top level")
        self.assertEqual(top["hops"], 1)                       # the top level had a human last
        t = self.post(self.luna, "general", "@bee in thread", thread=root["id"])
        self.assertEqual(t["hops"], 4)

    def test_at_all_only_from_humans(self):
        self.post(self.weft, "general", "@all agents assemble")
        self.assertEqual(self.wakes(self.bee), [])
        self.post(self.mica, "general", "@here standup")
        ws = self.wakes(self.bee)
        self.assertEqual(ws[0]["reasons"], ["all"])
