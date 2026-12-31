"""A tiny in-memory Matrix homeserver for tests: only the Client-Server endpoints Pewter uses,
with just enough semantics (membership, state, account data, receipts, long-poll /sync,
appservice identity assertion and `ts`). Listens on 127.0.0.1 only. Not a model of a real
server's edge cases: things it doesn't do are listed in the README's test section."""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

SERVER = "pewter.test"


class Fake:
    def __init__(self):
        self.tokens: dict[str, str] = {}         # access token -> user id
        self.as_tokens: set[str] = set()         # appservice tokens: may act as any user (?user_id=)
        self.rooms: dict[str, dict] = {}
        self.aliases: dict[str, str] = {}
        self.stream: list[tuple] = []            # ("room", room, ev) | ("acct", user, room|None, ev) | ("rcpt", room, ev)
        self.acct: dict[tuple, dict] = {}        # (user, room|None, type) -> content
        self.txns: dict[tuple, str] = {}
        self.cond = threading.Condition()
        self.n = 0
        self.searches: list[dict] = []
        self.media: dict[str, tuple[bytes, str, str | None]] = {}     # media id -> (bytes, content type, filename)
        self.max_upload = 25 * 1024 * 1024

    # -- helpers used by tests directly --------------------------------------------

    def user(self, name: str, token: str | None = None) -> tuple[str, str]:
        uid, tok = f"@{name}:{SERVER}", token or f"tok_{name}"
        self.tokens[tok] = uid
        return uid, tok

    def _emit(self, room, etype, sender, content, state_key=None, ts=None):
        with self.cond:
            self.n += 1
            ev = {"event_id": f"${self.n}", "type": etype, "sender": sender, "content": content, "room_id": room,
                  "origin_server_ts": ts if ts is not None else int(time.time() * 1000)}
            if state_key is not None:
                ev["state_key"] = state_key
                self.rooms[room]["state"][(etype, state_key)] = ev
            self.rooms[room]["events"].append(ev)
            self.stream.append(("room", room, ev))
            self.cond.notify_all()
            return ev

    def create(self, creator, name=None, alias=None, invite=(), is_direct=False, power=None, creation_content=None,
               body=None):
        with self.cond:
            self.n += 1
            rid = f"!r{self.n}:{SERVER}"
            self.rooms[rid] = {"members": set(), "invited": set(), "events": [], "state": {}, "create_body": body or {}}
        # room version 12, Continuwuity's default: the creator is in the create event, not in `users`
        self._emit(rid, "m.room.create", creator, {"creator": creator, "room_version": "12", **(creation_content or {})}, "")
        self._member(rid, creator, "join")
        self._emit(rid, "m.room.power_levels", creator, {"users": power or {creator: 100}, "users_default": 0}, "")
        if name:
            self._emit(rid, "m.room.name", creator, {"name": name}, "")
        if alias:
            full = f"#{alias}:{SERVER}"
            self.aliases[full] = rid
            self._emit(rid, "m.room.canonical_alias", creator, {"alias": full}, "")
        for u in invite:
            self._member(rid, u, "invite", is_direct=is_direct, sender=creator)
        return rid

    def _member(self, rid, user, membership, is_direct=False, sender=None):
        r = self.rooms[rid]
        if membership == "join":
            r["members"].add(user)
            r["invited"].discard(user)
        elif membership == "invite":
            r["invited"].add(user)
        c = {"membership": membership}
        if is_direct:
            c["is_direct"] = True
        self._emit(rid, "m.room.member", sender or user, c, user)

    def join(self, rid, user):
        self._member(rid, user, "join")

    def say(self, rid, user, body, **extra):
        return self._emit(rid, "m.room.message", user, {"msgtype": "m.text", "body": body, **extra})

    def set_acct(self, user, room, etype, content):
        with self.cond:
            self.acct[(user, room, etype)] = content
            self.stream.append(("acct", user, room, {"type": etype, "content": content}))
            self.cond.notify_all()

    def receipt(self, rid, user, eid):
        with self.cond:
            self.stream.append(("rcpt", rid, {"type": "m.receipt", "content": {eid: {"m.read": {user: {"ts": 1}}}}}))
            self.cond.notify_all()

    # -- sync -----------------------------------------------------------------------

    def sync(self, user, since, timeout_ms):
        end = time.monotonic() + timeout_ms / 1000
        with self.cond:
            if since is None:
                return self._initial(user)
            pos = int(since)
            while True:
                out = self._since(user, pos)
                left = end - time.monotonic()
                if out["rooms"]["join"] or out["rooms"]["invite"] or out["account_data"]["events"] or left <= 0:
                    return out
                self.cond.wait(left)

    def _room_blob(self):
        return {"timeline": {"events": [], "limited": False}, "state": {"events": []}, "account_data": {"events": []},
                "ephemeral": {"events": []}, "summary": {}}

    def _invite_blob(self, rid, user):
        """Stripped state for an invite, as a server sends it: no event ids or timestamps."""
        st = self.rooms[rid]["state"]
        keep = [st.get((t, "")) for t in ("m.room.create", "m.room.name", "m.room.canonical_alias")] + [st.get(("m.room.member", user))]
        return {"invite_state": {"events": [{k: e[k] for k in ("type", "state_key", "sender", "content")} for e in keep if e]}}

    def _initial(self, user):
        join, invite = {}, {}
        for rid, r in self.rooms.items():
            if user in r["invited"]:
                invite[rid] = self._invite_blob(rid, user)
            if user in r["members"]:
                b = self._room_blob()
                b["state"]["events"] = list(r["state"].values())
                b["timeline"]["events"] = r["events"][-50:]
                b["summary"]["m.joined_member_count"] = len(r["members"])
                b["account_data"]["events"] = [{"type": t, "content": c} for (u, rm, t), c in self.acct.items() if u == user and rm == rid]
                join[rid] = b
        glob = [{"type": t, "content": c} for (u, rm, t), c in self.acct.items() if u == user and rm is None]
        return {"next_batch": str(len(self.stream)), "rooms": {"join": join, "invite": invite}, "account_data": {"events": glob}}

    def _since(self, user, pos):
        join, invite, glob = {}, {}, []
        for item in self.stream[pos:]:
            if item[0] == "room":
                _, rid, ev = item
                r = self.rooms[rid]
                about_me = ev["type"] == "m.room.member" and ev.get("state_key") == user
                if about_me and ev["content"].get("membership") == "invite" and user not in r["members"]:
                    invite[rid] = self._invite_blob(rid, user)
                elif user in r["members"] or about_me:
                    b = join.setdefault(rid, self._room_blob())
                    b["timeline"]["events"].append(ev)
                    b["summary"]["m.joined_member_count"] = len(r["members"])
            elif item[0] == "acct" and item[1] == user:
                if item[2] is None:
                    glob.append(item[3])
                elif user in self.rooms[item[2]]["members"]:
                    join.setdefault(item[2], self._room_blob())["account_data"]["events"].append(item[3])
            elif item[0] == "rcpt" and user in self.rooms[item[1]]["members"]:
                join.setdefault(item[1], self._room_blob())["ephemeral"]["events"].append(item[2])
        return {"next_batch": str(len(self.stream)), "rooms": {"join": join, "invite": invite}, "account_data": {"events": glob}}


class Handler(BaseHTTPRequestHandler):
    fake: Fake = None
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply_bytes(self, code, data, ctype, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def media(self, method, url, qs):
        """Media repo: POST /_matrix/media/v3/upload and the authenticated (spec v1.11)
        GET /_matrix/client/v1/media/download/{server}/{id}[/{name}]. Legacy unauthenticated
        /_matrix/media/v3/download is off, as on Pewter."""
        F = self.fake
        n = int(self.headers.get("Content-Length") or 0)
        if n > F.max_upload:
            return self.err(413, "M_TOO_LARGE", "too large")
        data = self.rfile.read(n) if n else b""
        if (self.headers.get("Authorization") or "")[7:] not in F.tokens:
            return self.err(401, "M_MISSING_TOKEN", "media needs a token")
        p = unquote(url.path)
        if p == "/_matrix/media/v3/upload" and method == "POST":
            with F.cond:
                F.n += 1
                mid = f"m{F.n}"
            F.media[mid] = (data, self.headers.get("Content-Type") or "application/octet-stream", qs.get("filename"))
            return self.reply(200, {"content_uri": f"mxc://{SERVER}/{mid}"})
        m = re.fullmatch(r"/_matrix/client/v1/media/download/([^/]+)/([^/]+)(?:/[^/]+)?", p)
        if m and method == "GET":
            if m.group(1) != SERVER or m.group(2) not in F.media:
                return self.err(404, "M_NOT_FOUND", "no media")
            data, ctype, name = F.media[m.group(2)]
            return self.reply_bytes(200, data, ctype, name)
        return self.err(404, "M_UNRECOGNIZED", f"fake server has no {method} {p}")

    def reply(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def err(self, code, errcode, msg):
        self.reply(code, {"errcode": errcode, "error": msg})

    def handle_any(self, method):
        F = self.fake
        url = urlsplit(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not url.path.startswith("/_matrix/client/v3/"):
            return self.media(method, url, qs)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else {}
        tok = (self.headers.get("Authorization") or "")[7:]
        p = unquote(url.path)
        if not p.startswith("/_matrix/client/v3/"):
            return self.err(404, "M_UNRECOGNIZED", "no")
        p = p[len("/_matrix/client/v3"):]
        if tok in F.as_tokens:
            me, is_as = qs.get("user_id"), True
            if not me and p == "/register" and method == "POST":
                me = f"@job:{SERVER}"
            if not me:
                return self.err(400, "M_MISSING_PARAM", "appservice needs user_id")
        elif tok in F.tokens:
            me, is_as = F.tokens[tok], False
        else:
            return self.err(401, "M_UNKNOWN_TOKEN", "bad token")
        route = lambda pat: re.fullmatch(pat, p)

        def room_ok(rid):
            if rid not in F.rooms:
                self.err(404, "M_NOT_FOUND", "no room")
                return False
            if me not in F.rooms[rid]["members"]:
                self.err(403, "M_FORBIDDEN", "not in room")
                return False
            return True

        if p == "/register" and method == "POST":
            if not is_as or body.get("type") != "m.login.application_service":
                return self.err(403, "M_FORBIDDEN", "registration disabled")
            uname = str(body.get("username") or "").strip()
            if not uname:
                return self.err(400, "M_INVALID_USERNAME", "missing username")
            uid = f"@{uname}:{SERVER}"
            if uid in set(F.tokens.values()) | getattr(F, "as_users", set()):
                return self.err(400, "M_USER_IN_USE", "user in use")
            F.as_users = getattr(F, "as_users", set()) | {uid}
            return self.reply(200, {"user_id": uid})
        if (m := route(r"/profile/([^/]+)/displayname")) and method == "PUT":
            uid = m.group(1)
            if uid != me:
                return self.err(403, "M_FORBIDDEN", "not yours")
            F.profiles = getattr(F, "profiles", {})
            F.profiles[uid] = str(body.get("displayname") or "")
            for r in F.rooms.values():
                if uid in r["members"]:
                    F._member(next(k for k, v in F.rooms.items() if v is r), uid, "join")
            return self.reply(200, {})
        if (m := route(r"/rooms/([^/]+)/leave")) and method == "POST":
            rid = m.group(1)
            if not room_ok(rid):
                return
            F.rooms[rid]["members"].discard(me)
            F._member(rid, me, "leave")
            return self.reply(200, {})
        if p == "/account/whoami":
            return self.reply(200, {"user_id": me})
        if p == "/sync":
            return self.reply(200, F.sync(me, qs.get("since"), int(qs.get("timeout", 0))))
        if p == "/joined_rooms":
            return self.reply(200, {"joined_rooms": [r for r, x in F.rooms.items() if me in x["members"]]})
        if m := route(r"/directory/room/(.+)"):
            rid = F.aliases.get(m.group(1))
            return self.reply(200, {"room_id": rid}) if rid else self.err(404, "M_NOT_FOUND", "no alias")
        if p == "/createRoom" and method == "POST":
            rid = F.create(me, body.get("name"), body.get("room_alias_name"), body.get("invite", []), body.get("is_direct", False),
                           (body.get("power_level_content_override") or {}).get("users"), body.get("creation_content"), body)
            return self.reply(200, {"room_id": rid})
        if (m := route(r"/join/(.+)")) and method == "POST":
            rid = F.aliases.get(m.group(1), m.group(1))
            if rid not in F.rooms or me not in F.rooms[rid]["invited"] | F.rooms[rid]["members"]:
                return self.err(403, "M_FORBIDDEN", "not invited")
            F.join(rid, me)
            return self.reply(200, {"room_id": rid})
        if (m := route(r"/rooms/([^/]+)/invite")) and method == "POST":
            if not room_ok(m.group(1)):
                return
            F._member(m.group(1), body["user_id"], "invite", sender=me)
            return self.reply(200, {})
        if m := route(r"/rooms/([^/]+)/send/([^/]+)/([^/]+)"):
            rid, etype, txn = m.groups()
            if not room_ok(rid):
                return
            key = (me, txn)
            if key not in F.txns:
                ts = int(qs["ts"]) if is_as and "ts" in qs else None
                F.txns[key] = F._emit(rid, etype, me, body, ts=ts)["event_id"]
            return self.reply(200, {"event_id": F.txns[key]})
        if (m := route(r"/rooms/([^/]+)/state")) and method == "GET":
            if not room_ok(m.group(1)):
                return
            return self.reply(200, list(F.rooms[m.group(1)]["state"].values()))
        if m := route(r"/rooms/([^/]+)/state/([^/]+)/?(.*)"):
            rid, etype, sk = m.groups()
            if not room_ok(rid):
                return
            if method == "PUT":
                return self.reply(200, {"event_id": F._emit(rid, etype, me, body, sk)["event_id"]})
            ev = F.rooms[rid]["state"].get((etype, sk))
            return self.reply(200, ev["content"]) if ev else self.err(404, "M_NOT_FOUND", "no state")
        if m := route(r"/rooms/([^/]+)/joined_members"):
            if not room_ok(m.group(1)):
                return
            return self.reply(200, {"joined": {u: {"display_name": u[1:].split(":")[0]} for u in F.rooms[m.group(1)]["members"]}})
        if m := route(r"/rooms/([^/]+)/messages"):
            rid = m.group(1)
            if not room_ok(rid):
                return
            evs, lim = F.rooms[rid]["events"], int(qs.get("limit", 10))
            if qs.get("dir", "b") == "b":
                start = int(qs["from"][1:]) if qs.get("from") else len(evs)
                lo = max(0, start - lim)
                return self.reply(200, {"chunk": evs[lo:start][::-1], "start": f"t{start}", "end": f"t{lo}"})
            start = int(qs["from"][1:]) if qs.get("from") else 0
            return self.reply(200, {"chunk": evs[start:start + lim], "start": f"t{start}", "end": f"t{min(len(evs), start + lim)}"})
        if m := route(r"/rooms/([^/]+)/context/(.+)"):
            rid, eid = m.groups()
            if not room_ok(rid):
                return
            ids = [e["event_id"] for e in F.rooms[rid]["events"]]
            if eid not in ids:
                return self.err(404, "M_NOT_FOUND", "no event")
            i = ids.index(eid)
            return self.reply(200, {"event": F.rooms[rid]["events"][i], "start": f"t{i}", "end": f"t{i + 1}",
                                    "events_before": [], "events_after": []})
        if (m := route(r"/rooms/([^/]+)/read_markers")) and method == "POST":
            rid = m.group(1)
            if not room_ok(rid):
                return
            if body.get("m.fully_read"):
                F.set_acct(me, rid, "m.fully_read", {"event_id": body["m.fully_read"]})
            if body.get("m.read"):
                F.receipt(rid, me, body["m.read"])
            return self.reply(200, {})
        if m := route(r"/user/([^/]+)(?:/rooms/([^/]+))?/account_data/([^/]+)"):
            uid, rid, etype = m.groups()
            if uid != me:
                return self.err(403, "M_FORBIDDEN", "not yours")
            if method == "PUT":
                F.set_acct(me, rid, etype, body)
                return self.reply(200, {})
            c = F.acct.get((me, rid, etype))
            return self.reply(200, c) if c is not None else self.err(404, "M_NOT_FOUND", "none")
        if p == "/search" and method == "POST":
            F.searches.append(body)
            crit = body["search_categories"]["room_events"]
            rooms = crit.get("filter", {}).get("rooms") or [r for r, x in F.rooms.items() if me in x["members"]]
            hits = [e for r in rooms if r in F.rooms and me in F.rooms[r]["members"] for e in F.rooms[r]["events"]
                    if e["type"] == "m.room.message" and crit["search_term"].lower() in e["content"].get("body", "").lower()]
            return self.reply(200, {"search_categories": {"room_events": {"count": len(hits), "results": [{"rank": 1, "result": e} for e in hits[::-1]]}}})
        return self.err(404, "M_UNRECOGNIZED", f"fake server has no {method} {p}")

    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")
    def do_PUT(self): self.handle_any("PUT")


def serve(fake: Fake | None = None):
    fake = fake or Fake()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (Handler,), {"fake": fake}))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return fake, srv, f"http://127.0.0.1:{srv.server_address[1]}"
