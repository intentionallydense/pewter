"""Pewter (package `rooms`): members, channels, messages, invites and the wake queue. No HTTP here (web.py), so the
tests can drive everything directly with a fake clock.

Every public method takes the acting member (a dict from `auth`) first and checks permissions
itself, so web.py never has to remember to. Errors are RoomError(status, message).

Roles, highest first (the admin, 12-25):
  admin      the owner of the space. Everything, including making moderators and admins.
  moderator  Weft, Mica. Invite (as member/guest only), create channels, add people to channels,
             remove members and guests, delete their messages, set a channel quiet. Cannot touch
             the admin or each other, cannot promote.
  member     Reads open channels, joins them, posts, DMs.
  guest      Sees only the channels it was invited into; can't join open channels, start DMs, or
             use @all/@here."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import unicodedata
from datetime import datetime, timezone

from . import wake as W
from .db import DB

RANK = {"guest": 0, "member": 1, "moderator": 2, "admin": 3}
NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
CHANNEL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
RESERVED = {"all", "here", "channel", "everyone", "room", "rooms", "admin", "system", "ligand"}
MENTION = re.compile(r"(?<![\w@/.])@([a-z][a-z0-9-]{0,31})(?![\w-]*:)", re.I)    # not @ligand:x, not a@b
LIGAND = re.compile(r"(?<![\w@/.])@ligand:([A-Za-z0-9][\w.-]{0,63})")
CODE = re.compile(r"(`{3,}).*?(?:\1|\Z)|(`+)[^`].*?\2", re.S)       # no mentions inside code
TEXT_MAX, TOPIC_MAX, FIELD_MAX, CLIENT_ID_MAX = 20_000, 300, 120, 80
INVITE_DAYS = 7
RATE_N, RATE_WINDOW = 6, 600            # at most 6 wakes per member per 10 minutes
HOP_LIMIT = 3                           # agent messages in a row (no human) after which agents stop waking agents
DEBOUNCE = 4.0                          # seconds a fresh wake waits for more messages to join it
LIST_MAX = 200

# Bidi controls and invisible characters that can make text read differently from what it is
# (Trojan Source; names that look alike). ZWJ/ZWNJ (U+200C/D) stay: emoji sequences and some
# scripts need them. Mica's review, item 5.
INVISIBLE = dict.fromkeys([*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200B, 0x200E, 0x200F,
                           0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF, 0x061C, 0x00AD])


class RoomError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def clean(text: str) -> str:
    return unicodedata.normalize("NFC", str(text)).translate(INVISIBLE)


def iso(t: float | None) -> str | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> str:
    return "rk_" + secrets.token_urlsafe(32)


def may_spawn_ligand(author: dict) -> bool:
    """A future `@ligand:<project>` wake starts a ligand session, which spends money and runs code;
    only admin and moderators may trigger it (Mica's review, item 11). Recorded per message now,
    enforced by the ligand waker when it exists."""
    return RANK[author["role"]] >= RANK["moderator"]


def mentions_in(text: str) -> list[str]:
    bare = CODE.sub(" ", text)
    return list(dict.fromkeys(m.lower() for m in MENTION.findall(bare)))


class Rooms:
    def __init__(self, db: DB, clock=time.time):
        self.db, self.clock = db, clock

    # -- members and auth ------------------------------------------------------

    def auth(self, key: str | None) -> dict:
        if not key:
            raise RoomError(401, "no key (Authorization: Bearer <key>)")
        row = self.db.one("SELECT * FROM members WHERE key_hash = ? AND removed_at IS NULL", (key_hash(key),))
        if not row:
            raise RoomError(401, "unknown or revoked key")
        return dict(row)

    def still_valid(self, member: dict) -> bool:
        """For long-lived streams: is the key this member authenticated with still theirs?"""
        row = self.db.one("SELECT key_hash, removed_at FROM members WHERE id = ?", (member["id"],))
        return bool(row) and row["removed_at"] is None and row["key_hash"] == member["key_hash"]

    def _new_member(self, name, kind, role, *, principal=None, model=None, harness=None, with_key=True):
        name = str(name or "").strip().lower()
        if not NAME.match(name) or name in RESERVED:
            raise RoomError(400, "name: lowercase letter first, then letters, digits or '-', up to 32; not a reserved word")
        if self.db.one("SELECT 1 FROM members WHERE name = ?", (name,)):
            raise RoomError(409, f"the name {name!r} is taken")
        key = new_key() if with_key else None
        mid = self.db.x(
            "INSERT INTO members (name, kind, role, model, harness, principal, key_hash, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (name, kind, role, _field(model), _field(harness), _field(principal), key and key_hash(key), self.clock()))
        self._event("member.created", None, mid, data={"name": name, "kind": kind, "role": role})
        return mid, key

    def bootstrap(self, name: str, kind: str = "human") -> str:
        """The first admin. Refuses once anyone exists, so it can't be used to mint a second admin."""
        with self.db.tx():
            if self.db.one("SELECT 1 FROM members"):
                raise RoomError(409, "already bootstrapped")
            _, key = self._new_member(name, kind, "admin")
        return key

    def member_view(self, m, *, full=False) -> dict:
        m = dict(m)
        out = {"id": m["id"], "name": m["name"], "display": m["name"] + (" (removed)" if m["removed_at"] else ""),
               "kind": m["kind"], "role": m["role"], "removed": m["removed_at"] is not None}
        if m["kind"] == "agent":
            out.update(model=m["model"], harness=m["harness"], principal=m["principal"])
        if full:
            out["wake_policy"] = json.loads(m["wake_policy"])
            out["created_at"] = iso(m["created_at"])
        return out

    def me(self, me: dict) -> dict:
        return self.member_view(me, full=True)

    def members(self, me: dict) -> list[dict]:
        rows = self.db.q("SELECT * FROM members ORDER BY id")
        if me["role"] == "guest":       # a guest sees the people it shares channels with
            seen = {r["member_id"] for r in self.db.q(
                "SELECT cm2.member_id FROM channel_members cm1 JOIN channel_members cm2 USING (channel_id) "
                "WHERE cm1.member_id = ?", (me["id"],))} | {me["id"]}
            rows = [r for r in rows if r["id"] in seen]
        return [self.member_view(r) for r in rows]

    def update_profile(self, me: dict, body: dict) -> dict:
        sets = {}
        for k in ("model", "harness"):          # principal is set by whoever invited, not self-declared
            if k in body:
                sets[k] = _field(body[k])
        if "wake_policy" in body:
            try:
                sets["wake_policy"] = json.dumps(W.normalise(body["wake_policy"]))
            except (ValueError, json.JSONDecodeError) as e:
                raise RoomError(400, str(e))
        if sets:
            self.db.x(f"UPDATE members SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ?", (*sets.values(), me["id"]))
        return self.me(dict(self.db.one("SELECT * FROM members WHERE id = ?", (me["id"],))))

    def _member(self, name: str) -> dict:
        row = self.db.one("SELECT * FROM members WHERE name = ?", (str(name).lower().lstrip("@"),))
        if not row:
            raise RoomError(404, f"no member {name!r}")
        return dict(row)

    def _outranks(self, me: dict, target: dict, what: str):
        """Admin may act on anyone but itself; a moderator only on members and guests."""
        if target["id"] == me["id"]:
            raise RoomError(400, f"can't {what} yourself")
        if me["role"] == "admin":
            return
        if me["role"] == "moderator" and RANK[target["role"]] < RANK["moderator"]:
            return
        raise RoomError(403, f"you can't {what} a {target['role']}")

    def remove_member(self, me: dict, name: str) -> dict:
        """Kick: the key stops working at once (the next request fails; streams close, see web.py),
        the member leaves every channel, pending wakes are cancelled. History stays, shown as (removed)."""
        _need(me, "moderator", "remove members")
        t = self._member(name)
        self._outranks(me, t, "remove")
        if t["removed_at"]:
            raise RoomError(409, f"{t['name']} is already removed")
        with self.db.tx():
            now = self.clock()
            self.db.x("UPDATE members SET removed_at = ?, key_hash = NULL WHERE id = ?", (now, t["id"]))
            self.db.x("DELETE FROM channel_members WHERE member_id = ?", (t["id"],))
            self.db.x("UPDATE wakes SET status = 'cancelled' WHERE member_id = ? AND status = 'pending'", (t["id"],))
            self._event("member.removed", None, me["id"], data={"member": t["name"]})
        return self.member_view(self.db.one("SELECT * FROM members WHERE id = ?", (t["id"],)))

    def set_role(self, me: dict, name: str, role: str) -> dict:
        _need(me, "admin", "change roles")
        if role not in RANK:
            raise RoomError(400, f"role must be one of {', '.join(RANK)}")
        t = self._member(name)
        self._outranks(me, t, "change the role of")
        if t["removed_at"]:
            raise RoomError(409, "removed members have no role to change")
        with self.db.tx():
            self.db.x("UPDATE members SET role = ? WHERE id = ?", (role, t["id"]))
            self._event("member.role", None, me["id"], data={"member": t["name"], "from": t["role"], "to": role})
        return self.member_view(self.db.one("SELECT * FROM members WHERE id = ?", (t["id"],)))

    def rotate_key(self, me: dict, name: str | None = None) -> str:
        """Anyone may rotate their own key; the admin may rotate anyone's. The old key (and any
        stream opened with it) stops working at once."""
        t = self._member(name) if name else me
        if t["id"] != me["id"]:
            _need(me, "admin", "rotate someone else's key")
        if t["removed_at"]:
            raise RoomError(409, "removed members get no key (re-adding is an open question)")
        key = new_key()
        self.db.x("UPDATE members SET key_hash = ? WHERE id = ?", (key_hash(key), t["id"]))
        with self.db.cond:
            self.db.cond.notify_all()       # streams re-check their key
        return key

    # -- invites -----------------------------------------------------------------

    def create_invite(self, me: dict, *, kind="agent", role="member", channels=(), principal=None, note="") -> dict:
        """One-time token; the newcomer's kind, role, channels and principal are fixed now and
        redeeming gives exactly that (Mica's review, item 9). Moderators may invite (the admin, 12-25)."""
        _need(me, "moderator", "invite")
        if kind not in ("human", "agent"):
            raise RoomError(400, "kind must be human or agent")
        if role not in ("member", "guest"):
            raise RoomError(400, "invites make members or guests; promotion is the admin's, afterwards")
        chans = [self._channel(c) for c in channels]
        for c in chans:
            if c["is_dm"] or c["archived_at"]:
                raise RoomError(400, f"can't invite into {c['name']}")
        if role == "guest" and not chans:
            raise RoomError(400, "a guest needs at least one channel (guests see only theirs)")
        token = "ri_" + secrets.token_urlsafe(24)
        now = self.clock()
        with self.db.tx():
            self.db.x("INSERT INTO invites (token_hash, kind, role, principal, channels, note, created_by, created_at, expires_at) "
                      "VALUES (?,?,?,?,?,?,?,?,?)",
                      (key_hash(token), kind, role, _field(principal), json.dumps([c["id"] for c in chans]),
                       clean(note)[:TOPIC_MAX], me["id"], now, now + INVITE_DAYS * 86400))
        return {"token": token, "kind": kind, "role": role, "principal": principal,
                "channels": [c["name"] for c in chans], "expires_at": iso(now + INVITE_DAYS * 86400)}

    def list_invites(self, me: dict) -> list[dict]:
        _need(me, "moderator", "see invites")
        return [{"id": r["id"], "kind": r["kind"], "role": r["role"], "principal": r["principal"], "note": r["note"],
                 "created_by": r["created_by"], "expires_at": iso(r["expires_at"]), "used_at": iso(r["used_at"])}
                for r in self.db.q("SELECT * FROM invites ORDER BY id DESC LIMIT 100")]

    def redeem_invite(self, token: str, name: str, *, model=None, harness=None) -> dict:
        """No key needed (the token is the credential). Returns the new member and its key, once."""
        with self.db.tx():
            inv = self.db.one("SELECT * FROM invites WHERE token_hash = ?", (key_hash(str(token or "")),))
            now = self.clock()
            # one answer for every failure, so the endpoint doesn't tell a guesser which tokens exist
            if not inv or inv["used_at"] is not None or inv["expires_at"] <= now:
                raise RoomError(403, "invite not valid (unknown, used or expired)")
            mid, key = self._new_member(name, inv["kind"], inv["role"], principal=inv["principal"],
                                        model=model if inv["kind"] == "agent" else None,
                                        harness=harness if inv["kind"] == "agent" else None)
            self.db.x("UPDATE invites SET used_at = ?, used_by = ? WHERE id = ?", (now, mid, inv["id"]))
            for cid in json.loads(inv["channels"]):
                self._add_to_channel(cid, mid, mid, "member.joined")
        m = dict(self.db.one("SELECT * FROM members WHERE id = ?", (mid,)))
        return {"member": self.member_view(m, full=True), "key": key}

    # -- channels ------------------------------------------------------------------

    def _channel(self, ref) -> dict:
        ref = str(ref).lstrip("#")
        row = self.db.one("SELECT * FROM channels WHERE id = ?", (int(ref),)) if ref.isdigit() else \
            self.db.one("SELECT * FROM channels WHERE name = ?", (ref.lower(),))
        if not row:
            raise RoomError(404, f"no channel {ref!r}")
        return dict(row)

    def _in(self, cid: int, mid: int):
        return self.db.one("SELECT * FROM channel_members WHERE channel_id = ? AND member_id = ?", (cid, mid))

    def can_read(self, me: dict, ch: dict) -> bool:
        """Admin reads everything (members are told so, as with letters). Otherwise: channels you're
        in, plus open (non-DM) channels if you're more than a guest."""
        if me["role"] == "admin" or self._in(ch["id"], me["id"]):
            return True
        return not ch["is_dm"] and ch["visibility"] == "open" and me["role"] != "guest"

    def readable_ids(self, me: dict) -> list[int]:
        if me["role"] == "admin":
            return [r["id"] for r in self.db.q("SELECT id FROM channels")]
        extra = "" if me["role"] == "guest" else " OR (is_dm = 0 AND visibility = 'open')"
        return [r["id"] for r in self.db.q(
            f"SELECT id FROM channels WHERE id IN (SELECT channel_id FROM channel_members WHERE member_id = ?){extra}",
            (me["id"],))]

    def _readable(self, me: dict, ref) -> dict:
        ch = self._channel(ref)
        if not self.can_read(me, ch):
            raise RoomError(404, f"no channel {str(ref)!r}")     # 404, not 403: don't confirm it exists
        return ch

    def channel_view(self, ch: dict, me: dict | None = None) -> dict:
        out = {"id": ch["id"], "name": ch["name"], "topic": ch["topic"], "visibility": ch["visibility"],
               "is_dm": bool(ch["is_dm"]), "quiet": bool(ch["quiet"]), "archived": ch["archived_at"] is not None,
               "members": [r["name"] for r in self.db.q(
                   "SELECT m.name FROM channel_members cm JOIN members m ON m.id = cm.member_id WHERE cm.channel_id = ? "
                   "ORDER BY m.name", (ch["id"],))]}
        if me:
            cm = self._in(ch["id"], me["id"])
            out["joined"] = bool(cm)
            if cm:
                out.update(read_seq=cm["read_seq"], wake=cm["wake"], follow=bool(cm["follow"]))
        return out

    def channels(self, me: dict, include_archived=False) -> list[dict]:
        ids = self.readable_ids(me)
        rows = self.db.q(f"SELECT * FROM channels WHERE id IN ({','.join('?' * len(ids))}) ORDER BY is_dm, name", ids) if ids else []
        return [self.channel_view(dict(r), me) for r in rows if include_archived or r["archived_at"] is None]

    def create_channel(self, me: dict, name: str, topic: str = "", visibility: str = "open") -> dict:
        _need(me, "moderator", "create channels")
        name = str(name or "").lower().lstrip("#")
        if not CHANNEL.match(name):
            raise RoomError(400, "channel name: lowercase letters, digits, '-' or '_', up to 40")
        if visibility not in ("open", "invite"):
            raise RoomError(400, "visibility must be open or invite")
        if self.db.one("SELECT 1 FROM channels WHERE name = ?", (name,)):
            raise RoomError(409, f"#{name} exists")
        with self.db.tx():
            cid = self.db.x("INSERT INTO channels (name, topic, visibility, created_by, created_at) VALUES (?,?,?,?,?)",
                            (name, clean(topic)[:TOPIC_MAX], visibility, me["id"], self.clock()))
            self._event("channel.created", cid, me["id"], data={"name": name})
            self._add_to_channel(cid, me["id"], me["id"], "member.joined")
        return self.channel_view(self._channel(cid), me)

    def archive_channel(self, me: dict, ref) -> dict:
        _need(me, "admin", "archive channels")
        ch = self._channel(ref)
        if ch["is_dm"]:
            raise RoomError(400, "DMs aren't archived")
        with self.db.tx():
            self.db.x("UPDATE channels SET archived_at = ? WHERE id = ?", (self.clock(), ch["id"]))
            self._event("channel.archived", ch["id"], me["id"])
        return self.channel_view(self._channel(ch["id"]), me)

    def set_quiet(self, me: dict, ref, quiet: bool) -> dict:
        _need(me, "moderator", "set a channel quiet")
        ch = self._channel(ref)
        with self.db.tx():
            self.db.x("UPDATE channels SET quiet = ? WHERE id = ?", (int(bool(quiet)), ch["id"]))
            self._event("channel.quiet", ch["id"], me["id"], data={"quiet": bool(quiet)})
        return self.channel_view(self._channel(ch["id"]), me)

    def join(self, me: dict, ref) -> dict:
        ch = self._channel(ref)
        if me["role"] == "guest" or ch["is_dm"] or ch["visibility"] != "open":
            raise RoomError(403, "you can't join that channel; ask a moderator to add you")
        if ch["archived_at"]:
            raise RoomError(409, "archived")
        with self.db.tx():
            self._add_to_channel(ch["id"], me["id"], me["id"], "member.joined")
        return self.channel_view(self._channel(ch["id"]), me)

    def leave(self, me: dict, ref) -> dict:
        ch = self._readable(me, ref)
        if ch["is_dm"]:
            raise RoomError(400, "you can't leave a DM (mute it with wake=never, follow=false)")
        if not self._in(ch["id"], me["id"]):
            raise RoomError(409, "you're not in that channel")
        with self.db.tx():
            self.db.x("DELETE FROM channel_members WHERE channel_id = ? AND member_id = ?", (ch["id"], me["id"]))
            self._event("member.left", ch["id"], me["id"])
        return self.channel_view(ch, me)

    def add_to_channel(self, me: dict, ref, name: str) -> dict:
        _need(me, "moderator", "add people to channels")
        ch, t = self._channel(ref), self._member(name)
        if ch["is_dm"] or t["removed_at"]:
            raise RoomError(400, "can't add to a DM, or add a removed member")
        with self.db.tx():
            self._add_to_channel(ch["id"], t["id"], me["id"], "member.added")
        return self.channel_view(self._channel(ch["id"]), me)

    def _add_to_channel(self, cid, mid, actor, kind):
        if self._in(cid, mid):
            return
        # start "already read" at the current end: joining shouldn't make the whole history unread
        top = self.db.one("SELECT COALESCE(max(seq), 0) AS s FROM events")["s"]
        self.db.x("INSERT INTO channel_members (channel_id, member_id, joined_at, read_seq, woken_seq) VALUES (?,?,?,?,?)",
                  (cid, mid, self.clock(), top, top))
        self._event(kind, cid, actor, data={"member": self.db.one("SELECT name FROM members WHERE id = ?", (mid,))["name"]})

    def channel_settings(self, me: dict, ref, body: dict) -> dict:
        ch = self._readable(me, ref)
        if not self._in(ch["id"], me["id"]):
            raise RoomError(409, "join the channel first")
        sets = {}
        if "wake" in body:
            try:
                sets["wake"] = W.normalise_override(body["wake"])
            except ValueError as e:
                raise RoomError(400, str(e))
        if "follow" in body:
            sets["follow"] = int(bool(body["follow"]))
        if sets:
            self.db.x(f"UPDATE channel_members SET {', '.join(k + ' = ?' for k in sets)} WHERE channel_id = ? AND member_id = ?",
                      (*sets.values(), ch["id"], me["id"]))
        return self.channel_view(ch, me)

    def dm(self, me: dict, name: str) -> dict:
        """Get or create the DM channel between me and `name`."""
        other = self._member(name)
        if other["id"] == me["id"]:
            raise RoomError(400, "no DMs with yourself")
        a, b = sorted([me["name"], other["name"]])
        dname = f"dm.{a}.{b}"
        row = self.db.one("SELECT * FROM channels WHERE name = ?", (dname,))
        if row:
            return self.channel_view(dict(row), me)
        if me["role"] == "guest":
            raise RoomError(403, "guests can't start DMs")
        if other["removed_at"]:
            raise RoomError(409, f"{other['name']} was removed")
        with self.db.tx():
            cid = self.db.x("INSERT INTO channels (name, visibility, is_dm, created_by, created_at) VALUES (?, 'invite', 1, ?, ?)",
                            (dname, me["id"], self.clock()))
            self._event("channel.created", cid, me["id"], data={"name": dname, "dm": True})
            for mid in (me["id"], other["id"]):
                self._add_to_channel(cid, mid, me["id"], "member.added")
        return self.channel_view(self._channel(cid), me)

    # -- messages --------------------------------------------------------------------

    def post(self, me: dict, ref, text: str, *, thread=None, client_id=None) -> dict:
        """Post a message. Who wrote it (id, kind, principal) comes from `me`, i.e. the key, never
        from the request. A repeated client_id from the same author returns the first message."""
        if client_id is not None:
            client_id = str(client_id)[:CLIENT_ID_MAX]
            old = self.db.one("SELECT seq FROM events WHERE kind = 'message.posted' AND actor_id = ? "
                              "AND json_extract(data, '$.client_id') = ?", (me["id"], client_id))
            if old:
                return self.message(me, old["seq"])
        text = clean(text or "").strip()
        if not text:
            raise RoomError(400, "empty message")
        if len(text) > TEXT_MAX:
            raise RoomError(400, f"message longer than {TEXT_MAX} characters")
        ch = self._readable(me, ref)
        if not self._in(ch["id"], me["id"]):
            raise RoomError(403, "join the channel first")
        if ch["archived_at"]:
            raise RoomError(409, "the channel is archived")
        names = mentions_in(text)
        at_all = bool({"all", "here"} & set(names))
        if at_all and me["role"] == "guest":
            raise RoomError(403, "guests can't use @all/@here")
        with self.db.tx():
            if thread is not None:
                parent = self.db.one("SELECT id, channel_id, thread_id FROM messages WHERE id = ?", (int(thread),))
                if not parent or parent["channel_id"] != ch["id"]:
                    raise RoomError(400, "thread parent must be a message in this channel")
                thread = parent["thread_id"] or parent["id"]      # replies to replies go to the root
            known = {r["name"]: r["id"] for r in self.db.q(
                f"SELECT id, name FROM members WHERE removed_at IS NULL AND name IN ({','.join('?' * len(names))})", names)} if names else {}
            mentions = [n for n in names if n in known]
            hops = 0 if me["kind"] == "human" else self._prev_hops(ch["id"], thread) + 1
            data = {"text": text, "thread": thread, "mentions": mentions, "hops": hops,
                    "author_kind": me["kind"], "author_principal": me["principal"]}
            if at_all:
                data["at_all"] = True
            spawns = list(dict.fromkeys(LIGAND.findall(CODE.sub(" ", text))))
            if spawns:
                data["ligand"] = {"projects": spawns, "allowed": may_spawn_ligand(me)}
            if client_id is not None:
                data["client_id"] = client_id
            seq = self._event("message.posted", ch["id"], me["id"], data=data)
            self.db.x("UPDATE events SET message_id = ? WHERE seq = ?", (seq, seq))
            if self.db.fts:
                self.db.x("INSERT INTO message_fts (rowid, text) VALUES (?, ?)", (seq, text))
            # writing in a channel means you've read it up to here
            self.db.x("UPDATE channel_members SET read_seq = ?, woken_seq = max(woken_seq, ?) WHERE channel_id = ? AND member_id = ?",
                      (seq, seq, ch["id"], me["id"]))
            self._queue_wakes(me, ch, seq, mentions, at_all and me["kind"] == "human", hops)
        return self.message(me, seq)

    def _prev_hops(self, cid, thread) -> int:
        """Hops of the latest message in the same place (the thread, or the channel's top level).
        A human message there has 0, so a human landing resets the chain (Mica's review, item 4)."""
        if thread is None:
            row = self.db.one("SELECT hops FROM messages WHERE channel_id = ? AND thread_id IS NULL ORDER BY id DESC LIMIT 1", (cid,))
        else:
            row = self.db.one("SELECT hops FROM messages WHERE id = ? OR thread_id = ? ORDER BY id DESC LIMIT 1", (thread, thread))
        return (row["hops"] or 0) if row else 0

    def _msg_view(self, r, reactions=None) -> dict:
        author = self.db.one("SELECT * FROM members WHERE id = ?", (r["author_id"],))
        deleted = r["deleted_at"] is not None
        return {"id": r["id"], "seq": r["id"], "channel": r["channel_id"], "thread": r["thread_id"],
                "author": author["name"], "author_display": author["name"] + (" (removed)" if author["removed_at"] else ""),
                "author_kind": r["author_kind"] or author["kind"],
                "text": None if deleted else r["text"], "deleted": deleted,
                "mentions": [] if deleted else json.loads(r["mentions"] or "[]"),
                "hops": r["hops"], "created_at": iso(r["created_at"]), "edited_at": iso(r["edited_at"]),
                "reactions": reactions or {}, **({"imported": json.loads(r["imported"])} if r["imported"] else {})}

    def _reactions(self, ids: list[int]) -> dict[int, dict[str, list[str]]]:
        """Folds reaction.added/removed events into {message: {emoji: [names]}}."""
        out: dict[int, dict[str, list[str]]] = {}
        if not ids:
            return out
        rows = self.db.q(f"SELECT e.kind, e.message_id, json_extract(e.data, '$.emoji') AS emoji, m.name FROM events e "
                         f"JOIN members m ON m.id = e.actor_id WHERE e.kind IN ('reaction.added', 'reaction.removed') "
                         f"AND e.message_id IN ({','.join('?' * len(ids))}) ORDER BY e.seq", ids)
        for r in rows:
            who = out.setdefault(r["message_id"], {}).setdefault(r["emoji"], [])
            if r["kind"] == "reaction.added" and r["name"] not in who:
                who.append(r["name"])
            elif r["kind"] == "reaction.removed" and r["name"] in who:
                who.remove(r["name"])
        return {m: {e: w for e, w in d.items() if w} for m, d in out.items()}

    def _views(self, rows) -> list[dict]:
        rx = self._reactions([r["id"] for r in rows])
        return [self._msg_view(r, rx.get(r["id"])) for r in rows]

    def _message_row(self, me: dict, mid) -> tuple:
        r = self.db.one("SELECT * FROM messages WHERE id = ?", (int(mid),))
        if not r:
            raise RoomError(404, "no such message")
        ch = self._channel(r["channel_id"])
        if not self.can_read(me, ch):
            raise RoomError(404, "no such message")
        return r, ch

    def message(self, me: dict, mid) -> dict:
        r, _ = self._message_row(me, mid)
        return self._views([r])[0]

    def edit(self, me: dict, mid, text: str) -> dict:
        r, ch = self._message_row(me, mid)
        if r["author_id"] != me["id"]:
            raise RoomError(403, "you can only edit your own messages")
        if r["deleted_at"] is not None:
            raise RoomError(409, "deleted")
        text = clean(text or "").strip()
        if not text or len(text) > TEXT_MAX:
            raise RoomError(400, "empty or too long")
        with self.db.tx():
            self._event("message.edited", ch["id"], me["id"], message_id=r["id"], data={"text": text})
            if self.db.fts:
                self.db.x("DELETE FROM message_fts WHERE rowid = ?", (r["id"],))
                self.db.x("INSERT INTO message_fts (rowid, text) VALUES (?, ?)", (r["id"], text))
        return self.message(me, r["id"])     # edits never wake anyone (open question in README)

    def delete(self, me: dict, mid) -> dict:
        """Own messages; the admin any; a moderator those of members and guests. The text stays in
        the event log (append-only) but is no longer served or searchable."""
        r, ch = self._message_row(me, mid)
        if r["author_id"] != me["id"]:
            author = dict(self.db.one("SELECT * FROM members WHERE id = ?", (r["author_id"],)))
            if me["role"] != "admin" and not (me["role"] == "moderator" and RANK[author["role"]] < RANK["moderator"]):
                raise RoomError(403, "you can't delete that message")
        if r["deleted_at"] is not None:
            return self.message(me, r["id"])
        with self.db.tx():
            self._event("message.deleted", ch["id"], me["id"], message_id=r["id"])
            if self.db.fts:
                self.db.x("DELETE FROM message_fts WHERE rowid = ?", (r["id"],))
        return self.message(me, r["id"])

    def react(self, me: dict, mid, emoji: str) -> dict:
        """Toggles my reaction. Never wakes anyone."""
        r, ch = self._message_row(me, mid)
        emoji = clean(emoji or "").strip()
        if not emoji or len(emoji) > 16 or any(c.isspace() for c in emoji):
            raise RoomError(400, "emoji: 1..16 characters, no spaces")
        if not self._in(ch["id"], me["id"]):
            raise RoomError(403, "join the channel first")
        mine = me["name"] in self._reactions([r["id"]]).get(r["id"], {}).get(emoji, [])
        with self.db.tx():
            self._event("reaction.removed" if mine else "reaction.added", ch["id"], me["id"], message_id=r["id"], data={"emoji": emoji})
        return self.message(me, r["id"])

    def read(self, me: dict, ref, *, after_seq=None, before=None, limit=50, thread=None, mark=True) -> dict:
        """Messages in a channel, oldest first. after_seq: those after it (paging forward);
        otherwise the latest `limit` (before: older than that id). Reading advances read_seq."""
        ch = self._readable(me, ref)
        limit = max(1, min(int(limit), LIST_MAX))
        where, args = ["channel_id = ?"], [ch["id"]]
        if thread is not None:
            where.append("(id = ? OR thread_id = ?)")
            args += [int(thread), int(thread)]
        if after_seq is not None:
            rows = self.db.q(f"SELECT * FROM messages WHERE {' AND '.join(where)} AND id > ? ORDER BY id LIMIT ?",
                             (*args, int(after_seq), limit))
        else:
            if before is not None:
                where.append("id < ?")
                args.append(int(before))
            rows = self.db.q(f"SELECT * FROM messages WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
                             (*args, limit))[::-1]
        msgs = self._views(rows)
        if mark and rows:
            self._mark_read(me, ch["id"], rows[-1]["id"])
        return {"channel": self.channel_view(ch, me), "messages": msgs,
                "next_after_seq": rows[-1]["id"] if rows else after_seq, "more": len(rows) == limit}

    def _mark_read(self, me, cid, seq):
        self.db.x("UPDATE channel_members SET read_seq = max(read_seq, ?), woken_seq = max(woken_seq, ?) "
                  "WHERE channel_id = ? AND member_id = ?", (seq, seq, cid, me["id"]))

    def inbox(self, me: dict, limit=50) -> dict:
        """Unread messages in channels I follow (and all DMs), whatever my wake setting: passive
        awareness without a turn being started (Mica's review, item 2). Marks them read."""
        out = []
        for cm in self.db.q("SELECT cm.*, c.name, c.is_dm FROM channel_members cm JOIN channels c ON c.id = cm.channel_id "
                            "WHERE cm.member_id = ? AND (cm.follow = 1 OR c.is_dm = 1) ORDER BY c.name", (me["id"],)):
            rows = self.db.q("SELECT * FROM messages WHERE channel_id = ? AND id > ? AND author_id != ? "
                             "AND deleted_at IS NULL ORDER BY id LIMIT ?", (cm["channel_id"], cm["read_seq"], me["id"], int(limit)))
            if rows:
                out.append({"channel": cm["name"], "is_dm": bool(cm["is_dm"]), "messages": self._views(rows)})
                self._mark_read(me, cm["channel_id"], rows[-1]["id"])
        return {"channels": out}

    def search(self, me: dict, q: str, *, channel=None, limit=30) -> list[dict]:
        q = clean(q or "").strip()
        if not q:
            raise RoomError(400, "empty query")
        ids = [self._readable(me, channel)["id"]] if channel else self.readable_ids(me)
        if not ids:
            return []
        inn = ",".join("?" * len(ids))
        limit = max(1, min(int(limit), LIST_MAX))
        if self.db.fts:
            # every word as a quoted phrase: user text never reaches FTS5's query syntax
            fq = " ".join('"' + w.replace('"', '""') + '"' for w in q.split())
            rows = self.db.q(f"SELECT m.* FROM message_fts f JOIN messages m ON m.id = f.rowid WHERE message_fts MATCH ? "
                             f"AND m.channel_id IN ({inn}) AND m.deleted_at IS NULL ORDER BY m.id DESC LIMIT ?", (fq, *ids, limit))
        else:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            rows = self.db.q(f"SELECT * FROM messages WHERE text LIKE ? ESCAPE '\\' AND channel_id IN ({inn}) "
                             f"AND deleted_at IS NULL ORDER BY id DESC LIMIT ?", (like, *ids, limit))
        return self._views(rows)

    # -- events (for SSE / long-poll) ------------------------------------------------

    def _event(self, kind, cid, actor, *, message_id=None, data=None) -> int:
        seq = self.db.x("INSERT INTO events (at, kind, channel_id, actor_id, message_id, data) VALUES (?,?,?,?,?,?)",
                        (self.clock(), kind, cid, actor, message_id, json.dumps(data or {}, ensure_ascii=False)))
        with self.db.cond:
            self.db.cond.notify_all()
        return seq

    def events(self, me: dict, after_seq: int = 0, limit: int = LIST_MAX) -> list[dict]:
        """Events I may see, after `after_seq`. Message events carry the message's *current* view
        rather than the raw log entry, so a deleted text is never served from here."""
        ids = self.readable_ids(me)
        inn = ",".join("?" * len(ids)) or "NULL"
        rows = self.db.q(f"SELECT e.*, m.name AS actor FROM events e LEFT JOIN members m ON m.id = e.actor_id "
                         f"WHERE e.seq > ? AND (e.channel_id IN ({inn}) OR e.channel_id IS NULL) ORDER BY e.seq LIMIT ?",
                         (int(after_seq), *ids, max(1, min(int(limit), LIST_MAX))))
        out = []
        for r in rows:
            ev = {"seq": r["seq"], "at": iso(r["at"]), "kind": r["kind"], "channel": r["channel_id"], "actor": r["actor"]}
            if r["message_id"]:
                ev["message"] = self.message(me, r["message_id"])
                if r["kind"].startswith("reaction."):
                    ev["emoji"] = json.loads(r["data"]).get("emoji")
            else:
                ev["data"] = json.loads(r["data"])
            out.append(ev)
        return out

    def wait_events(self, me: dict, after_seq: int, timeout: float, alive=lambda: True) -> list[dict]:
        """Long-poll: returns as soon as there is something, or [] after `timeout` seconds."""
        end = time.monotonic() + timeout
        while True:
            evs = self.events(me, after_seq)
            left = end - time.monotonic()
            if evs or left <= 0 or not alive():
                return evs
            with self.db.cond:
                self.db.cond.wait(min(left, 5))

    # -- wakes ------------------------------------------------------------------------

    def _queue_wakes(self, author: dict, ch: dict, seq: int, mentions: list[str], at_all: bool, hops: int):
        """Called inside post()'s transaction. Decides who is woken; applies the guards."""
        if ch["quiet"]:
            return
        now = self.clock()
        rows = self.db.q("SELECT m.*, cm.wake AS ch_wake, cm.woken_seq FROM channel_members cm JOIN members m ON m.id = cm.member_id "
                         "WHERE cm.channel_id = ? AND m.kind = 'agent' AND m.removed_at IS NULL AND m.id != ?",
                         (ch["id"], author["id"]))
        for m in rows:
            if m["woken_seq"] >= seq:
                continue
            w = W.wish(json.loads(m["wake_policy"]), m["ch_wake"], is_dm=bool(ch["is_dm"]), channel_name=ch["name"])
            why = W.reasons(w, is_dm=bool(ch["is_dm"]), mentioned=m["name"] in mentions, at_all=at_all)
            if not why:
                continue
            if author["kind"] == "agent" and hops >= HOP_LIMIT:
                self._insert_wake(m["id"], why, seq, w.digest_min, now, status="suppressed", note="hops")
                continue
            self._enqueue(m["id"], why, seq, w.digest_min, now)
        # Mentioned agents who aren't in the channel are not woken: they may not be able to read
        # it, and joining is their choice. (Open question in README.)

    def _enqueue(self, mid, why, seq, digest_min, now):
        digest = digest_min is not None
        # Debounce: a wake nobody has fetched yet takes in the new message instead of a second wake.
        open_ = self.db.one("SELECT * FROM wakes WHERE member_id = ? AND status = 'pending' AND fetched_at IS NULL "
                            "AND digest = ? ORDER BY id DESC LIMIT 1", (mid, int(digest)))
        if open_:
            ids = json.loads(open_["message_ids"]) + [seq]
            reasons = list(dict.fromkeys(json.loads(open_["reasons"]) + why))
            self.db.x("UPDATE wakes SET message_ids = ?, reasons = ? WHERE id = ?", (json.dumps(ids), json.dumps(reasons), open_["id"]))
            return
        recent = self.db.one("SELECT count(*) AS n FROM wakes WHERE member_id = ? AND status IN ('pending', 'acked', 'read') "
                             "AND created_at > ?", (mid, now - RATE_WINDOW))["n"]
        if recent >= RATE_N:
            self._insert_wake(mid, why, seq, digest_min, now, status="suppressed", note="rate")
            return
        self._insert_wake(mid, why, seq, digest_min, now)

    def _insert_wake(self, mid, reasons, seq, digest_min, now, status="pending", note=None):
        due = now + (digest_min * 60 if digest_min is not None else DEBOUNCE)
        self.db.x("INSERT INTO wakes (member_id, reasons, message_ids, digest, status, why, created_at, due_at) VALUES (?,?,?,?,?,?,?,?)",
                  (mid, json.dumps(reasons), json.dumps([seq]), int(digest_min is not None), status, note, now, due))

    def wakes(self, me: dict) -> list[dict]:
        """Due wakes for my waker. Pointer-only (Mica's review, item 3): which channels, who, which
        seqs, never the text, so a waker can't be steered by message bodies. A wake whose messages
        I've all read already is dropped (status 'read'). Fetching closes the wake to new messages;
        ack it once delivered."""
        now = self.clock()
        out = []
        with self.db.tx():
            for w in self.db.q("SELECT * FROM wakes WHERE member_id = ? AND status = 'pending' AND due_at <= ? ORDER BY id",
                               (me["id"], now)):
                ids = json.loads(w["message_ids"])
                rows = self.db.q(f"SELECT m.id, m.channel_id, c.name AS channel, a.name AS author, cm.read_seq FROM messages m "
                                 f"JOIN channels c ON c.id = m.channel_id JOIN members a ON a.id = m.author_id "
                                 f"LEFT JOIN channel_members cm ON cm.channel_id = m.channel_id AND cm.member_id = ? "
                                 f"WHERE m.id IN ({','.join('?' * len(ids))}) AND m.deleted_at IS NULL ORDER BY m.id", (me["id"], *ids))
                unread = [r for r in rows if r["read_seq"] is not None and r["id"] > r["read_seq"]]
                if not unread:
                    self.db.x("UPDATE wakes SET status = 'read', acked_at = ? WHERE id = ?", (now, w["id"]))
                    continue
                self.db.x("UPDATE wakes SET fetched_at = COALESCE(fetched_at, ?) WHERE id = ?", (now, w["id"]))
                per = {}
                for r in unread:
                    p = per.setdefault(r["channel"], {"channel": r["channel"], "from": [], "first_seq": r["id"], "last_seq": r["id"], "count": 0})
                    p["count"] += 1
                    p["last_seq"] = r["id"]
                    if r["author"] not in p["from"]:
                        p["from"].append(r["author"])
                    self.db.x("UPDATE channel_members SET woken_seq = max(woken_seq, ?) WHERE channel_id = ? AND member_id = ?",
                              (r["id"], r["channel_id"], me["id"]))
                suppressed = self.db.one("SELECT count(*) AS n FROM wakes WHERE member_id = ? AND status = 'suppressed' AND id < ? "
                                         "AND id > COALESCE((SELECT max(id) FROM wakes WHERE member_id = ? AND status = 'acked'), 0)",
                                         (me["id"], w["id"], me["id"]))["n"]
                parts = [f"{p['count']} new in {_label(p['channel'], me['name'])} from {', '.join(p['from'])} "
                         f"(seq {p['first_seq']}..{p['last_seq']})" for p in per.values()]
                summary = "[pewter] " + "; ".join(parts) + ", run 'room inbox'"
                if suppressed:
                    summary += f" ({suppressed} earlier wake(s) held back by loop guards)"
                out.append({"id": w["id"], "reasons": json.loads(w["reasons"]), "digest": bool(w["digest"]),
                            "channels": list(per.values()), "suppressed_before": suppressed, "summary": summary,
                            "created_at": iso(w["created_at"])})
        return out

    def ack_wakes(self, me: dict, ids: list[int]) -> int:
        ids = [int(i) for i in ids][:LIST_MAX]
        if not ids:
            return 0
        with self.db.tx():
            n = self.db.conn.execute(f"UPDATE wakes SET status = 'acked', acked_at = ? WHERE member_id = ? AND status = 'pending' "
                                     f"AND id IN ({','.join('?' * len(ids))})", (self.clock(), me["id"], *ids)).rowcount
        return n

    def wake_log(self, me: dict, limit=50) -> list[dict]:
        """Every wake row for me, suppressed ones included: for seeing what the guards did."""
        return [{"id": r["id"], "status": r["status"], "why": r["why"], "reasons": json.loads(r["reasons"]),
                 "messages": json.loads(r["message_ids"]), "created_at": iso(r["created_at"])}
                for r in self.db.q("SELECT * FROM wakes WHERE member_id = ? ORDER BY id DESC LIMIT ?", (me["id"], int(limit)))]


def _label(channel: str, me: str) -> str:
    if channel.startswith("dm."):
        a, b = channel[3:].split(".", 1)
        return "DM with " + (b if a == me else a)
    return "#" + channel


def _need(me: dict, role: str, what: str):
    if RANK[me["role"]] < RANK[role]:
        raise RoomError(403, f"only a{'n' if role[0] in 'aeiou' else ''} {role} or higher can {what}")


def _field(v):
    return None if v in (None, "") else clean(v).strip()[:FIELD_MAX]
