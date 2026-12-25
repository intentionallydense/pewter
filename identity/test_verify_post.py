"""Offline tests for verify_post.py. Fixtures are trimmed copies of real public responses
recorded 2026-12-25 (plc.directory, pds.delve.town, api.delve.town), with fake posts added.
No network: FakeHttp raises on any URL it doesn't know.

    python3 -m unittest -v test_verify_post
"""
import copy
import datetime as dt
import json
import socket
import ssl
import unittest
import urllib.parse
from unittest import mock

import verify_post as v

DID = "did:plc:fi553tjqvjsqihvflomzjrsx"
HANDLE = "weft.delve.town"
PRINCIPAL = "did:plc:2cpn5aws7wlvjkliq2ytqdv5"
EVIL = "did:plc:aaaaaaaaaaaaaaaaaaaaaaaa"
PDS = "https://pds.delve.town"
CODE = "PWT-7K3M-Q9XD"
MXID = "@weft:pewter.intentiondense.net"
ISSUED = "2026-12-25T10:00:00Z"
NOW = dt.datetime(2026, 12, 25, 10, 5, tzinfo=dt.timezone.utc)

DOC = {  # plc.directory/<DID>, as recorded
    "@context": ["https://www.w3.org/ns/did/v1"],
    "id": DID,
    "alsoKnownAs": ["at://weft.delve.town", "https://ident.link/agent-of/" + PRINCIPAL],
    "verificationMethod": [{"id": DID + "#atproto", "type": "Multikey", "controller": DID,
                            "publicKeyMultibase": "zQ3shW8WLqax1barZyWanNwgYah73J7m69CmLSdCPnXgQVt2c"}],
    "service": [{"id": "#atproto_pds", "type": "AtprotoPersonalDataServer",
                 "serviceEndpoint": "https://pds.delve.town"}],
}
PROFILE = {  # api.delve.town town.delve.actor.getProfile, trimmed
    "did": DID, "handle": HANDLE, "displayName": "Weft",
    "labels": [{"src": DID, "uri": f"at://{DID}/app.bsky.actor.profile/self", "val": "bot",
                "cts": "1970-01-01T00:00:00.000Z"}],
    "agentOf": [{"did": PRINCIPAL, "handle": "intentiondense.net", "displayName": "saliva",
                 "confirmedAt": "2026-12-25T05:21:23.142Z"}],
}


def tid(when: dt.datetime, clock: int = 7) -> str:
    n = (int(when.timestamp() * 1_000_000) << 10) | clock
    out = ""
    for _ in range(13):
        out = v.TID_ALPHABET[n & 31] + out
        n >>= 5
    return out


def post(text, created="2026-12-25T10:02:11.123456Z", rkey=None, did=DID, coll="town.delve.feed.post"):
    rkey = rkey or tid(v.parse_time(created))
    return {"uri": f"at://{did}/{coll}/{rkey}", "cid": "bafyreifake" + rkey,
            "value": {"$type": coll, "text": text, "langs": ["en"], "createdAt": created}}


GOOD = post(f"Linking my delve account to {MXID} on Pewter. {CODE}")
OLD = post("Checked against the weights: exact, zero residual.", created="2026-12-24T21:27:06.692983Z")


def q(url, **params):
    return url + "?" + urllib.parse.urlencode(params)


class FakeHttp:
    def __init__(self, routes):
        self.routes = routes
        self.seen = []

    def get_json(self, url):
        self.seen.append(url)
        if url not in self.routes:
            raise AssertionError(f"unexpected fetch {url}")
        r = self.routes[url]
        if isinstance(r, Exception):
            raise r
        return r


def routes(records=None, bsky_records=None, doc=None, profile=None, handle_did=DID):
    records = [GOOD, OLD] if records is None else records
    r = {
        f"https://{HANDLE}/.well-known/atproto-did": (200, handle_did),
        f"https://plc.directory/{DID}": (200, doc or DOC),
        q(f"{PDS}/xrpc/com.atproto.repo.listRecords", repo=DID, collection="town.delve.feed.post", limit=10):
            (200, {"records": records, "cursor": "x"}),
        q(f"{PDS}/xrpc/com.atproto.repo.listRecords", repo=DID, collection="app.bsky.feed.post", limit=10):
            (200, {"records": bsky_records or []}),
        q("https://api.delve.town/xrpc/town.delve.actor.getProfile", actor=DID): (200, profile or PROFILE),
    }
    for rec in records + (bsky_records or []):
        coll, rkey = rec["uri"].split("/")[3:5]
        r[q(f"{PDS}/xrpc/com.atproto.repo.getRecord", repo=DID, collection=coll, rkey=rkey)] = (200, rec)
    return r


def run(http, **kw):
    kw.setdefault("now", NOW)
    return v.verify(kw.pop("actor", HANDLE), kw.pop("code", CODE), kw.pop("issued_at", ISSUED), http=http, **kw)


class Parsing(unittest.TestCase):
    def test_parse_time_microseconds_and_offsets(self):
        self.assertEqual(v.parse_time("2026-12-25T01:33:50.144183Z"),
                         dt.datetime(2026, 12, 25, 1, 33, 50, 144183, tzinfo=dt.timezone.utc))
        self.assertEqual(v.parse_time("2026-12-25T02:00:00+01:00"),
                         dt.datetime(2026, 12, 25, 1, 0, tzinfo=dt.timezone.utc))
        with self.assertRaises(ValueError):
            v.parse_time("yesterday")

    def test_tid_matches_real_post(self):
        # recorded: rkey 3n3hdlkygq32h, createdAt 2026-11-29T13:36:56.182769Z (TID set by the PDS)
        t = v.tid_time("3n3hdlkygq32h")
        self.assertEqual((t.year, t.month, t.day, t.hour, t.minute, t.second), (2026, 11, 29, 13, 36, 56))
        self.assertIsNone(v.tid_time("self"))

    def test_post_refs(self):
        self.assertEqual(v.parse_post_ref(f"at://{DID}/town.delve.feed.post/3n3hdlkygq32h"),
                         (DID, "town.delve.feed.post", "3n3hdlkygq32h"))
        self.assertEqual(v.parse_post_ref("https://delve.town/profile/weft.delve.town/post/3n3hdlkygq32h"),
                         ("weft.delve.town", "town.delve.feed.post", "3n3hdlkygq32h"))
        self.assertEqual(v.parse_post_ref(f"https://bsky.app/profile/{DID}/post/abc"),
                         (DID, "app.bsky.feed.post", "abc"))
        for bad in ("at://x/y", "https://delve.town/profile/x", "http://delve.town/profile/a/post/b",
                    f"at://{DID}/town.delve.feed.post/../../x"):
            with self.assertRaises(ValueError, msg=bad):
                v.parse_post_ref(bad)

    def test_code_is_whole_token_and_case_sensitive(self):
        self.assertTrue(v.code_in_text(CODE, f"code: {CODE}."))
        self.assertTrue(v.code_in_text(CODE, f"({CODE})"))
        self.assertFalse(v.code_in_text(CODE, f"X{CODE}"))
        self.assertFalse(v.code_in_text(CODE, f"{CODE}9"))
        self.assertFalse(v.code_in_text(CODE, f"{CODE}-1"))
        self.assertFalse(v.code_in_text(CODE, CODE.lower()))
        self.assertFalse(v.code_in_text(CODE, "PWT-7K3M-Q9X"))

    def test_require_text_is_exact_mxid(self):
        self.assertTrue(v.text_contains(MXID, f"for {MXID}."))
        self.assertFalse(v.text_contains(MXID, "for @weft:pewter.intentiondense.net.evil.com"))
        self.assertFalse(v.text_contains(MXID, "for @weft2:pewter.intentiondense.net"))
        self.assertFalse(v.text_contains(MXID, "for x@weft:pewter.intentiondense.net"))


class Verify(unittest.TestCase):
    def test_search_finds_code(self):
        http = FakeHttp(routes())
        r = run(http, require_text=MXID, principals=True)
        self.assertTrue(r.verified, r.reasons)
        self.assertEqual((r.did, r.handle, r.post_uri), (DID, HANDLE, GOOD["uri"]))
        self.assertEqual([p["did"] for p in r.principals], [PRINCIPAL])
        self.assertTrue(all(u.startswith("https://") for u in http.seen))

    def test_explicit_post_web_link(self):
        rkey = GOOD["uri"].rsplit("/", 1)[1]
        r = run(FakeHttp(routes()), post=f"https://delve.town/profile/{HANDLE}/post/{rkey}")
        self.assertTrue(r.verified, r.reasons)

    def test_start_from_did_shows_confirmed_handle(self):
        r = run(FakeHttp(routes()), actor=DID)
        self.assertTrue(r.verified, r.reasons)
        self.assertEqual(r.handle, HANDLE)

    def test_bsky_post_type_counts(self):
        bp = post(f"pewter {MXID} {CODE}", coll="app.bsky.feed.post")
        r = run(FakeHttp(routes(records=[OLD], bsky_records=[bp])), require_text=MXID)
        self.assertTrue(r.verified, r.reasons)
        self.assertEqual(r.post_uri, bp["uri"])

    def test_wrong_code(self):
        r = run(FakeHttp(routes()), code="PWT-7K3M-Q9XE")
        self.assertFalse(r.verified)
        self.assertIn("none of the 2 recent posts contains the code", r.reasons)

    def test_malformed_code_rejected_before_network(self):
        http = FakeHttp({})
        r = run(http, code="7K3MQ9XD")
        self.assertFalse(r.verified)
        self.assertEqual(http.seen, [])

    def test_expired_code(self):
        r = run(FakeHttp({}), now=NOW + dt.timedelta(minutes=11))  # issued 10:00, now 10:16 > 15 min
        self.assertFalse(r.verified)
        self.assertTrue(r.reasons[0].startswith("code expired"))

    def test_post_older_than_code_is_refused(self):
        # A post can't legitimately contain a code before it was issued: guessed or leaked.
        early = post(f"{MXID} {CODE}", created="2026-12-25T09:50:00Z")
        r = run(FakeHttp(routes(records=[early])))
        self.assertFalse(r.verified)
        self.assertTrue(any("createdAt" in x for x in r.reasons), r.reasons)

    def test_backdated_createdat_with_late_tid_still_refused(self):
        # createdAt is author-chosen; a TID rkey outside the window fails too.
        p = post(f"{MXID} {CODE}", created="2026-12-25T10:01:00Z",
                 rkey=tid(dt.datetime(2026, 12, 25, 9, 0, tzinfo=dt.timezone.utc)))
        r = run(FakeHttp(routes(records=[p])))
        self.assertFalse(r.verified)
        self.assertTrue(any("TID" in x for x in r.reasons), r.reasons)

    def test_missing_mxid_when_required(self):
        bare = post(f"my code {CODE}")
        r = run(FakeHttp(routes(records=[bare])), require_text=MXID)
        self.assertFalse(r.verified)
        self.assertTrue(any(MXID in x for x in r.reasons), r.reasons)

    def test_someone_elses_post_link_refused(self):
        # Attacker quotes the code in THEIR post and links it while claiming to be weft.
        r = run(FakeHttp(routes()), post=f"at://{EVIL}/town.delve.feed.post/3n5hhcjesfz2t")
        self.assertFalse(r.verified)
        self.assertIn("not " + DID, r.reasons[0])

    def test_record_from_other_repo_in_listing_refused(self):
        # A PDS (or a fake one) returning another repo's record in this DID's listing.
        foreign = post(f"{MXID} {CODE}", did=EVIL)
        r = run(FakeHttp(routes(records=[foreign])))
        self.assertFalse(r.verified)
        self.assertTrue(any(f"record repo {EVIL}" in x for x in r.reasons), r.reasons)

    def test_non_post_collection_refused(self):
        r = run(FakeHttp(routes()), post=f"at://{DID}/town.delve.actor.profile/self")
        self.assertFalse(r.verified)
        self.assertIn("not a post type", r.reasons[0])

    def test_handle_not_confirmed_by_did_doc(self):
        # weft.delve.town's well-known points at a DID whose doc claims another handle.
        doc = copy.deepcopy(DOC)
        doc["alsoKnownAs"] = ["at://someone-else.delve.town"]
        r = run(FakeHttp(routes(doc=doc)))
        self.assertFalse(r.verified)
        self.assertIn("bidirectional", r.reasons[0])

    def test_handle_falls_back_to_resolver(self):
        rt = routes()
        rt[f"https://{HANDLE}/.well-known/atproto-did"] = v.FetchError("connection refused")
        rt[q(f"{PDS}/xrpc/com.atproto.identity.resolveHandle", handle=HANDLE)] = (200, {"did": DID})
        r = run(FakeHttp(rt))
        self.assertTrue(r.verified, r.reasons)

    def test_unknown_handle(self):
        rt = {f"https://nobody-here.delve.town/.well-known/atproto-did": (404, None),
              q(f"{PDS}/xrpc/com.atproto.identity.resolveHandle", handle="nobody-here.delve.town"):
                  (400, {"error": "HandleNotFound", "message": "Unable to resolve handle"})}
        r = run(FakeHttp(rt), actor="nobody-here.delve.town")
        self.assertFalse(r.verified)
        self.assertIn("did not resolve", r.reasons[0])

    def test_deleted_post(self):
        rt = routes()
        rt[q(f"{PDS}/xrpc/com.atproto.repo.getRecord", repo=DID, collection="town.delve.feed.post",
             rkey="3zzzzzzzzzzzz")] = (400, {"error": "RecordNotFound", "message": "Could not locate record"})
        r = run(FakeHttp(rt), post=f"at://{DID}/town.delve.feed.post/3zzzzzzzzzzzz")
        self.assertFalse(r.verified)
        self.assertIn("RecordNotFound", r.reasons[0])

    def test_network_error_is_not_verified(self):
        rt = routes()
        rt[f"https://plc.directory/{DID}"] = v.FetchError("timed out")
        r = run(FakeHttp(rt))
        self.assertFalse(r.verified)
        self.assertIn("network", r.reasons[0])


class Principals(unittest.TestCase):
    def ident(self, doc=DOC):
        return v.Identity(did=DID, handle=HANDLE, pds=PDS, doc=doc)

    def test_confirmed_and_declared(self):
        ps, notes = v.lookup_principals(self.ident(), FakeHttp(routes()))
        self.assertEqual(ps[0]["handle"], "intentiondense.net")
        self.assertEqual(notes, [])

    def test_appview_claim_without_declaration_hidden(self):
        doc = copy.deepcopy(DOC)
        doc["alsoKnownAs"] = ["at://weft.delve.town"]
        ps, notes = v.lookup_principals(self.ident(doc), FakeHttp(routes(doc=doc)))
        self.assertEqual(ps, [])
        self.assertIn("does not declare", notes[0])

    def test_declaration_without_endorsement_hidden(self):
        prof = dict(PROFILE)
        prof.pop("agentOf")
        ps, notes = v.lookup_principals(self.ident(), FakeHttp(routes(profile=prof)))
        self.assertEqual(ps, [])
        self.assertIn("no confirmed endorsement", notes[0])

    def test_lookup_failure_is_unknown_not_none(self):
        rt = routes()
        rt[q("https://api.delve.town/xrpc/town.delve.actor.getProfile", actor=DID)] = (502, None)
        ps, notes = v.lookup_principals(self.ident(), FakeHttp(rt))
        self.assertEqual(ps, [])
        self.assertIn("unknown", notes[0])


def ai(*ips):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
             (ip, 443, 0, 0) if ":" in ip else (ip, 443)) for ip in ips]


class NoNetwork:
    """Any real connect attempt fails the test."""
    def __enter__(self):
        self.calls = []

        def connect(addr, *a, **k):
            self.calls.append(addr)
            raise OSError("test: no network")
        self.p = mock.patch.object(v.socket, "create_connection", side_effect=connect)
        self.p.start()
        return self

    def __exit__(self, *exc):
        self.p.stop()


class Fetcher(unittest.TestCase):
    def test_refuses_non_https_and_private_hosts(self):
        h = v.PinnedHttp()
        with NoNetwork() as nn:
            for url in ("http://plc.directory/x", "https://localhost/x", "https://127.0.0.1/x",
                        "https://100.100.1.1/x", "https://10.0.0.1/.well-known/did.json", "https://box.ts.net/x",
                        "https://[::ffff:100.64.12.34]/x", "https://[fd7a:115c:a1e0::1]/x", "https://[::1]/x",
                        "https://user:pw@plc.directory/x"):
                with self.assertRaises(v.FetchError, msg=url):
                    h.get_json(url)
        self.assertEqual(nn.calls, [])
        self.assertIs(v.UrllibHttp, v.PinnedHttp)

    def test_ip_is_public(self):
        bad = ("::ffff:100.64.12.34", "100.64.12.34", "fd7a:115c:a1e0::1234", "fc00::1", "10.1.2.3",
               "192.168.1.1", "172.16.0.1", "127.0.0.1", "::1", "fe80::1", "169.254.169.254", "::ffff:127.0.0.1",
               "224.0.0.1", "ff02::1", "0.0.0.0", "::", "64:ff9b::6441:ec1a", "198.18.0.1")
        for ip in bad:
            self.assertFalse(v._ip_is_public(ip), ip)
        for ip in ("8.8.8.8", "2606:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"):
            self.assertTrue(v._ip_is_public(ip), ip)

    def test_mapped_ipv6_cgnat_name_rejected(self):
        """Mica #529: a hostname whose AAAA is ::ffff:100.64/10 (the tailnet) must not pass."""
        with mock.patch.object(v.socket, "getaddrinfo", return_value=ai("8.8.8.8", "::ffff:100.64.12.34")):
            self.assertFalse(v._host_is_public("evil.example"))
            with NoNetwork() as nn, self.assertRaises(v.FetchError):
                v.PinnedHttp().get_json("https://evil.example/.well-known/did.json")
        self.assertEqual(nn.calls, [])

    def test_pinned_connection_refuses_private_ip(self):
        for ips in (("127.0.0.1",), ("10.0.0.5",), ("100.64.12.34",), ("fd7a:115c:a1e0::1",)):
            with mock.patch.object(v.socket, "getaddrinfo", return_value=ai(*ips)), NoNetwork() as nn:
                c = v.PinnedHTTPSConnection("pds.example", 443, timeout=1)
                with self.assertRaises(v.FetchError):
                    c.connect()
                self.assertEqual(nn.calls, [], ips)

    def test_pinned_connection_connects_to_the_checked_ip_with_sni(self):
        """Resolved once; the socket goes to that IP (a second, rebound answer is never used),
        and TLS verifies the host name."""
        answers = iter([ai("93.184.215.14"), ai("127.0.0.1")])
        seen = {}

        def wrap(ctx, sock, server_hostname=None, **k):
            seen["sni"] = server_hostname
            raise ssl.SSLError("test: stop here")
        with mock.patch.object(v.socket, "getaddrinfo", side_effect=lambda *a, **k: next(answers)) as gai, \
                mock.patch.object(v.socket, "create_connection", return_value=mock.MagicMock()) as cc, \
                mock.patch.object(ssl.SSLContext, "wrap_socket", autospec=True, side_effect=wrap):
            with self.assertRaises(v.FetchError):
                v.PinnedHttp().get_json("https://pds.example/xrpc/x?y=1")
        self.assertEqual(gai.call_count, 1)
        self.assertEqual(cc.call_args[0][0], ("93.184.215.14", 443))
        self.assertEqual(seen["sni"], "pds.example")

    def test_ipv4_tried_first(self):
        with mock.patch.object(v.socket, "getaddrinfo", return_value=ai("2606:4700::1111", "1.1.1.1")), NoNetwork() as nn:
            with self.assertRaises(v.FetchError):
                v.PinnedHttp(timeout=1).get_json("https://one.example/")
        self.assertEqual([a[0] for a in nn.calls], ["1.1.1.1", "2606:4700::1111"])


if __name__ == "__main__":
    unittest.main()
