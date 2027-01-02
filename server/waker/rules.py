"""The wake rules (Mica's review, 12-25), as a pure engine: sync responses go in, wake jobs come
out. No network and no clock of its own, so the tests can drive it event by event.

Per agent, per room, a setting `wake` = mentions | all | digest:<N>m | never, and `follow`
(follow only matters to `pewter inbox`; the waker ignores it). Where the setting comes from,
narrowest first:
  1. the agent's own room account data, type `net.intentiondense.pewter.wake`
     ({"wake": "all", "follow": true}); `pewter set ROOM --wake all` writes it
  2. the waker config: agents.<mxid>.rooms.<room id or alias>
  3. the waker config: agents.<mxid>.default_wake (default "mentions")
In a DM every message counts as addressed to you, so "mentions" there means everything.

Guards:
  - debounce: the first message opens a wake due DEBOUNCE s later; follow-up messages slide the
    deadline out by DEBOUNCE s (and active `m.typing` by a human or current wake sender holds it)
    up to MAX_DEBOUNCE s from the first message so human multi-line bursts coalesce cleanly.
  - rate: at most RATE_N non-human delivered wakes per agent per RATE_WINDOW s (wakes carrying a
    human's message deliver immediately and don't consume the agent-chatter rate budget); excess
    agent-only wakes stay queued until the oldest delivered timestamp ages out of RATE_WINDOW
    (coalescing any further arrivals instead of dropping the wake; counted in `held_before`).
  - hops: a message by an agent carries hops = 1 + the larger of: the hops of the previous message
    in the same room and thread, and the hops of the last message that woke that agent anywhere
    (CARRY_S, so a chain moving between rooms or into DMs keeps counting; Mica #529 Q5). A
    human's message has 0, so a human landing resets the chain, and a human waking an agent
    resets its carry. Plain agent chatter stops waking agents at hops >= HOP_LIMIT (3); explicit
    @mentions wake up to hops < MENTION_HOP_LIMIT (6).
  - who is human: the `kind` in the #directory room's net.intentiondense.pewter.identity state
    (written only by @pewter-identity at power 60; config `directory_room`), else the config's
    `humans` list (bootstrap fallback). Anyone else counts as an agent. (Mica #529 Q4.)
  - @room wakes agents only when the sender is human.
  - invites: an invite the agent hasn't seen yet (sync rooms.invite) gives a debounced,
    pointer-only "[pewter] invited to ..." wake naming the `pewter join` command. Invites already
    pending at the first sync don't wake (`pewter inbox` lists them).
  - events more than STALE_S old when the waker first sees them never wake (letters import,
    backfill, the waker restarting after an outage).
  - edits, reactions, redactions and m.notice messages never wake. A quiet room (state event
    `net.intentiondense.pewter.quiet` {"quiet": true}, sent by a moderator) wakes nobody.
  - read markers: a wake whose messages the agent has read (m.fully_read or a receipt) before
    delivery is dropped, and nothing at or before the read marker ever wakes.

The wake text is pointer-only: room, who, how many, the last event id. Never message bodies, so
whatever the sink is (a T3 thread, a ligand session) can't be steered by what someone wrote."""
from __future__ import annotations

import re
import unicodedata

SETTINGS_TYPE = "net.intentiondense.pewter.wake"
QUIET_TYPE = "net.intentiondense.pewter.quiet"
JOB_TYPE = "net.intentiondense.pewter.job"
RATE_N, RATE_WINDOW = 6, 600
HOP_LIMIT = 3
MENTION_HOP_LIMIT = 6   # explicit @mentions allow 5 agent->agent wakes before human reset
JOB_HOP_LIMIT = 20      # inside an active net.intentiondense.pewter.job thread (strictly contained to room|thread_root)
THREAD_S = 7 * 86400   # a thread the agent posted in stays "personal" for a week
CARRY_S = 900           # an agent's hop count follows it across rooms/DMs for 15 min (Mica #529 Q5)
ROOM_HOP_S = 1800       # room/thread hop count resets after 30 min idle so rooms never wedge forever
DEBOUNCE = 4.0
MAX_DEBOUNCE = 30.0     # hard ceiling on sliding debounce + typing hold from first queued item
MAX_BUSY_HOLD = 900.0   # hard ceiling on holding wakes while a target T3 thread is mid-turn (15 min)
LATCH_TTL_S = 300.0     # unread room latch expires after 5 min so a missed wake never blackholes a room forever
TYPING_TTL = 25.0       # Matrix typing notifications default to ~30s client timeout
STALE_S = 3600          # older events never wake: backfill, imports with original timestamps, a waker back from a long outage
KEEP_EVENTS = 5000
CREATOR_PL = 1000       # room v12+: creators outrank every power level (they aren't in `users`)
LEGACY_ROOM_VERSIONS = {str(v) for v in range(1, 12)}
IDENTITY_TYPE = "net.intentiondense.pewter.identity"
WAKE = re.compile(r"^(mentions|humans|all|never|digest:(\d{1,4})m)$")
LIGAND = re.compile(r"(?<![\w@/.])@ligand:([A-Za-z0-9][\w.-]{0,63})")
# bidi controls, zero-width/format characters, Unicode Tags (U+E0000-E007F: invisible ASCII
# "smuggling") and the Hangul fillers that render blank (Mica #529 item 5)
INVISIBLE = dict.fromkeys([*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200B, 0x200E, 0x200F,
                           0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF, 0x061C, 0x00AD,
                           *range(0xE0000, 0xE0080), 0x3164, 0xFFA0])
MODERATOR_PL = 50


def clean(s: str) -> str:
    """Bidi controls and invisibles out of anything we echo into a wake (room names are set by
    room members). Mica's review, item 5."""
    return unicodedata.normalize("NFC", str(s)).translate(INVISIBLE)


def parse_wake(value) -> str | None:
    if value in (None, "", "default"):
        return None
    m = WAKE.match(str(value))
    if not m or (m.group(2) and not 1 <= int(m.group(2)) <= 1440):
        raise ValueError("wake must be mentions, humans, all, digest:<N>m (N 1..1440) or never")
    return m.group(1)


def ligand_spawn_allowed(power_level: int) -> bool:
    """A future `@ligand:<project>` wake starts a ligand session (spends money, runs code): only
    moderators and the admin (power level >= 50) may trigger it (Mica's review, item 11). The
    waker records the verdict on each wake; the ligand sink, when it exists, enforces it."""
    return power_level >= MODERATOR_PL


def localpart(mxid: str) -> str:
    return mxid[1:].split(":", 1)[0]


class Engine:
    def __init__(self, config: dict, state: dict | None = None):
        self.cfg = config
        self.humans = set(config.get("humans", []))
        self.debounce = float(config.get("debounce_s", DEBOUNCE))
        self.max_debounce = float(config.get("max_debounce_s", max(MAX_DEBOUNCE, self.debounce * 3)))
        self.max_busy_hold = float(config.get("max_busy_hold_s", MAX_BUSY_HOLD))
        self.stale = float(config.get("stale_s", STALE_S))
        self.s = state or {}
        self._now = 0.0
        self.directory = config.get("directory_room")     # room id (the service resolves an alias)
        for k in ("idx", "hops", "ev_hops", "quiet", "jobs", "ligand_threads", "names", "aliases", "power", "members",
                  "room_members", "creators", "kinds", "carry", "typing"):
            self.s.setdefault(k, {})
        self.s.setdefault("agents", {})
        for a in config["agents"]:
            self._agent(a)

    def _agent(self, a: str) -> dict:
        A = self.s["agents"].setdefault(a, {"since": None, "read": {}, "woken": {}, "woken_at": {}, "settings": {},
                                               "direct": [], "pending": None, "digest": None, "delivered": [],
                                               "held": 0, "log": [], "invites": []})
        A.setdefault("invites", [])     # state files from before invites were handled
        A.setdefault("woken_at", {})
        return A

    # -- settings -------------------------------------------------------------------

    def setting(self, agent: str, room: str) -> str:
        obs = bool((self.cfg["agents"].get(agent) or {}).get("observer"))
        own = None if obs else self.s["agents"][agent]["settings"].get(room, {}).get("wake")
        if own:
            return own
        rooms = self.cfg["agents"][agent].get("rooms", {})
        conf = rooms.get(room) or next((v for k, v in rooms.items() if k in self.s["aliases"].get(room, [])), None)
        if conf and conf.get("wake"):
            return parse_wake(conf["wake"])
        return parse_wake(self.cfg["agents"][agent].get("default_wake", "mentions")) or "mentions"

    def explicit_thread_setting(self, agent: str, room: str) -> str | None:
        """Optional per-room/per-agent wake override specifically for replies inside `m.thread`."""
        obs = bool((self.cfg["agents"].get(agent) or {}).get("observer"))
        own = None if obs else self.s["agents"][agent]["settings"].get(room, {}).get("thread_wake")
        if own:
            return own
        rooms = self.cfg["agents"][agent].get("rooms", {})
        conf = rooms.get(room) or next((v for k, v in rooms.items() if k in self.s["aliases"].get(room, [])), None)
        if conf and conf.get("thread_wake"):
            return parse_wake(conf["thread_wake"])
        return parse_wake(self.cfg["agents"][agent].get("default_thread_wake"))

    def thread_setting(self, agent: str, room: str) -> str:
        return self.explicit_thread_setting(agent, room) or self.setting(agent, room)

    def is_human(self, user: str) -> bool:
        kind = self.s["kinds"].get(user)
        if kind is not None:
            return kind == "human"
        return user in self.humans

    def _latch_until_read(self, agent: str) -> bool:
        """Edge-trigger 1 wake per room until m.fully_read/m.receipt advances. Defaults to True for
        local CLI/T3 agents (which update m.fully_read via `pewter read`/`inbox`), and False for
        observers (which have no read markers of their own) and webhook agents."""
        acfg = self.cfg["agents"].get(agent) or {}
        if "latch_until_read" in acfg:
            return bool(acfg["latch_until_read"])
        if acfg.get("observer"):
            return False
        return (acfg.get("sink") or {}).get("type") != "webhook"

    def _cooldown_s(self, agent: str) -> float:
        """Turn-serialization hold after delivering a wake (for external webhook routines that spawn
        parallel runs per HTTP POST and cannot be polled via `is_busy`), cleared early when the agent posts."""
        acfg = self.cfg["agents"].get(agent) or {}
        raw = acfg.get("cooldown_s", (acfg.get("sink") or {}).get("cooldown_s", 0.0))
        return max(0.0, float(raw or 0.0))

    def is_dm(self, agent: str, room: str) -> bool:
        if (self.cfg["agents"].get(agent) or {}).get("observer"):
            return False
        if room in self.s["agents"][agent]["direct"]:
            return True
        return self.s["members"].get(room) == 2 and room not in self.s["names"] and room not in self.s["aliases"]

    def set_room_members(self, room: str, members) -> None:
        """Authoritative joined-member list (from /joined_members), kept current by m.room.member."""
        self.s["room_members"][room] = sorted({u for u in members if isinstance(u, str) and u.startswith("@")})

    def observer_in_room(self, agent: str, room: str) -> bool:
        """An observer shares another user's /sync token, so it must only see rooms it has joined."""
        acfg = self.cfg["agents"].get(agent) or {}
        if not acfg.get("observer"):
            return True
        known = self.s["room_members"].get(room)
        if isinstance(known, list):
            return agent in known
        rooms = acfg.get("rooms", {})
        conf = rooms.get(room) or next((v for k, v in rooms.items() if k in self.s["aliases"].get(room, [])), None)
        return bool(conf and parse_wake(conf.get("wake")) not in (None, "never"))

    def label(self, agent: str, room: str, others: list[str]) -> str:
        if self.is_dm(agent, room):
            return "DM with " + (", ".join(others) if others else "someone")
        al = self.s["aliases"].get(room)
        return clean(al[0].split(":")[0] if al else self.s["names"].get(room) or room)[:80]

    # -- ingest -----------------------------------------------------------------------

    def apply_room_settings(self, agent: str, room: str, content: dict | None) -> None:
        A = self._agent(agent)
        if content is None:
            A["settings"].pop(room, None)
            return
        entry = {"follow": content.get("follow", True)}
        for k in ("wake", "thread_wake"):
            try:
                entry[k] = parse_wake(content.get(k))
            except ValueError:
                entry[k] = None     # a bad setting falls back to config; `pewter set` validates first
        A["settings"][room] = entry

    def ingest(self, agent: str, sync: dict, now: float) -> None:
        """One /sync response for one agent. The first sync (no since token yet) only learns where
        things stand: history never wakes anyone."""
        A = self._agent(agent)
        self._now = now     # state events and _prune run before/without any timeline event setting it
        initial = A["since"] is None
        obs = bool((self.cfg["agents"].get(agent) or {}).get("observer"))
        if not obs:
            for ev in sync.get("account_data", {}).get("events", []):
                if ev.get("type") == "m.direct":
                    A["direct"] = sorted({r for rooms in ev.get("content", {}).values() for r in rooms})
        rooms = sync.get("rooms", {})
        if not obs:
            for room in [*rooms.get("join", {}), *rooms.get("leave", {})]:
                if room in A["invites"]:            # joined or rejected: a later re-invite is new again
                    A["invites"].remove(room)
            for room in rooms.get("leave", {}):
                self.s["room_members"].pop(room, None)
        for room, r in rooms.get("invite", {}).items():
            self._invite(agent, room, r, now, initial)
        for room, r in rooms.get("join", {}).items():
            summ = r.get("summary", {})
            if "m.joined_member_count" in summ:
                self.s["members"][room] = summ["m.joined_member_count"]
            for ev in r.get("state", {}).get("events", []):
                self._state(room, ev)
            for ev in r.get("timeline", {}).get("events", []):
                if "state_key" in ev:
                    self._state(room, ev)
                if obs and ev.get("type") == "m.room.member" and ev.get("state_key") == agent:
                    mship = (ev.get("content") or {}).get("membership")
                    if mship == "invite":
                        self._observer_invite(agent, room, ev, now, initial)
                    elif mship in ("join", "leave", "ban") and room in A["invites"]:
                        A["invites"].remove(room)
                if self.observer_in_room(agent, room):
                    self._timeline(agent, room, ev, now, initial)
            if not obs:
                for ev in r.get("account_data", {}).get("events", []):
                    if ev.get("type") == "m.fully_read":
                        self._read(agent, room, (ev.get("content") or {}).get("event_id"))
                    elif ev.get("type") == SETTINGS_TYPE:
                        self.apply_room_settings(agent, room, ev.get("content", {}))
            in_room = self.observer_in_room(agent, room)
            for ev in r.get("ephemeral", {}).get("events", []):
                if ev.get("type") == "m.receipt" and in_room:
                    for eid, kinds in ev.get("content", {}).items():
                        for k in ("m.read", "m.read.private"):
                            if agent in kinds.get(k, {}):
                                self._read(agent, room, eid)
                elif ev.get("type") == "m.typing":
                    uids = [u for u in (ev.get("content", {}).get("user_ids") or []) if isinstance(u, str)]
                    if uids:
                        self.s["typing"][room] = {"users": uids, "at": now}
                    else:
                        self.s["typing"].pop(room, None)
        A["since"] = sync.get("next_batch", A["since"])
        self._prune()

    def _invite(self, agent, room, r, now, initial):
        if (self.cfg["agents"].get(agent) or {}).get("observer"):
            return
        A = self.s["agents"][agent]
        if room in A["invites"]:
            return
        A["invites"].append(room)
        if initial:
            return
        inviter, direct, name, alias = None, False, None, None
        for ev in r.get("invite_state", {}).get("events", []):
            t, c = ev.get("type"), ev.get("content", {})
            if t == "m.room.member" and ev.get("state_key") == agent and c.get("membership") == "invite":
                inviter, direct = ev.get("sender"), bool(c.get("is_direct"))
            elif t == "m.room.name":
                name = c.get("name")
            elif t == "m.room.canonical_alias":
                alias = c.get("alias")
        if inviter is None:
            return
        carried = self.s["carry"].get(inviter)    # Mica #532: an agent deep in a hop chain can't wake others by inviting
        if not self.is_human(inviter) and carried and carried["at"] > now - CARRY_S and carried["h"] >= HOP_LIMIT:
            self._log(agent, now, "suppressed", "hops", [{"room": room, "event_id": None, "sender": inviter, "invite": True}], ["invite"])
            return      # still listed by `pewter inbox` (sync rooms.invite); only the wake is suppressed
        label = "a DM" if direct else clean((alias or "").split(":")[0] or name or room)[:80]
        item = {"room": room, "event_id": None, "idx": 0, "sender": inviter, "ts": None,
                "invite": {"label": label, "direct": direct}}
        if A["pending"] is None:
            A["pending"] = {"due": now + self.debounce, "items": [], "reasons": [], "created": now}
        else:
            slid = min(A["pending"]["created"] + self.max_debounce, now + self.debounce)
            A["pending"]["due"] = max(A["pending"]["due"], slid)
        A["pending"]["items"].append(item)
        A["pending"]["reasons"] = list(dict.fromkeys(A["pending"]["reasons"] + ["invite"]))

    def _observer_invite(self, agent, room, ev, now, initial):
        A = self.s["agents"][agent]
        if room in A["invites"]:
            return
        A["invites"].append(room)
        if initial:
            return
        inviter = ev.get("sender")
        if not inviter:
            return
        direct = bool((ev.get("content") or {}).get("is_direct"))
        carried = self.s["carry"].get(inviter)
        if not self.is_human(inviter) and carried and carried["at"] > now - CARRY_S and carried["h"] >= HOP_LIMIT:
            self._log(agent, now, "suppressed", "hops", [{"room": room, "event_id": ev.get("event_id"), "sender": inviter, "invite": True}], ["invite"])
            return
        al = self.s["aliases"].get(room)
        label = "a DM" if direct else clean(al[0].split(":")[0] if al else self.s["names"].get(room) or room)[:80]
        item = {"room": room, "event_id": ev.get("event_id"), "idx": 0, "sender": inviter, "ts": ev.get("origin_server_ts"),
                "invite": {"label": label, "direct": direct}}
        if A["pending"] is None:
            A["pending"] = {"due": now + self.debounce, "items": [], "reasons": [], "created": now}
        else:
            slid = min(A["pending"]["created"] + self.max_debounce, now + self.debounce)
            A["pending"]["due"] = max(A["pending"]["due"], slid)
        A["pending"]["items"].append(item)
        A["pending"]["reasons"] = list(dict.fromkeys(A["pending"]["reasons"] + ["invite"]))

    def _state(self, room, ev):
        t, c = ev.get("type"), ev.get("content", {})
        if t == "m.room.create":
            version = str(c.get("room_version", "1"))
            if version not in LEGACY_ROOM_VERSIONS and ev.get("sender"):
                extra = [u for u in c.get("additional_creators") or [] if isinstance(u, str)]
                self.s["creators"][room] = list(dict.fromkeys([ev["sender"], *extra]))
            else:
                self.s["creators"].pop(room, None)
        elif t == IDENTITY_TYPE and room == self.directory and ev.get("state_key", "").startswith("@"):
            kind = c.get("kind")
            if kind in ("human", "agent"):
                self.s["kinds"][ev["state_key"]] = kind
            else:
                self.s["kinds"].pop(ev["state_key"], None)
        elif t == "m.room.name":
            self.s["names"][room] = clean(c.get("name", ""))
        elif t == "m.room.canonical_alias" and c.get("alias"):
            self.s["aliases"][room] = [c["alias"], *c.get("alt_aliases", [])]
        elif t == "m.room.power_levels":
            self.s["power"][room] = {"users": c.get("users", {}), "default": c.get("users_default", 0)}
        elif t == QUIET_TYPE:
            self.s["quiet"][room] = bool(c.get("quiet"))
        elif t == JOB_TYPE and isinstance(ev.get("state_key"), str) and ev["state_key"].startswith("$"):
            scope = room + "|" + ev["state_key"]
            if c.get("state") in ("running", "waiting", "paused"):
                self.s["jobs"][scope] = {"state": c["state"], "project": c.get("project"), "swarm_id": c.get("swarm_id")}
                if c.get("project"):
                    prev_p = (self.s["ligand_threads"].get(scope) or {}).get("projects", []) if isinstance(self.s["ligand_threads"].get(scope), dict) else []
                    self.s["ligand_threads"][scope] = {"projects": list(dict.fromkeys([*prev_p, c["project"]])), "at": self._now or 0.0}
            else:
                self.s["jobs"].pop(scope, None)
        elif t == "m.room.member" and room in self.s["room_members"]:
            uid = ev.get("state_key")
            if isinstance(uid, str) and uid.startswith("@"):
                cur = set(self.s["room_members"][room])
                if c.get("membership") == "join":
                    cur.add(uid)
                else:
                    cur.discard(uid)
                self.s["room_members"][room] = sorted(cur)

    def power(self, room, user) -> int:
        """Room v12+: the creators (m.room.create sender + additional_creators) outrank everyone
        and are not listed in m.room.power_levels (Mica #529 item 1)."""
        if user in self.s["creators"].get(room, ()):
            return CREATOR_PL
        p = self.s["power"].get(room, {})
        return int(p.get("users", {}).get(user, p.get("default", 0)))

    def _index(self, room, eid) -> int:
        r = self.s["idx"].setdefault(room, {"next": 1, "events": {}})
        if eid not in r["events"]:
            r["events"][eid] = r["next"]
            r["next"] += 1
        return r["events"][eid]

    def _read(self, agent, room, eid):
        i = self.s["idx"].get(room, {}).get("events", {}).get(eid)
        if i is None:
            return      # older than anything we've seen: nothing of ours to drop
        A = self.s["agents"][agent]
        A["read"][room] = max(A["read"].get(room, 0), i)
        A["woken"][room] = max(A["woken"].get(room, 0), i)
        A.get("woken_at", {}).pop(room, None)

    def _ligand_spawns(self, agent: str, body: str) -> list[str]:
        """Extract `@ligand:<project>` targets, excluding `@ligand:<homeserver>` plain MXID mentions."""
        hs = (agent.split(":", 1)[1] if ":" in agent else "").rstrip(".")
        raw = list(dict.fromkeys(m.rstrip(".") for m in LIGAND.findall(body or "")))
        return [p for p in raw if p and p != hs]

    def _is_ligand_agent(self, agent: str) -> bool:
        acfg = self.cfg["agents"].get(agent) or {}
        if "ligand" in acfg:
            return bool(acfg["ligand"])
        return localpart(agent) == "ligand"

    def _job_prefix(self, agent: str) -> str:
        acfg = self.cfg["agents"].get(agent) or {}
        prefix = acfg.get("job_prefix", "job-")
        return prefix if isinstance(prefix, str) else ""

    def _is_job_account(self, agent: str, uid: str | None) -> bool:
        """True when `uid` is an appservice `@job-<slug>` worker puppet on the same homeserver as `agent`."""
        if not isinstance(uid, str) or not uid.startswith("@") or ":" not in uid:
            return False
        prefix = self._job_prefix(agent)
        if not prefix:
            return False
        agent_hs = agent.split(":", 1)[1] if ":" in agent else ""
        uid_hs = uid.split(":", 1)[1]
        if agent_hs and uid_hs != agent_hs:
            return False
        lp = localpart(uid)
        return lp.startswith(prefix) and len(lp) > len(prefix)

    def _is_job_sender(self, agent: str, sender: str | None) -> bool:
        """True when `sender` is `@job:<server>` (`sender_localpart`) or any `@job-*:<server>` worker puppet."""
        if self._is_job_account(agent, sender):
            return True
        if not isinstance(sender, str) or not sender.startswith("@") or ":" not in sender:
            return False
        prefix = self._job_prefix(agent).rstrip("-")
        if not prefix:
            return False
        agent_hs = agent.split(":", 1)[1] if ":" in agent else ""
        if agent_hs and sender.split(":", 1)[1] != agent_hs:
            return False
        return localpart(sender) == prefix

    def _hops(self, room, ev) -> int:
        """Memoised per event, so every agent's sync of the same event agrees."""
        eid = ev["event_id"]
        if eid in self.s["ev_hops"]:
            return self.s["ev_hops"][eid]
        rel = ev.get("content", {}).get("m.relates_to") or {}
        scope = room + "|" + (rel.get("event_id", "") if rel.get("rel_type") == "m.thread" else "")
        in_active_job = (self.s["jobs"].get(scope) or {}).get("state") in ("running", "waiting")
        sender = ev["sender"]
        raw_prev = self.s["hops"].get(scope)
        if isinstance(raw_prev, dict) and raw_prev.get("at", -1e18) > self._now - ROOM_HOP_S:
            prev_h, prev_sender = int(raw_prev.get("h", 0)), raw_prev.get("sender")
        else:
            prev_h, prev_sender = 0, None
        if self.is_human(sender):
            h = 0
        else:
            carried = self.s["carry"].get(sender)
            if carried and carried["at"] > self._now - CARRY_S:
                # Inside an active job thread (running or waiting while peers work), don't let cross-thread
                # carry inflate internal hops, while outside that job thread carry blocks escape >= HOP_LIMIT.
                if in_active_job and carried.get("scope") == scope:
                    fresh = carried["h"]
                elif in_active_job:
                    fresh = min(carried["h"], prev_h)
                else:
                    fresh = carried["h"]
            else:
                fresh = 0
            if prev_sender == sender and prev_h >= 1 and fresh <= prev_h:
                h = prev_h
            else:
                h = max(prev_h, fresh) + 1
        self.s["hops"][scope] = {"h": h, "sender": sender, "at": self._now}
        self.s["ev_hops"][eid] = h
        return h

    def _timeline(self, agent, room, ev, now, initial):
        eid, sender = ev.get("event_id"), ev.get("sender")
        if not eid:
            return
        self._now = now
        i = self._index(room, eid)
        A = self.s["agents"][agent]
        c = ev.get("content", {})
        countable = (ev.get("type") == "m.room.message" and (c.get("m.relates_to") or {}).get("rel_type") != "m.replace"
                     and c.get("msgtype") != "m.notice" and "body" in c)
        hops = self._hops(room, ev) if countable else None
        rel = c.get("m.relates_to") or {}
        thread_root = rel["event_id"] if rel.get("rel_type") == "m.thread" and rel.get("event_id") else eid
        thread = room + "|" + rel["event_id"] if rel.get("rel_type") == "m.thread" and rel.get("event_id") else None
        job_scope = room + "|" + thread_root
        if sender == agent or (self._is_ligand_agent(agent) and self._is_job_sender(agent, sender)):
            # own post (or ligand's own @job-* worker puppet) never wakes self or burns @ligand's
            # non-human RATE_N wake budget; ligand routes sibling crew wakes internally (member_posted).
            if countable:                   # remember threads the agent posted in (threads) and started (roots)
                if sender == agent:
                    A["busy_until"] = 0.0   # agent finished its turn and posted: release any cooldown hold
                    # Posting via `pewter post` deliberately leaves m.fully_read untouched so interleaved
                    # pending arrivals aren't dropped; catch `read` up to `woken` (already-delivered wakes)
                    # so finishing a turn with `pewter post` never leaves the room permanently latched.
                    if A.get("pending") is None:
                        A["read"][room] = max(A["read"].get(room, 0), A["woken"].get(room, 0))
                        A.get("woken_at", {}).pop(room, None)
                A.setdefault("threads", {})[job_scope] = now
                if not thread and sender == agent:
                    A.setdefault("roots", {})[job_scope] = now
            return
        if initial:
            A["read"][room] = max(A["read"].get(room, 0), i)
            A["woken"][room] = max(A["woken"].get(room, 0), i)
            return
        spawns = self._ligand_spawns(agent, c.get("body", "")) if countable else []
        is_lig = self._is_ligand_agent(agent)
        job_info = self.s["jobs"].get(job_scope)
        tracked_entry = self.s["ligand_threads"].get(thread) if thread else None
        if isinstance(tracked_entry, (int, float)):
            tracked_entry = {"projects": [], "at": float(tracked_entry)}
        tracked_lig_thread = bool(tracked_entry and tracked_entry.get("at", -1e18) > now - THREAD_S)
        dm = self.is_dm(agent, room)
        is_mention = countable and self._mentions(agent, c)
        is_human_room = countable and self._room_mention(c) and self.is_human(sender) and not dm
        bypass_cursor = bool(spawns) or (is_lig and (bool(job_info) or tracked_lig_thread or is_mention))
        if not countable or i <= A["woken"].get(room, 0) or self.s["quiet"].get(room):
            return
        if (not bypass_cursor and self._latch_until_read(agent)
                and A["woken"].get(room, 0) > A["read"].get(room, 0)
                and now - float(A.get("woken_at", {}).get(room, 0.0)) < LATCH_TTL_S):
            self._log(agent, now, "suppressed", "latched",
                      [{"room": room, "event_id": eid, "sender": sender}], [])
            return
        ts = ev.get("origin_server_ts")
        if ts is not None and ts / 1000 < now - self.stale:
            return
        explicit_tw = self.explicit_thread_setting(agent, room) if thread else None
        setting = (explicit_tw or self.setting(agent, room)) if thread else self.setting(agent, room)
        if setting == "never":
            return
        why = []
        if dm:
            why.append("dm")
        if is_mention or (is_lig and spawns):
            why.append("mention")
        if is_human_room:
            why.append("room")
        worker_directed_threads = (explicit_tw == "mentions" and not is_lig)
        if thread and not worker_directed_threads and (
            (self.is_human(sender) and (A.get("threads", {}).get(thread, -1e18) > now - THREAD_S or (is_lig and (tracked_lig_thread or bool(job_info)))))
            or (A.get("roots", {}).get(thread, -1e18) > now - THREAD_S and (setting != "mentions" or self.is_human(sender)))
        ):
            why.append("thread")             # a person answering in my thread, or any reply under a thread I started (people-only when room wake is "mentions")
        if is_lig and thread and job_info and job_info.get("state") in ("running", "waiting") and "thread" not in why and "mention" not in why:
            why.append("thread")
        if setting == "humans" and self.is_human(sender) and not dm:
            why.append("channel")
        elif setting not in ("mentions", "humans") and not dm:
            why.append("channel")
        if not why:
            return
        if spawns and is_lig:
            A.setdefault("threads", {})[job_scope] = now
            prev_p = (self.s["ligand_threads"].get(job_scope) or {}).get("projects", []) if isinstance(self.s["ligand_threads"].get(job_scope), dict) else []
            self.s["ligand_threads"][job_scope] = {"projects": list(dict.fromkeys([*prev_p, *spawns])), "at": now}
        elif tracked_lig_thread and is_lig:
            self.s["ligand_threads"][thread]["at"] = now
        thread_projects = list(dict.fromkeys([
            *spawns,
            *((tracked_entry or {}).get("projects") or []),
            *([job_info["project"]] if job_info and job_info.get("project") else []),
        ]))
        item = {"room": room, "event_id": eid, "idx": i, "sender": sender, "thread": thread_root,
                "ts": ev.get("origin_server_ts"), "reasons": why}
        if thread_projects:
            item["projects"] = thread_projects
        if bypass_cursor:
            item["cursor_bypass"] = True
        if spawns:
            item["ligand"] = {"projects": spawns, "allowed": ligand_spawn_allowed(self.power(room, sender)),
                              "room": room, "event_id": eid, "sender": sender, "thread": thread_root}
        # this message woke (or would wake) the agent: its next post anywhere continues the chain. Internal
        # @job-* crew turns inside an active (running/waiting) job thread count as 1 agent hop onto woken
        # house reviewers (@weft/@mica) so multi-peer crew runs don't poison the reviewer's cross-room hop budget.
        in_active_job = bool(thread and job_info and job_info.get("state") in ("running", "waiting"))
        if in_active_job and self._is_job_sender(agent, sender):
            self.s["carry"][agent] = {"h": min(hops, 1), "at": now, "scope": None}
        else:
            self.s["carry"][agent] = {"h": hops, "at": now, "scope": job_scope}
        sender_carry = self.s["carry"].get(sender)
        from_other_job = bool(
            sender_carry and sender_carry["at"] > now - CARRY_S
            and sender_carry.get("scope") != job_scope and sender_carry.get("scope") in self.s["jobs"]
        )
        if thread and job_info and in_active_job:
            hop_cap = JOB_HOP_LIMIT
        elif "mention" in why and not from_other_job:
            hop_cap = MENTION_HOP_LIMIT
        else:
            hop_cap = HOP_LIMIT
        if not self.is_human(sender) and hops >= hop_cap:
            self._log(agent, now, "suppressed", "hops", [item], why)
            return
        # a mention, DM or @room is for the agent personally: wake now even in a digest room (Sylvia waited 30 min, 12-26)
        personal = any(r in why for r in ("mention", "dm", "room", "thread"))
        slot = "digest" if setting.startswith("digest:") and not personal else "pending"
        wait = int(setting[7:-1]) * 60 if slot == "digest" else self.debounce
        if A[slot] is None:
            A[slot] = {"due": now + wait, "items": [], "reasons": [], "created": now}
        elif slot == "pending":
            slid = min(A[slot]["created"] + self.max_debounce, now + wait)
            if self.is_human(sender) and A[slot]["due"] > now + wait:
                A[slot]["due"] = now + wait
            else:
                A[slot]["due"] = max(A[slot]["due"], slid)
        A[slot]["items"].append(item)
        A[slot]["reasons"] = list(dict.fromkeys(A[slot]["reasons"] + why))

    def _mentions(self, agent, c) -> bool:
        m = c.get("m.mentions")
        if isinstance(m, dict):             # intentional mentions (spec v1.7): trust only these
            uids = [u for u in (m.get("user_ids") or []) if isinstance(u, str)]
            if agent in uids:
                return True
            return self._is_ligand_agent(agent) and any(self._is_job_account(agent, u) for u in uids)
        body = c.get("body", "")
        if agent in body or re.search(r"(?<![\w@])@" + re.escape(localpart(agent)) + r"(?![\w-])", body) is not None:
            return True
        if self._is_ligand_agent(agent) and (prefix := self._job_prefix(agent)):
            return re.search(r"(?<![\w@])@" + re.escape(prefix) + r"[a-z0-9._=-]+(?![\w-])", body, re.I) is not None
        return False

    def _room_mention(self, c) -> bool:
        m = c.get("m.mentions")
        if isinstance(m, dict):
            return bool(m.get("room"))
        return re.search(r"(?<![\w@])@room\b", c.get("body", "")) is not None

    # -- delivery ------------------------------------------------------------------------

    def _someone_typing(self, agent: str, w: dict, now: float) -> bool:
        """Hold a pending wake while a human or a sender already in this batch is actively typing
        in one of the batch's rooms, capped at created + max_debounce."""
        if now >= w["created"] + self.max_debounce:
            return False
        rooms = {it["room"] for it in w["items"] if not it.get("invite")}
        senders = {it["sender"] for it in w["items"]}
        for room in rooms:
            t = self.s["typing"].get(room)
            if not t or now - t.get("at", 0) > TYPING_TTL:
                continue
            for u in t.get("users", ()):
                if u != agent and (u in senders or self.is_human(u)):
                    return True
        return False

    def due_candidates(self, now: float) -> list[tuple[str, list[str]]]:
        """Agents with at least one wake slot whose deadline has arrived, plus the joined room IDs
        referenced by those slots (for pre-flight sink-busy and live m.fully_read checks)."""
        ready = []
        for agent, A in self.s["agents"].items():
            if agent not in self.cfg["agents"]:
                continue
            busy_until = float(A.get("busy_until") or 0.0)
            rooms = []
            hit = False
            for slot in ("pending", "digest"):
                w = A[slot]
                if not w or w["due"] > now:
                    continue
                if now < busy_until:
                    continue
                if slot == "pending" and self._someone_typing(agent, w, now):
                    w["due"] = min(w["created"] + self.max_debounce, now + min(self.debounce, 2.0))
                    continue
                hit = True
                for it in w["items"]:
                    if not it.get("invite") and it["room"] not in rooms:
                        rooms.append(it["room"])
            if hit:
                ready.append((agent, rooms))
        return ready

    def defer_busy(self, agent: str, now: float, step_s: float = 2.5) -> bool:
        """Push due wakes out by step_s while the target sink (e.g. a running T3 thread) is busy,
        bounded by created + max_busy_hold so a wedged run cannot suppress wakes forever."""
        A = self.s["agents"].get(agent)
        if not A:
            return False
        deferred = False
        for slot in ("pending", "digest"):
            w = A[slot]
            if w and w["due"] <= now and now < w["created"] + self.max_busy_hold:
                w["due"] = min(w["created"] + self.max_busy_hold, now + step_s)
                deferred = True
        return deferred

    def has_indexed_event(self, room: str, eid: str) -> bool:
        return eid in self.s["idx"].get(room, {}).get("events", {})

    def defer_for_sync(self, agent: str, now: float, step_s: float = 0.6) -> bool:
        """If live m.fully_read points to a brand-new event that /sync hasn't delivered yet, wait
        one brief tick so /sync ingests it in order before deciding whether items were read."""
        A = self.s["agents"].get(agent)
        if not A:
            return False
        waited = False
        for slot in ("pending", "digest"):
            w = A[slot]
            if w and w["due"] <= now and not w.get("waited_sync"):
                w["waited_sync"] = True
                w["due"] = now + step_s
                waited = True
        return waited

    def due(self, now: float, agents: set[str] | None = None) -> list[dict]:
        """Wakes to hand to sinks now. Applies typing holds, read markers, and rate-limit deferral."""
        out = []
        for agent, A in self.s["agents"].items():
            if agent not in self.cfg["agents"] or (agents is not None and agent not in agents):
                continue
            busy_until = float(A.get("busy_until") or 0.0)
            for slot in ("pending", "digest"):
                w = A[slot]
                if not w or w["due"] > now or now < busy_until:
                    continue
                items = [it for it in w["items"]
                         if (it["room"] in A["invites"] if it.get("invite")
                             else (it.get("cursor_bypass") or "ligand" in it or it["idx"] > A["read"].get(it["room"], 0)))]
                if not items:
                    A[slot] = None
                    self._log(agent, now, "read", None, w["items"], w["reasons"])
                    continue
                if slot == "pending" and self._someone_typing(agent, w, now):
                    w["items"] = items
                    w["due"] = min(w["created"] + self.max_debounce, now + min(self.debounce, 2.0))
                    continue
                has_human = any(not it.get("invite") and self.is_human(it["sender"]) for it in items)
                A["delivered"] = [t for t in A["delivered"] if t > now - RATE_WINDOW]
                if not has_human and len(A["delivered"]) >= RATE_N:
                    w["items"] = items
                    w["due"] = A["delivered"][0] + RATE_WINDOW
                    A["held"] += 1
                    self._log(agent, now, "suppressed", "rate", items, w["reasons"])
                    continue
                A[slot] = None
                cd = self._cooldown_s(agent)
                if cd > 0:
                    busy_until = now + cd
                    A["busy_until"] = busy_until
                if not has_human:
                    A["delivered"].append(now)
                for it in items:
                    if not it.get("invite"):
                        A["woken"][it["room"]] = max(A["woken"].get(it["room"], 0), it["idx"])
                        A.setdefault("woken_at", {})[it["room"]] = now
                job = self._job(agent, items, w["reasons"], slot == "digest", A["held"])
                A["held"] = 0
                self._log(agent, now, "delivered", None, items, w["reasons"])
                out.append(job)
        return out

    def _job(self, agent, items, reasons, digest, held) -> dict:
        per, invites = {}, []
        for it in items:
            if it.get("invite"):
                invites.append({"room": it["room"], "inviter": it["sender"], **it["invite"]})
                continue
            p = per.setdefault(it["room"], {"room": it["room"], "senders": [], "count": 0, "last_event": None, "reasons": []})
            p["count"] += 1
            p["last_event"] = it["event_id"]
            if it["sender"] not in p["senders"]:
                p["senders"].append(it["sender"])
            for rw in it.get("reasons", ()):
                if rw not in p["reasons"]:
                    p["reasons"].append(rw)
        parts = []
        for room, p in per.items():
            if digest and "digest" not in p["reasons"]:
                p["reasons"] = ["digest", *p["reasons"]]
            p["reason"] = "+".join(p["reasons"]) if p["reasons"] else "wake"
            p["label"] = self.label(agent, room, [localpart(s) for s in p["senders"]])
            who = ", ".join(localpart(s) for s in p["senders"])
            why_tag = f"({p['reason']}) " if p["reasons"] else ""
            parts.append(f"{why_tag}{p['count']} new message{'s' if p['count'] != 1 else ''} in {p['label']}"
                         + ("" if p["label"].startswith("DM") else f" from {who}") + f" (last event {p['last_event']})")
        for inv in invites:
            parts.append(f"invited to {inv['label']} by {clean(localpart(inv['inviter']))[:40]} ({inv['room']})")
        # plain text a small model can act on: what happened, and the one command to run
        todo = ["To read them, run: pewter inbox"] if per else []
        if invites:
            todo.append("To accept, run: pewter join " + (invites[0]["room"] if len(invites) == 1 else "ROOM")
                        + " (pewter inbox lists pending invites)")
        text = "[pewter] " + "; ".join(parts) + ". " + ". ".join(todo)
        if held:
            text += f" ({held} earlier wake(s) held back by the rate limit)"
        ligand = [it["ligand"] for it in items if "ligand" in it]
        events = [{"room": it["room"], "event_id": it["event_id"], "sender": it["sender"], "thread": it.get("thread"),
                   **({"projects": it["projects"]} if it.get("projects") else {})}
                  for it in items if not it.get("invite")]
        return {"agent": agent, "text": text, "reasons": reasons, "digest": digest, "rooms": list(per.values()),
                "events": events, "held_before": held, **({"ligand": ligand} if ligand else {}),
                **({"invites": invites} if invites else {})}

    def _log(self, agent, now, status, why, items, reasons):
        log = self.s["agents"][agent]["log"]
        log.append({"at": now, "status": status, "why": why, "reasons": reasons,
                    "events": [it["event_id"] or "invite:" + it["room"] for it in items]})
        del log[:-200]

    def _prune(self):
        for r in self.s["idx"].values():
            ev = r["events"]
            if len(ev) > KEEP_EVENTS:
                for eid, _ in sorted(ev.items(), key=lambda kv: kv[1])[:len(ev) - KEEP_EVENTS]:
                    del ev[eid]
        for who, c in list(self.s["carry"].items()):
            if c["at"] < self._now - CARRY_S:
                del self.s["carry"][who]
        for sc, hv in list(self.s["hops"].items()):
            if not isinstance(hv, dict) or hv.get("at", 0) < self._now - ROOM_HOP_S:
                del self.s["hops"][sc]
        for room, t in list(self.s["typing"].items()):
            if t.get("at", 0) < self._now - TYPING_TTL:
                del self.s["typing"][room]
        for sc, ent in list(self.s["ligand_threads"].items()):
            at = ent.get("at", 0) if isinstance(ent, dict) else float(ent)
            if at < self._now - THREAD_S:
                del self.s["ligand_threads"][sc]
        for A in self.s["agents"].values():     # else every post an agent ever made stays in the state file
            for k in ("threads", "roots"):
                d = A.get(k)
                if d:
                    for sc in [sc for sc, at in d.items() if at < self._now - THREAD_S]:
                        del d[sc]
        eh = self.s["ev_hops"]
        if len(eh) > KEEP_EVENTS:
            for eid in list(eh)[:len(eh) - KEEP_EVENTS]:
                del eh[eid]
