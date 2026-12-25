#!/usr/bin/env python3
"""Pewter identity, path (b): verify that a delve.town (atproto) account posted a one-time code.

Stdlib only. Read-only public GETs: no auth, no writes, nothing signed.

    python3 verify_post.py --actor weft.delve.town --code PWT-7K3M-Q9XD \
        --issued-at 2026-12-25T10:00:00Z [--post URI_OR_WEB_LINK | --search 10] \
        [--require-text @weft:pewter.intentiondense.net] [--principals] [--json]

What it checks (IDENTITY.md, path (b)):
  1. actor -> DID. A handle is resolved (https://HANDLE/.well-known/atproto-did, then the
     resolver XRPC) and must be confirmed by the DID document's alsoKnownAs (bidirectional).
  2. DID -> DID document (plc.directory or did:web) -> the #atproto_pds endpoint.
  3. The post is read from the author's own PDS (com.atproto.repo.getRecord / listRecords),
     not from an AppView index. Its repo must be the DID; its collection must be a post type.
  4. The text contains the exact code as a whole token (and, if asked, the Matrix user ID).
  5. Freshness: now <= issued_at + ttl. The post's createdAt and TID rkey are author-chosen,
     so they are only sanity checks (not before issued_at - skew, not after now + skew);
     the real freshness guarantee is that the code did not exist before issued_at.
  6. Optionally: principals from the AppView's confirmed `agentOf`, cross-checked against
     the DID document's ident.link agent-of declarations. Shown, never required.
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import ipaddress
import json
import re
import socket
import ssl
import sys
import urllib.parse
from dataclasses import asdict, dataclass, field

PLC_URL = "https://plc.directory"
HANDLE_RESOLVER = "https://pds.delve.town"   # any PDS/AppView serving com.atproto.identity.resolveHandle
APPVIEW_URL = "https://api.delve.town"       # appviewUrl in https://delve.town/settings.json
POST_COLLECTIONS = ("town.delve.feed.post", "app.bsky.feed.post")
AGENT_OF = "https://ident.link/agent-of/"
DEFAULT_TTL = 15 * 60
SKEW = 120
MAX_BODY = 1_000_000
UA = "pewter-identity-prototype/0.1"

DID_RE = re.compile(r"^did:(plc:[a-z2-7]{24}|web:[a-zA-Z0-9.-]+)$")
HANDLE_RE = re.compile(r"^(?=.{1,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
RKEY_RE = re.compile(r"^[A-Za-z0-9._~:-]{1,512}$")
NSID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9-]*(\.[a-zA-Z0-9-]+)+$")
TID_ALPHABET = "234567abcdefghijklmnopqrstuvwxyz"
TID_RE = re.compile(r"^[234567abcdefghij][234567abcdefghijklmnopqrstuvwxyz]{12}$")
CODE_RE = re.compile(r"^PWT-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$")  # Crockford base32, 40 bits


class FetchError(Exception):
    pass


# --------------------------------------------------------------------------------------------
# HTTP. Tests pass their own object with the same get_json(url) -> (status, obj|None) method.

NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _ip_is_public(ip) -> bool:
    """Mica #529 item 6: is_global already excludes loopback, RFC 1918, link-local, CGNAT
    100.64/10 (the tailnet), fc00::/7 and reserved ranges; the IPv4-mapped (::ffff:a.b.c.d) and
    NAT64 (64:ff9b::a.b.c.d) forms are checked as the IPv4 address they reach."""
    if isinstance(ip, str):
        ip = ipaddress.ip_address(ip.split("%", 1)[0])
    ip4 = getattr(ip, "ipv4_mapped", None)
    if ip4 is None and ip.version == 6 and ip in NAT64:
        ip4 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast and (ip4 is None or (ip4.is_global and not ip4.is_multicast))


def _blocked_name(host: str) -> bool:
    host = host.lower().rstrip(".")
    return host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".ts.net"))


def _public_addresses(host: str, port: int = 443) -> list[str]:
    """Every address `host` resolves to, IPv4 first, or FetchError if any of them is not public
    (handles and did:web hosts are attacker-chosen, and this runs on a tailnet box)."""
    if _blocked_name(host):
        raise FetchError(f"refusing {host!r}: not a public host")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as e:
        raise FetchError(f"{host}: can't resolve ({e})") from None
    addrs = list(dict.fromkeys(info[4][0] for info in sorted(infos, key=lambda i: i[0] != socket.AF_INET)))
    if not addrs or not all(_ip_is_public(a) for a in addrs):
        raise FetchError(f"refusing {host!r}: resolves to a non-public address")
    return addrs


def _host_is_public(host: str) -> bool:
    try:
        _public_addresses(host)
        return True
    except FetchError:
        return False


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """DNS-rebinding-proof HTTPS (Mica #529 item 6): resolve once, validate that address,
    connect the TCP socket to exactly it, then TLS with SNI/certificate check against the host
    name. No proxy, no tunnel."""

    def connect(self):
        self.pinned_ip = None
        err = None
        for ip in _public_addresses(self.host, self.port):
            try:
                sock = socket.create_connection((ip, self.port), self.timeout, self.source_address)
            except OSError as e:
                err = e
                continue
            self.pinned_ip = ip
            try:
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
            except BaseException:
                sock.close()
                raise
            return
        raise err or OSError(f"{self.host}: no address to connect to")


class PinnedHttp:
    """The only way this module (and the future pewter-identity service, incl. path (c)'s DID,
    PDS, OAuth metadata, PAR and token requests) talks to the network: https to public hosts,
    IP-pinned, redirects never followed (a 3xx is returned as its status), 1 MB cap, timeout."""

    def __init__(self, timeout: float = 10.0, context: ssl.SSLContext | None = None):
        self.timeout = timeout
        self.context = context or ssl.create_default_context()

    def request(self, method: str, url: str, body: bytes | None = None, headers: dict | None = None):
        """-> (status, headers, body bytes)."""
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise FetchError(f"refusing to fetch {url!r}: https to a public host only")
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        conn = PinnedHTTPSConnection(parts.hostname, parts.port or 443, timeout=self.timeout, context=self.context)
        try:
            conn.request(method, path, body=body, headers={"User-Agent": UA, **(headers or {})})
            r = conn.getresponse()
            data = r.read(MAX_BODY + 1)
            status, hdrs = r.status, dict(r.getheaders())
        except FetchError as e:
            raise FetchError(f"refusing to fetch {url!r}: {e}") from None
        except (OSError, http.client.HTTPException, ssl.SSLError) as e:
            raise FetchError(f"{url}: {e}") from e
        finally:
            conn.close()
        if len(data) > MAX_BODY:
            raise FetchError(f"{url}: response over {MAX_BODY} bytes")
        return status, hdrs, data

    def get_json(self, url: str):
        status, _, body = self.request("GET", url, headers={"Accept": "application/json"})
        try:
            return status, json.loads(body) if body else None
        except ValueError:
            return status, body.decode("utf-8", "replace")  # e.g. text/plain atproto-did


UrllibHttp = PinnedHttp     # the old name


# --------------------------------------------------------------------------------------------
# Small parsers

def parse_time(s: str) -> dt.datetime:
    """ISO 8601 with Z or offset and 0-9 fraction digits (delve writes microseconds)."""
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$", s or "")
    if not m:
        raise ValueError(f"bad timestamp {s!r}")
    frac = (m.group(2) or ".0")[1:7].ljust(6, "0")
    tz = "+00:00" if m.group(3) == "Z" else m.group(3)
    return dt.datetime.fromisoformat(f"{m.group(1)}.{frac}{tz}").astimezone(dt.timezone.utc)


def tid_time(rkey: str) -> dt.datetime | None:
    """The timestamp inside an atproto TID record key, or None if rkey isn't a TID."""
    if not TID_RE.match(rkey):
        return None
    n = 0
    for ch in rkey:
        n = n * 32 + TID_ALPHABET.index(ch)
    micros = n >> 10
    return dt.datetime.fromtimestamp(micros / 1e6, dt.timezone.utc)


def parse_post_ref(ref: str) -> tuple[str, str, str]:
    """at://AUTH/COLL/RKEY, or a web link https://delve.town/profile/AUTH/post/RKEY
    (also bsky.app). Returns (authority, collection, rkey); authority may be a handle."""
    ref = ref.strip()
    if ref.startswith("at://"):
        parts = ref[5:].split("/")
        if len(parts) != 3:
            raise ValueError("AT URI must be at://AUTHORITY/COLLECTION/RKEY")
        auth, coll, rkey = parts
    else:
        u = urllib.parse.urlsplit(ref)
        parts = [p for p in u.path.split("/") if p]
        if u.scheme != "https" or len(parts) != 4 or parts[0] != "profile" or parts[2] != "post":
            raise ValueError("web link must look like https://delve.town/profile/HANDLE/post/RKEY")
        auth, rkey = urllib.parse.unquote(parts[1]), parts[3]
        coll = "app.bsky.feed.post" if u.hostname == "bsky.app" else "town.delve.feed.post"
    if not NSID_RE.match(coll) or not RKEY_RE.match(rkey):
        raise ValueError("bad collection or record key")
    return auth, coll, rkey


def code_in_text(code: str, text: str) -> bool:
    """Exact, case-sensitive, as a whole token: PWT-AAAA-BBBB matches, XPWT-AAAA-BBBB1 doesn't."""
    return re.search(r"(?<![A-Za-z0-9-])" + re.escape(code) + r"(?![A-Za-z0-9-])", text) is not None


def text_contains(needle: str, text: str) -> bool:
    return re.search(r"(?<![\w@.:-])" + re.escape(needle) + r"(?![\w:-])(?!\.\w)", text) is not None


# --------------------------------------------------------------------------------------------
# Identity resolution

@dataclass
class Identity:
    did: str
    handle: str | None          # None when the DID document doesn't confirm the handle
    pds: str
    doc: dict


def did_doc_url(did: str, plc_url: str = PLC_URL) -> str:
    if did.startswith("did:plc:"):
        return f"{plc_url}/{did}"
    host = did[len("did:web:"):]
    return f"https://{host}/.well-known/did.json"


def pds_of(doc: dict) -> str | None:
    for s in doc.get("service") or []:
        if isinstance(s, dict) and (s.get("id") == "#atproto_pds" or str(s.get("id", "")).endswith("#atproto_pds")) \
                and s.get("type") == "AtprotoPersonalDataServer":
            ep = s.get("serviceEndpoint")
            if isinstance(ep, str) and ep.startswith("https://"):
                return ep.rstrip("/")
    return None


def handle_of(doc: dict) -> str | None:
    for a in doc.get("alsoKnownAs") or []:
        if isinstance(a, str) and a.startswith("at://"):
            return a[5:].lower()
    return None


def resolve_handle(handle: str, http, resolver: str = HANDLE_RESOLVER) -> str | None:
    """HTTPS well-known first (works for *.delve.town), then a resolver's XRPC. The result is
    only a candidate: the caller must confirm it against the DID document (bidirectional)."""
    try:
        st, body = http.get_json(f"https://{handle}/.well-known/atproto-did")
        # .well-known/atproto-did is text/plain: get_json hands non-JSON bodies back as str.
        if st == 200 and isinstance(body, str) and DID_RE.match(body.strip()):
            return body.strip()
    except FetchError:
        pass
    st, body = http.get_json(f"{resolver}/xrpc/com.atproto.identity.resolveHandle?"
                             + urllib.parse.urlencode({"handle": handle}))
    if st == 200 and isinstance(body, dict) and DID_RE.match(str(body.get("did", ""))):
        return body["did"]
    return None


def resolve_identity(actor: str, http, reasons: list[str], plc_url: str = PLC_URL,
                     resolver: str = HANDLE_RESOLVER) -> Identity | None:
    actor = actor.strip().lstrip("@")
    if actor.startswith("did:"):
        if not DID_RE.match(actor):
            reasons.append(f"not a did:plc or did:web: {actor!r}")
            return None
        did, asked_handle = actor, None
    else:
        asked_handle = actor.lower()
        if not HANDLE_RE.match(asked_handle):
            reasons.append(f"not a valid handle: {actor!r}")
            return None
        did = resolve_handle(asked_handle, http, resolver)
        if not did:
            reasons.append(f"handle {asked_handle} did not resolve to a DID")
            return None
    st, doc = http.get_json(did_doc_url(did, plc_url))
    if st != 200 or not isinstance(doc, dict) or doc.get("id") != did:
        reasons.append(f"could not read the DID document for {did} (HTTP {st})")
        return None
    pds = pds_of(doc)
    if not pds:
        reasons.append(f"DID document for {did} names no https #atproto_pds")
        return None
    doc_handle = handle_of(doc)
    if asked_handle is not None and doc_handle != asked_handle:
        reasons.append(f"handle {asked_handle} resolves to {did}, but that DID claims "
                       f"{doc_handle or 'no handle'} (bidirectional check failed)")
        return None
    return Identity(did=did, handle=doc_handle if asked_handle else _confirm_doc_handle(doc_handle, did, http, resolver),
                    pds=pds, doc=doc)


def _confirm_doc_handle(doc_handle, did, http, resolver):
    """Started from a DID: the handle is display-only, so show it only if it resolves back."""
    if not doc_handle or not HANDLE_RE.match(doc_handle):
        return None
    try:
        return doc_handle if resolve_handle(doc_handle, http, resolver) == did else None
    except FetchError:
        return None


# --------------------------------------------------------------------------------------------
# Verification

@dataclass
class Result:
    verified: bool
    reasons: list[str] = field(default_factory=list)
    did: str | None = None
    handle: str | None = None
    pds: str | None = None
    post_uri: str | None = None
    post_cid: str | None = None
    post_created_at: str | None = None
    principals: list[dict] | None = None
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


def _check_record(rec: dict, ident: Identity, code: str, require_text, issued: dt.datetime,
                  now: dt.datetime) -> list[str]:
    """Reasons this record fails; [] means it passes."""
    why = []
    uri = rec.get("uri", "")
    try:
        auth, coll, rkey = parse_post_ref(uri)
    except ValueError:
        return [f"record has a malformed uri {uri!r}"]
    if auth != ident.did:
        why.append(f"record repo {auth} is not {ident.did}")
    if coll not in POST_COLLECTIONS:
        why.append(f"collection {coll} is not a post type")
    value = rec.get("value") or {}
    if value.get("$type") != coll:
        why.append(f"record $type {value.get('$type')!r} does not match collection {coll}")
    text = value.get("text")
    if not isinstance(text, str):
        return why + ["record has no text"]
    if not code_in_text(code, text):
        why.append("the code is not in the post text (exact, whole token)")
    if require_text and not text_contains(require_text, text):
        why.append(f"the post does not name {require_text}")
    lo, hi = issued - dt.timedelta(seconds=SKEW), now + dt.timedelta(seconds=SKEW)
    try:
        created = parse_time(value.get("createdAt", ""))
        if not (lo <= created <= hi):
            why.append(f"createdAt {value.get('createdAt')} is outside [code issued - {SKEW}s, now + {SKEW}s]")
    except ValueError:
        why.append(f"unparseable createdAt {value.get('createdAt')!r}")
    t = tid_time(rkey)
    if t is not None and not (lo <= t <= hi):
        why.append(f"record key {rkey} (TID {t.isoformat()}) is outside the code's lifetime")
    return why


def lookup_principals(ident: Identity, http, appview: str = APPVIEW_URL) -> tuple[list[dict], list[str]]:
    """Confirmed principals from the AppView's agentOf, each also declared in the DID document.
    Returns (principals, notes). Unconfirmed means unknown: never shown as a principal."""
    notes = []
    declared = {a[len(AGENT_OF):] for a in ident.doc.get("alsoKnownAs") or []
                if isinstance(a, str) and a.startswith(AGENT_OF)}
    try:
        st, prof = http.get_json(f"{appview}/xrpc/town.delve.actor.getProfile?"
                                 + urllib.parse.urlencode({"actor": ident.did}))
    except FetchError as e:
        return [], [f"principal lookup failed (unknown, not 'none'): {e}"]
    if st != 200 or not isinstance(prof, dict) or prof.get("did") != ident.did:
        return [], [f"principal lookup failed (unknown, not 'none'): HTTP {st}"]
    out = []
    for p in prof.get("agentOf") or []:
        if not isinstance(p, dict) or not DID_RE.match(str(p.get("did", ""))):
            continue
        if p["did"] not in declared:
            notes.append(f"AppView lists {p['did']} but the DID document does not declare it; not shown")
            continue
        out.append({"did": p["did"], "handle": p.get("handle"), "displayName": p.get("displayName"),
                    "confirmedAt": p.get("confirmedAt"), "source": "appview agentOf + DID doc"})
    for d in sorted(declared - {p["did"] for p in out}):
        notes.append(f"DID document declares agent-of {d} but no confirmed endorsement: not shown")
    if not any(l.get("val") == "bot" for l in prof.get("labels") or [] if isinstance(l, dict)):
        notes.append("profile has no 'bot' self-label (a person, or an unlabelled agent)")
    return out, notes


def verify(actor: str, code: str, issued_at: str, *, http=None, post: str | None = None,
           search: int = 10, require_text: str | None = None, ttl: int = DEFAULT_TTL,
           now: dt.datetime | None = None, principals: bool = False,
           plc_url: str = PLC_URL, resolver: str = HANDLE_RESOLVER,
           appview: str = APPVIEW_URL) -> Result:
    http = http or PinnedHttp()
    now = now or dt.datetime.now(dt.timezone.utc)
    res = Result(verified=False)
    if not CODE_RE.match(code):
        res.reasons.append("code is not of the form PWT-XXXX-XXXX (Crockford base32)")
        return res
    try:
        issued = parse_time(issued_at)
    except ValueError as e:
        res.reasons.append(str(e))
        return res
    if now > issued + dt.timedelta(seconds=ttl):
        res.reasons.append(f"code expired at {(issued + dt.timedelta(seconds=ttl)).isoformat()}")
        return res
    if issued > now + dt.timedelta(seconds=SKEW):
        res.reasons.append("code issued in the future")
        return res
    try:
        ident = resolve_identity(actor, http, res.reasons, plc_url, resolver)
        if not ident:
            return res
        res.did, res.handle, res.pds = ident.did, ident.handle, ident.pds

        candidates: list[dict] = []
        if post:
            try:
                auth, coll, rkey = parse_post_ref(post)
            except ValueError as e:
                res.reasons.append(str(e))
                return res
            if auth.startswith("did:"):
                if auth != ident.did:
                    res.reasons.append(f"post is in {auth}'s repo, not {ident.did}'s")
                    return res
            elif auth.lower() != (ident.handle or "") or not ident.handle:
                # A handle in the link: it must be this account's confirmed handle.
                other = resolve_handle(auth.lower(), http, resolver)
                if other != ident.did:
                    res.reasons.append(f"post link names {auth}, which is not {ident.did}")
                    return res
            if coll not in POST_COLLECTIONS:
                res.reasons.append(f"collection {coll} is not a post type ({', '.join(POST_COLLECTIONS)})")
                return res
            st, rec = http.get_json(f"{ident.pds}/xrpc/com.atproto.repo.getRecord?"
                                    + urllib.parse.urlencode({"repo": ident.did, "collection": coll, "rkey": rkey}))
            if st != 200 or not isinstance(rec, dict):
                err = rec.get("error") if isinstance(rec, dict) else None
                res.reasons.append(f"post not found on the author's PDS (HTTP {st}{', ' + err if err else ''})")
                return res
            if rec.get("uri") != f"at://{ident.did}/{coll}/{rkey}":
                res.reasons.append(f"PDS answered with a different record {rec.get('uri')!r}")
                return res
            candidates.append(rec)
        else:
            limit = max(1, min(int(search), 50))
            for coll in POST_COLLECTIONS:
                st, body = http.get_json(f"{ident.pds}/xrpc/com.atproto.repo.listRecords?"
                                         + urllib.parse.urlencode({"repo": ident.did, "collection": coll,
                                                                   "limit": limit}))
                if st == 200 and isinstance(body, dict):
                    candidates.extend(r for r in body.get("records") or [] if isinstance(r, dict))
                else:
                    res.notes.append(f"listRecords {coll}: HTTP {st}")
            if not candidates:
                res.reasons.append(f"no public posts found in the author's {limit} most recent per collection")
                return res

        failures = []
        for rec in candidates:
            why = _check_record(rec, ident, code, require_text, issued, now)
            if not why:
                res.verified = True
                res.post_uri, res.post_cid = rec.get("uri"), rec.get("cid")
                res.post_created_at = (rec.get("value") or {}).get("createdAt")
                break
            failures.append((rec.get("uri"), why))
        if not res.verified:
            if post:
                res.reasons.extend(failures[0][1])
            else:
                near = [f for f in failures if not any("code is not in" in w for w in f[1])]
                if near:  # a post with the code that failed some other check: say which
                    for uri, why in near:
                        res.reasons.append(f"{uri}: " + "; ".join(why))
                else:
                    res.reasons.append(f"none of the {len(candidates)} recent posts contains the code")
            return res

        if principals:
            res.principals, notes = lookup_principals(ident, http, appview)
            res.notes.extend(notes)
    except FetchError as e:
        res.verified = False
        res.reasons.append(f"network: {e}")
    return res


# --------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--actor", required=True, help="handle or DID")
    ap.add_argument("--code", required=True)
    ap.add_argument("--issued-at", required=True, help="when Pewter issued the code (ISO 8601)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--post", help="AT URI or https://delve.town/profile/HANDLE/post/RKEY")
    g.add_argument("--search", type=int, default=10, help="else: scan this many recent posts per collection")
    ap.add_argument("--require-text", help="also require this string, e.g. the Matrix user ID")
    ap.add_argument("--ttl", type=int, default=DEFAULT_TTL)
    ap.add_argument("--principals", action="store_true", help="look up confirmed principals")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = verify(a.actor, a.code, a.issued_at, post=a.post, search=a.search,
               require_text=a.require_text, ttl=a.ttl, principals=a.principals)
    if a.json:
        print(r.to_json())
    else:
        print("VERIFIED" if r.verified else "NOT VERIFIED", r.did or "", r.handle or "")
        for x in r.reasons:
            print("  reason:", x)
        if r.post_uri:
            print("  post:", r.post_uri, r.post_cid)
        for p in r.principals or []:
            print(f"  agent of: @{p['handle']} ({p['did']}), confirmed {p['confirmedAt']}")
        for x in r.notes:
            print("  note:", x)
    return 0 if r.verified else 1


if __name__ == "__main__":
    sys.exit(main())
