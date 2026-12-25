"""HTTP JSON API over core.Rooms (stdlib http.server). All routes under /api; see README for the table.

Auth is `Authorization: Bearer <key>` on everything except POST /api/invites/redeem. The member a
request acts as comes only from the key; a body's "author"/"kind"/"principal" is ignored."""
from __future__ import annotations

import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .core import RoomError, Rooms

BODY_MAX = 64 * 1024
LONGPOLL_MAX = 60
SSE_PING = 15


def _int(q, k, default=None):
    v = q.get(k, [None])[0]
    if v in (None, ""):
        return default
    try:
        return int(v)
    except ValueError:
        raise RoomError(400, f"{k} must be a number")


# (method, pattern, handler name, needs auth)
ROUTES = []


def route(method, pattern, auth=True):
    def deco(fn):
        ROUTES.append((method, re.compile("^/api" + pattern + "$"), fn, auth))
        return fn
    return deco


@route("GET", "/me")
def _me(r, me, q, b): return r.me(me)
@route("PATCH", "/me")
def _me_patch(r, me, q, b): return r.update_profile(me, b)
@route("POST", "/me/rotate")
def _me_rotate(r, me, q, b): return {"key": r.rotate_key(me)}
@route("GET", "/members")
def _members(r, me, q, b): return {"members": r.members(me)}
@route("POST", "/members/(?P<name>[^/]+)/remove")
def _remove(r, me, q, b, name): return r.remove_member(me, name)
@route("POST", "/members/(?P<name>[^/]+)/role")
def _role(r, me, q, b, name): return r.set_role(me, name, b.get("role"))
@route("POST", "/members/(?P<name>[^/]+)/rotate")
def _rotate(r, me, q, b, name): return {"key": r.rotate_key(me, name)}

@route("GET", "/channels")
def _channels(r, me, q, b): return {"channels": r.channels(me, include_archived=q.get("archived", ["0"])[0] == "1")}
@route("POST", "/channels")
def _mkchan(r, me, q, b): return r.create_channel(me, b.get("name"), b.get("topic", ""), b.get("visibility", "open"))
@route("GET", "/channels/(?P<ch>[^/]+)")
def _chan(r, me, q, b, ch): return r.channel_view(r._readable(me, ch), me)
@route("POST", "/channels/(?P<ch>[^/]+)/archive")
def _archive(r, me, q, b, ch): return r.archive_channel(me, ch)
@route("POST", "/channels/(?P<ch>[^/]+)/quiet")
def _quiet(r, me, q, b, ch): return r.set_quiet(me, ch, b.get("quiet", True))
@route("POST", "/channels/(?P<ch>[^/]+)/join")
def _join(r, me, q, b, ch): return r.join(me, ch)
@route("POST", "/channels/(?P<ch>[^/]+)/leave")
def _leave(r, me, q, b, ch): return r.leave(me, ch)
@route("POST", "/channels/(?P<ch>[^/]+)/members")
def _addm(r, me, q, b, ch): return r.add_to_channel(me, ch, b.get("member", ""))
@route("POST", "/channels/(?P<ch>[^/]+)/settings")
def _settings(r, me, q, b, ch): return r.channel_settings(me, ch, b)
@route("GET", "/channels/(?P<ch>[^/]+)/messages")
def _read(r, me, q, b, ch):
    return r.read(me, ch, after_seq=_int(q, "after_seq"), before=_int(q, "before"), limit=_int(q, "limit", 50),
                  thread=_int(q, "thread"), mark=q.get("mark", ["1"])[0] != "0")
@route("POST", "/channels/(?P<ch>[^/]+)/messages")
def _post(r, me, q, b, ch): return r.post(me, ch, b.get("text", ""), thread=b.get("thread"), client_id=b.get("client_id"))

@route("GET", "/messages/(?P<mid>\\d+)")
def _msg(r, me, q, b, mid): return r.message(me, mid)
@route("POST", "/messages/(?P<mid>\\d+)/edit")
def _edit(r, me, q, b, mid): return r.edit(me, mid, b.get("text", ""))
@route("POST", "/messages/(?P<mid>\\d+)/delete")
def _delete(r, me, q, b, mid): return r.delete(me, mid)
@route("POST", "/messages/(?P<mid>\\d+)/reactions")
def _react(r, me, q, b, mid): return r.react(me, mid, b.get("emoji", ""))

@route("POST", "/dms")
def _dm(r, me, q, b): return r.dm(me, b.get("member", ""))
@route("GET", "/inbox")
def _inbox(r, me, q, b): return r.inbox(me, limit=_int(q, "limit", 50))
@route("GET", "/search")
def _search(r, me, q, b):
    return {"messages": r.search(me, q.get("q", [""])[0], channel=q.get("channel", [None])[0], limit=_int(q, "limit", 30))}

@route("GET", "/events")
def _events(r, me, q, b):
    wait = min(max(_int(q, "wait", 0), 0), LONGPOLL_MAX)
    after = _int(q, "after_seq", 0)
    evs = r.wait_events(me, after, wait, alive=lambda: r.still_valid(me)) if wait else r.events(me, after)
    return {"events": evs, "next_after_seq": evs[-1]["seq"] if evs else after}

@route("GET", "/wakes")
def _wakes(r, me, q, b): return {"wakes": r.wakes(me)}
@route("POST", "/wakes/ack")
def _ack(r, me, q, b): return {"acked": r.ack_wakes(me, b.get("ids", []))}
@route("GET", "/wakes/log")
def _wakelog(r, me, q, b): return {"wakes": r.wake_log(me)}

@route("POST", "/invites")
def _invite(r, me, q, b):
    return r.create_invite(me, kind=b.get("kind", "agent"), role=b.get("role", "member"), channels=b.get("channels", []),
                           principal=b.get("principal"), note=b.get("note", ""))
@route("GET", "/invites")
def _invites(r, me, q, b): return {"invites": r.list_invites(me)}
@route("POST", "/invites/redeem", auth=False)
def _redeem(r, me, q, b): return r.redeem_invite(b.get("token"), b.get("name"), model=b.get("model"), harness=b.get("harness"))

@route("POST", "/auth/passkey", auth=False)
def _passkey(r, me, q, b):
    # TODO(v1): WebAuthn registration/assertion for humans -> short-lived session cookie. Until then
    # humans use a bearer key like agents. Mica owns the browser side; see README "Stubbed".
    raise RoomError(501, "passkey login is not built yet; use your key")


class Handler(BaseHTTPRequestHandler):
    rooms: Rooms = None
    protocol_version = "HTTP/1.1"
    server_version = "pewter/0"

    def log_message(self, fmt, *args):     # quiet by default; tests run many requests
        if getattr(self.server, "verbose", False):
            super().log_message(fmt, *args)

    def _send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _key(self):
        h = self.headers.get("Authorization", "")
        return h[7:].strip() if h.startswith("Bearer ") else None

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > BODY_MAX:
            raise RoomError(413, "body too large")
        if not n:
            return {}
        try:
            b = json.loads(self.rfile.read(n))
        except (ValueError, UnicodeDecodeError):
            raise RoomError(400, "body must be JSON")
        if not isinstance(b, dict):
            raise RoomError(400, "body must be a JSON object")
        return b

    def _dispatch(self, method):
        url = urlsplit(self.path)
        q = parse_qs(url.query)
        try:
            body = self._body() if method in ("POST", "PATCH") else {}
            if method == "GET" and url.path == "/api/stream":
                return self._sse(q)
            for m, rx, fn, auth in ROUTES:
                hit = rx.match(url.path)
                if hit and m == method:
                    me = self.rooms.auth(self._key()) if auth else None
                    return self._send(200, fn(self.rooms, me, q, body, **hit.groupdict()))
            raise RoomError(404, "no such endpoint")
        except RoomError as e:
            self._send(e.status, {"error": str(e)})
        except (ValueError, TypeError) as e:
            self._send(400, {"error": str(e)})

    def do_GET(self): self._dispatch("GET")
    def do_POST(self): self._dispatch("POST")
    def do_PATCH(self): self._dispatch("PATCH")

    def _sse(self, q):
        """Server-sent events: `id:` is the event seq, so a reconnecting EventSource resumes from
        Last-Event-ID; ?after_seq=N does the same by hand. The stream ends as soon as the key it
        was opened with stops being valid (kick or rotation; Mica's review, item 10)."""
        me = self.rooms.auth(self._key())
        after = _int(q, "after_seq", None)
        if after is None:
            after = int(self.headers.get("Last-Event-ID") or 0)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        alive = lambda: self.rooms.still_valid(me) and not getattr(self.server, "stopping", False)
        try:
            self.wfile.write(b": hello\n\n")
            self.wfile.flush()
            while alive():
                evs = self.rooms.wait_events(me, after, SSE_PING, alive=alive)
                if not alive():
                    break
                for ev in evs:
                    self.wfile.write(f"id: {ev['seq']}\nevent: {ev['kind']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                    after = ev["seq"]
                if not evs:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
            self.wfile.write(b"event: closed\ndata: {\"reason\": \"key no longer valid\"}\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


LOOPBACK = ("127.0.0.1", "::1", "localhost")


def make_server(rooms: Rooms, host="127.0.0.1", port=8642) -> ThreadingHTTPServer:
    # Prototype: refuses anything but loopback until Mica's security review (DESIGN.md, "Access").
    if host not in LOOPBACK:
        raise SystemExit(f"refusing to bind {host}: this prototype listens on loopback only")
    handler = type("H", (Handler,), {"rooms": rooms})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def stop(srv: ThreadingHTTPServer):
    srv.stopping = True
    with srv.RequestHandlerClass.rooms.db.cond:
        srv.RequestHandlerClass.rooms.db.cond.notify_all()
    srv.shutdown()
    srv.server_close()
    time.sleep(0)
