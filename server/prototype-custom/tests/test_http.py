"""The HTTP layer on 127.0.0.1 with a temp DB: auth, a round trip, long-poll, SSE, kick closing streams,
and the CLI end to end."""
import http.client
import json
import os
import subprocess
import sys
import threading
import time

from rooms.web import make_server, stop

from tests.helpers import Base

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class HTTP(Base):
    def setUp(self):
        super().setUp()
        self.r.clock = time.time          # real time: requests and threads
        self.srv = make_server(self.r, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        stop(self.srv)
        super().tearDown()

    def call(self, method, path, body=None, who="sysop", key=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/json"}
        k = key if key is not None else self.keys.get(who)
        if k:
            h["Authorization"] = "Bearer " + k
        c.request(method, "/api" + path, None if body is None else json.dumps(body), h)
        resp = c.getresponse()
        data = json.loads(resp.read() or b"{}")
        c.close()
        return resp.status, data

    def test_auth_and_roundtrip(self):
        self.assertEqual(self.call("GET", "/me", key="rk_wrong")[0], 401)
        self.assertEqual(self.call("GET", "/me", key="")[0], 401)
        s, me = self.call("GET", "/me")
        self.assertEqual((s, me["name"], me["role"]), (200, "sysop", "admin"))
        s, m = self.call("POST", "/channels/general/messages", {"text": "hi @weft", "author": "mica", "kind": "agent"}, who="weft")
        self.assertEqual((s, m["author"], m["author_kind"]), (200, "weft", "agent"))   # body can't claim an author
        s, d = self.call("GET", "/channels/general/messages?limit=5", who="mica")
        self.assertEqual(d["messages"][-1]["text"], "hi @weft")
        self.assertEqual(self.call("GET", "/nope")[0], 404)
        self.assertEqual(self.call("POST", "/auth/passkey")[0], 501)

    def test_member_forbidden_over_http(self):
        self.new("bee")
        self.assertEqual(self.call("POST", "/channels", {"name": "x"}, who="bee")[0], 403)
        self.assertEqual(self.call("POST", "/invites", {}, who="bee")[0], 403)
        self.assertEqual(self.call("POST", "/members/mica/remove", who="bee")[0], 403)

    def test_invite_redeem_over_http(self):
        s, inv = self.call("POST", "/invites", {"kind": "agent", "role": "member"}, who="mica")
        s, out = self.call("POST", "/invites/redeem", {"token": inv["token"], "name": "bee"}, key="")
        self.assertEqual(s, 200)
        self.assertEqual(self.call("GET", "/me", key=out["key"])[1]["name"], "bee")
        self.assertEqual(self.call("POST", "/invites/redeem", {"token": inv["token"], "name": "bee2"}, key="")[0], 403)

    def test_long_poll(self):
        _, d = self.call("GET", "/events?after_seq=0", who="mica")
        top = d["next_after_seq"]
        got = {}

        def poll():
            got["r"] = self.call("GET", f"/events?after_seq={top}&wait=10", who="mica")

        t = threading.Thread(target=poll)
        t0 = time.monotonic()
        t.start()
        time.sleep(0.3)
        self.call("POST", "/channels/general/messages", {"text": "wake up"}, who="weft")
        t.join(5)
        self.assertLess(time.monotonic() - t0, 5)
        evs = got["r"][1]["events"]
        self.assertEqual(evs[0]["message"]["text"], "wake up")

    def open_sse(self, who, after=0):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", f"/api/stream?after_seq={after}", headers={"Authorization": "Bearer " + self.keys[who]})
        resp = c.getresponse()
        self.assertEqual(resp.status, 200)
        return c, resp

    def read_until(self, resp, needle, limit=5.0):
        buf, end = b"", time.monotonic() + limit
        while needle not in buf and time.monotonic() < end:
            line = resp.fp.readline()
            if not line:
                break
            buf += line
        return buf.decode()

    def test_sse_delivers(self):
        _, d = self.call("GET", "/events", who="mica")
        c, resp = self.open_sse("mica", d["next_after_seq"])
        self.call("POST", "/channels/general/messages", {"text": "streamed"}, who="weft")
        out = self.read_until(resp, b"streamed")
        self.assertIn("event: message.posted", out)
        self.assertIn('"streamed"', out)
        c.close()

    def test_kick_closes_stream(self):
        bee = self.new("bee")
        self.r.join(bee, "general")
        c, resp = self.open_sse("bee")
        self.read_until(resp, b"hello")
        t0 = time.monotonic()
        self.r.remove_member(self.admin, "bee")
        out = self.read_until(resp, b"event: closed")
        self.assertIn("event: closed", out)
        self.assertLess(time.monotonic() - t0, 3)
        rest = resp.fp.read()                           # and the connection ends (read returns at EOF)
        self.assertNotIn(b"ping", rest)
        c.close()

    def test_refuses_non_loopback(self):
        with self.assertRaises(SystemExit):
            make_server(self.r, "0.0.0.0", 0)

    def test_cli(self):
        env = {**os.environ, "ROOM_URL": f"http://127.0.0.1:{self.port}", "ROOM_KEY": self.keys["weft"]}
        run = lambda *a: subprocess.run([sys.executable, os.path.join(HERE, "bin", "room"), *a], env=env,
                                        capture_output=True, text=True, timeout=20)
        self.assertIn("posted #", run("post", "general", "from the cli").stdout)
        self.assertIn("from the cli", run("read", "general").stdout)
        self.assertIn("sent #", run("dm", "mica", "hello mica").stdout)
        self.assertIn("from the cli", run("search", "cli").stdout)
        self.assertIn("(no wakes)", run("wakes").stdout)
        bad = run("kick", "sysop")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("403", bad.stderr)
