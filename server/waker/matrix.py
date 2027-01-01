"""A small Matrix Client-Server API client (stdlib urllib). Only the calls Pewter's waker, the
`pewter` CLI and the letters importer use; see tests/fake_matrix.py for the same list server-side.

`as_user`: when the token is an appservice's as_token, every request carries ?user_id=<as_user>
(identity assertion), and `send(..., ts=...)` sets the origin_server_ts (timestamp massaging,
appservices only). Both are in the CS API spec; check that the homeserver honours `ts`."""
from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

V3 = "/_matrix/client/v3"

# IPv4 first (Mica #529 item 5): pewter.intentiondense.net has A and AAAA tailnet records, and
# tin's tag:agent ACL matches the IPv4 address, so trying IPv6 first means a connect timeout.
# Process-wide on purpose (urllib resolves through socket.getaddrinfo); stable sort keeps the
# resolver's order within each family. Installed once even if bin/pewter does the same.
_sys_getaddrinfo = socket.getaddrinfo


def getaddrinfo_v4_first(*args, **kwargs):
    return sorted(_sys_getaddrinfo(*args, **kwargs), key=lambda ai: ai[0] != socket.AF_INET)


getaddrinfo_v4_first.pewter_v4_first = True
if not getattr(socket.getaddrinfo, "pewter_v4_first", False):
    socket.getaddrinfo = getaddrinfo_v4_first


def pewter_room_defaults(admin: str, moderators) -> dict:
    """createRoom fields every shared Pewter room needs (nix/bootstrap.md step 5, Mica #517/#529):
    the admin as an additional v12 creator (so a moderator-created room can't outrank her) and
    the full power-level override (Continuwuity has no server-wide default; each top-level key
    replaces the default wholesale, so `events` must be complete). Drop creation_content when
    the admin herself creates the room. Kept in step by hand with bin/pewter room_defaults()."""
    return {
        "creation_content": {"additional_creators": [admin]},
        "power_level_content_override": {
            "users_default": 0, "events_default": 0, "state_default": 50,
            "invite": 50, "kick": 50, "ban": 50, "redact": 50,
            "notifications": {"room": 50},
            "users": {**{m: 50 for m in moderators}, admin: 100},
            "events": {
                "m.room.power_levels": 100, "m.room.server_acl": 100, "m.room.tombstone": 100,
                "m.room.encryption": 100, "m.room.history_visibility": 100, "m.room.join_rules": 100,
                "m.room.name": 50, "m.room.topic": 50, "m.room.avatar": 50, "m.room.pinned_events": 50,
                "net.intentiondense.pewter.quiet": 50,
                "m.reaction": 0, "m.room.redaction": 0, "m.poll.response": 0, "org.matrix.msc3381.poll.response": 0,
            },
        },
    }


class MatrixError(Exception):
    def __init__(self, status: int, errcode: str, msg: str):
        super().__init__(f"{status} {errcode}: {msg}")
        self.status, self.errcode = status, errcode


def q(s: str) -> str:
    return urllib.parse.quote(str(s), safe="")


class Matrix:
    def __init__(self, homeserver: str, token: str, as_user: str | None = None, timeout: float = 60):
        self.hs = homeserver.rstrip("/")
        self.token, self.as_user, self.timeout = token, as_user, timeout
        self._user_id = as_user

    def call(self, method: str, path: str, body=None, params: dict | None = None, timeout: float | None = None):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        if self.as_user:
            params["user_id"] = self.as_user
        url = self.hs + V3 + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                    return json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                try:
                    err = json.loads(e.read() or b"{}")
                except ValueError:
                    err = {}
                if e.code == 429 and attempt < 3:      # rate limited: the server says how long to wait
                    time.sleep(min(err.get("retry_after_ms", 1000) / 1000, 10))
                    continue
                raise MatrixError(e.code, err.get("errcode", "M_UNKNOWN"), err.get("error", e.reason)) from None
            except http.client.HTTPException as e:
                # a response cut off mid-body or a garbled status line (homeserver restart) is not an
                # OSError; unmapped it escaped every caller's handler and killed the waker's sync thread
                raise OSError(f"bad HTTP response from {self.hs}: {e!r}") from None

    # -- identity -----------------------------------------------------------------

    @property
    def user_id(self) -> str:
        if not self._user_id:
            self._user_id = self.call("GET", "/account/whoami")["user_id"]
        return self._user_id

    @property
    def server_name(self) -> str:
        return self.user_id.split(":", 1)[1]

    # -- sync -----------------------------------------------------------------------

    def sync(self, since: str | None = None, timeout_ms: int = 30000, filter_: dict | None = None) -> dict:
        return self.call("GET", "/sync", params={"since": since, "timeout": timeout_ms if since else 0,
                                                  "filter": json.dumps(filter_) if filter_ else None},
                         timeout=timeout_ms / 1000 + 30)

    # -- rooms ------------------------------------------------------------------------

    def resolve(self, ref: str) -> str:
        """!id stays; #alias:server is looked up; a bare name or #name gets this user's server."""
        if ref.startswith("!"):
            return ref
        alias = ref if ref.startswith("#") else "#" + ref
        if ":" not in alias:
            alias += ":" + self.server_name
        return self.call("GET", f"/directory/room/{q(alias)}")["room_id"]

    def joined_rooms(self) -> list[str]:
        return self.call("GET", "/joined_rooms")["joined_rooms"]

    def joined_members(self, room: str) -> dict:
        return self.call("GET", f"/rooms/{q(room)}/joined_members")["joined"]

    def create_room(self, **body) -> str:
        return self.call("POST", "/createRoom", body)["room_id"]

    def invite(self, room: str, user: str):
        return self.call("POST", f"/rooms/{q(room)}/invite", {"user_id": user})

    def join(self, room: str) -> str:
        return self.call("POST", f"/join/{q(room)}", {})["room_id"]

    def state(self, room: str, etype: str, key: str = ""):
        try:
            return self.call("GET", f"/rooms/{q(room)}/state/{q(etype)}/{q(key)}")
        except MatrixError as e:
            if e.status == 404:
                return None
            raise

    def put_state(self, room: str, etype: str, content: dict, key: str = ""):
        return self.call("PUT", f"/rooms/{q(room)}/state/{q(etype)}/{q(key)}", content)

    # -- events -------------------------------------------------------------------------

    def send(self, room: str, content: dict, etype: str = "m.room.message", txn: str | None = None, ts: int | None = None) -> str:
        """txn: reuse the same id to make a retry idempotent (the server dedupes per token)."""
        txn = txn or uuid.uuid4().hex
        return self.call("PUT", f"/rooms/{q(room)}/send/{q(etype)}/{q(txn)}", content, params={"ts": ts})["event_id"]

    def messages(self, room: str, *, from_: str | None = None, direction: str = "b", limit: int = 20) -> dict:
        return self.call("GET", f"/rooms/{q(room)}/messages", params={"from": from_, "dir": direction, "limit": limit})

    def context(self, room: str, event_id: str, limit: int = 0) -> dict:
        return self.call("GET", f"/rooms/{q(room)}/context/{q(event_id)}", params={"limit": limit})

    def read_markers(self, room: str, event_id: str):
        """Moves both the fully-read marker and the public read receipt. The waker treats either as
        'read up to here' and drops wakes for anything at or before it."""
        return self.call("POST", f"/rooms/{q(room)}/read_markers", {"m.fully_read": event_id, "m.read": event_id})

    def search(self, term: str, rooms: list[str] | None = None, limit: int = 20) -> dict:
        crit = {"search_term": term, "order_by": "recent", "filter": {"limit": limit}}
        if rooms:
            crit["filter"]["rooms"] = rooms
        return self.call("POST", "/search", {"search_categories": {"room_events": crit}})

    # -- account data -------------------------------------------------------------------

    def account_data(self, etype: str, room: str | None = None) -> dict | None:
        path = f"/user/{q(self.user_id)}" + (f"/rooms/{q(room)}" if room else "") + f"/account_data/{q(etype)}"
        try:
            return self.call("GET", path)
        except MatrixError as e:
            if e.status == 404:
                return None
            raise

    def set_account_data(self, etype: str, content: dict, room: str | None = None):
        path = f"/user/{q(self.user_id)}" + (f"/rooms/{q(room)}" if room else "") + f"/account_data/{q(etype)}"
        return self.call("PUT", path, content)
