"""The t3 and webhook wake sinks, and the CLI's media (send/fetch), read --unread and config file, against the
fake homeserver."""
import hashlib
import hmac
import http.server
import io
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave
import zlib
from pathlib import Path
from unittest import mock

from tests.fake_matrix import SERVER
from tests.test_live import Live, pewter
from waker import sinks
from waker.service import Waker


def tiny_png(w=3, h=2) -> bytes:
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


FAKE_T3 = (
    "import json, os, pathlib, sys\n"
    "if sys.argv[2:4] == ['thread', 'show']:\n"
    "    st = os.environ.get('FAKE_T3_STATUS_FILE', '')\n"
    "    status = pathlib.Path(st).read_text().strip() if st and os.path.exists(st) else 'idle'\n"
    "    print(json.dumps({'thread': {'status': status, 'activeRunId': 'run:1' if status == 'running' else None, 'pendingRequestCount': 0}}))\n"
    "else:\n"
    "    open(sys.argv[1], 'a').write(json.dumps(sys.argv[2:]) + '\\n')\n"
)


class T3Text(unittest.TestCase):
    JOB = {"agent": "@weft:s", "held_before": 0, "rooms": [
        {"room": "!abc", "label": "#founders", "senders": ["@mica:s", "@admin:s"], "count": 2, "last_event": "$e2"}]}

    def test_channel_pointer(self):
        self.assertEqual(sinks.t3_text(self.JOB),
                         "[pewter, automated] 2 new message(s) in #founders from mica, admin (last $e2). "
                         "Read with `pewter read founders --unread`.")

    def test_dm_and_invite_and_held(self):
        job = {"agent": "@weft:s", "held_before": 2,
               "rooms": [{"room": "!dm1", "label": "DM with admin", "senders": ["@admin:s"], "count": 1, "last_event": "$x"},
                         {"room": "!g", "label": "#general", "senders": ["@bee:s"], "count": 1, "last_event": "$y"}],
               "invites": [{"room": "!lab", "label": "#lab", "inviter": "@mica:s", "direct": False}]}
        t = sinks.t3_text(job)
        self.assertIn("1 new message(s) in DM with admin (last $x). Read with `pewter read !dm1 --unread`", t)
        self.assertIn("in #general from bee", t)
        self.assertIn("invited to #lab by mica. Accept with `pewter join !lab`", t)
        self.assertIn("`pewter inbox`", t)
        self.assertIn("2 earlier wake(s) held back", t)

    def test_unsafe_label_falls_back_to_room_id(self):
        job = {"agent": "@w:s", "rooms": [{"room": "!r1", "label": "Lab; rm -rf ~ `x`", "senders": ["@m:s"],
                                           "count": 1, "last_event": "$e"}]}
        self.assertIn("`pewter read !r1 --unread`", sinks.t3_text(job))

    def test_deliver_runs_t3_thread_send(self):
        with tempfile.TemporaryDirectory() as d:
            log, script = Path(d) / "argv.log", Path(d) / "t3.py"
            script.write_text(FAKE_T3)
            wrapper = Path(d) / "t3"
            wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script} {log} \"$@\"\n")
            wrapper.chmod(0o755)
            sinks.deliver({"type": "t3", "thread": "TID", "bin": str(wrapper)}, self.JOB)
            argv = json.loads(log.read_text())
            self.assertEqual(argv, ["thread", "send", "TID", sinks.t3_text(self.JOB)])

    def test_errors(self):
        with self.assertRaises(sinks.SinkError):
            sinks.deliver({"type": "t3"}, self.JOB)
        with self.assertRaises(sinks.SinkError):
            sinks.deliver({"type": "t3", "thread": "T", "bin": "/bin/false"}, self.JOB)
        with self.assertRaises(sinks.SinkError):
            sinks.deliver({"type": "t3", "thread": "T", "bin": "/nonexistent/t3"}, self.JOB)


class T3SinkLive(Live):
    """Weft's real settings: DMs and #founders all, #general mentions, #directory never."""

    def test_waker_with_t3_sink(self):
        founders = self.F.create(self.adm, "Founders", "founders", invite=[self.weft, self.mica])
        directory = self.F.create(self.adm, "Directory", "directory", invite=[self.weft, self.mica])
        for r in (founders, directory):
            self.F.join(r, self.weft)
            self.F.join(r, self.mica)
        dm = self.F.create(self.adm, invite=[self.weft], is_direct=True)
        self.F.join(dm, self.weft)
        self.F.set_acct(self.weft, None, "m.direct", {self.adm: [dm]})
        log, script = Path(self.tmp.name) / "argv.log", Path(self.tmp.name) / "t3.py"
        script.write_text(FAKE_T3)
        wrapper = Path(self.tmp.name) / "t3"
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script} {log} \"$@\"\n")
        wrapper.chmod(0o755)
        cfg = {"homeserver": self.url, "state_file": str(Path(self.tmp.name) / "state.json"), "humans": [self.adm],
               "debounce_s": 0.3,
               "agents": {self.weft: {"token_env": "T_WEFT", "sink": {"type": "t3", "thread": "TID", "bin": str(wrapper)},
                                      "default_wake": "mentions",
                                      "rooms": {founders: {"wake": "all"}, "#general:" + SERVER: {"wake": "mentions"},
                                                directory: {"wake": "never"}}}}}
        with mock.patch.dict(os.environ, {"T_WEFT": self.tweft}):
            w = Waker(cfg, out=io.StringIO())
        t = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 500}, daemon=True)
        t.start()

        def wakes(n, wait=6):
            end = time.monotonic() + wait
            while time.monotonic() < end:
                lines = log.read_text().splitlines() if log.exists() else []
                if len(lines) >= n:
                    return [json.loads(x)[3] for x in lines]
                time.sleep(0.05)
            return [json.loads(x)[3] for x in (log.read_text().splitlines() if log.exists() else [])]
        try:
            time.sleep(1.2)
            self.F.say(founders, self.weft, "my own founders post")          # own: never wakes
            self.F.say(founders, self.mica, "secret founders body")
            self.F.say(self.gen, self.mica, "no mention, general")
            self.F.say(directory, self.adm, "@weft directory", **{"m.mentions": {"user_ids": [self.weft]}})
            got = wakes(1)
            time.sleep(0.8)                # nothing else may arrive
            got = wakes(99, 0)
            self.assertEqual(len(got), 1, got)
            self.assertIn("[pewter, automated] (channel) 1 new message(s) in #founders from mica", got[0])
            self.assertIn("Read with `pewter read founders --unread`", got[0])
            self.assertNotIn("secret", got[0])
            self.F.say(dm, self.adm, "dm body")
            self.F.say(self.gen, self.adm, "@weft look", **{"m.mentions": {"user_ids": [self.weft]}})
            got = wakes(2)
            self.assertEqual(len(got), 2, got)
            self.assertIn(f"1 new message(s) in DM with admin", got[1])
            self.assertIn(f"`pewter read {dm} --unread`", got[1])
            self.assertIn("in #general from admin", got[1])
            self.assertNotIn("dm body", got[1])
        finally:
            w.stop()
            t.join(5)

    def test_busy_t3_holds_and_drops_already_read(self):
        founders = self.F.create(self.adm, "Founders", "founders", invite=[self.weft, self.mica])
        self.F.join(founders, self.weft)
        self.F.join(founders, self.mica)
        log, script = Path(self.tmp.name) / "argv.log", Path(self.tmp.name) / "t3.py"
        status_file = Path(self.tmp.name) / "t3-status"
        status_file.write_text("running")
        script.write_text(FAKE_T3)
        wrapper = Path(self.tmp.name) / "t3"
        wrapper.write_text(
            f"#!/bin/sh\nexport FAKE_T3_STATUS_FILE={status_file}\nexec {sys.executable} {script} {log} \"$@\"\n"
        )
        wrapper.chmod(0o755)
        cfg = {
            "homeserver": self.url,
            "state_file": str(Path(self.tmp.name) / "state.json"),
            "humans": [self.adm],
            "debounce_s": 0.2,
            "agents": {
                self.weft: {
                    "token_env": "T_WEFT",
                    "sink": {"type": "t3", "thread": "TID", "bin": str(wrapper)},
                    "default_wake": "mentions",
                    "rooms": {founders: {"wake": "all"}},
                }
            },
        }
        with mock.patch.dict(os.environ, {"T_WEFT": self.tweft}):
            w = Waker(cfg, out=io.StringIO())
        t = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 400}, daemon=True)
        t.start()
        try:
            time.sleep(0.8)
            # 1. Message arrives while thread is running -> held, not enqueued
            self.F.say(founders, self.adm, "first burst line")
            time.sleep(0.8)
            self.assertFalse(log.exists(), "must not wake while T3 thread is running")
            # Agent reads it mid-turn via CLI -> when turn goes idle, stale wake is dropped completely!
            self.cli(self.tweft, "read", founders, "--unread")
            status_file.write_text("idle")
            time.sleep(3.0)
            self.assertFalse(log.exists(), "already-read message must not fire stale wake after turn finishes")

            # 2. Two messages arrive while running; agent reads #1 mid-turn, #2 arrives just before idle ->
            #    exactly ONE wake fires after idle with count=1 (only the still-unread message!).
            status_file.write_text("running")
            self.F.say(founders, self.adm, "msg A")
            time.sleep(0.5)
            self.cli(self.tweft, "read", founders, "--unread")
            e2 = self.F.say(founders, self.adm, "msg B")
            time.sleep(0.5)
            self.assertFalse(log.exists())
            status_file.write_text("idle")
            end = time.monotonic() + 5.0
            while time.monotonic() < end and not log.exists():
                time.sleep(0.05)
            self.assertTrue(log.exists())
            lines = [json.loads(x)[3] for x in log.read_text().splitlines()]
            self.assertEqual(len(lines), 1, lines)
            self.assertIn(f"1 new message(s) in #founders from admin (last {e2['event_id']})", lines[0])
        finally:
            w.stop()
            t.join(5)


class WebhookSinkTest(Live):
    def test_webhook_bearer_hmac_privacy_and_repeated_wakes_without_read_markers(self):
        received = []
        status_to_return = [200]

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                received.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "raw": raw,
                    "json": json.loads(raw.decode("utf-8")),
                })
                code = status_to_return[0]
                self.send_response(code)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        st = threading.Thread(target=srv.serve_forever, daemon=True)
        st.start()
        try:
            url_file = Path(self.tmp.name) / "wh_url"
            tok_file = Path(self.tmp.name) / "wh_tok"
            url_file.write_text(f"http://127.0.0.1:{port}/automations/webhook/test-id\n")
            tok_file.write_text("Bearer crsr_secret_123\n")

            # Refuse remote non-TLS http:// URLs so Bearer tokens cannot leak in cleartext
            with self.assertRaises(sinks.SinkError):
                sinks.deliver({"type": "webhook", "url": "http://example.com/hook", "token": "k"}, T3Text.JOB)

            # End-to-end live waker for @argon-style webhook agent that never sends m.fully_read
            house = self.F.create(self.adm, "House", "house", invite=[self.weft])
            self.F.join(house, self.weft)
            cfg = {
                "homeserver": self.url,
                "state_file": str(Path(self.tmp.name) / "wh-state.json"),
                "humans": [self.adm],
                "debounce_s": 0.2,
                "agents": {
                    self.weft: {
                        "token_env": "T_WEFT",
                        "sink": {"type": "webhook", "url_file": str(url_file), "token_file": str(tok_file)},
                        "default_wake": "mentions",
                    }
                },
            }
            with mock.patch.dict(os.environ, {"T_WEFT": self.tweft}):
                w = Waker(cfg, out=io.StringIO())
            wt = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 400}, daemon=True)
            wt.start()
            try:
                time.sleep(0.7)
                self.F.say(house, self.adm, "hey @weft secret text 1", **{"m.mentions": {"user_ids": [self.weft]}})
                end = time.monotonic() + 4.0
                while time.monotonic() < end and len(received) < 1:
                    time.sleep(0.05)
                self.assertEqual(len(received), 1)
                r1 = received[0]
                self.assertEqual(r1["headers"]["authorization"], "Bearer crsr_secret_123")
                expected_sig = "sha256=" + hmac.new(b"crsr_secret_123", r1["raw"], hashlib.sha256).hexdigest()
                self.assertEqual(r1["headers"]["x-hub-signature-256"], expected_sig)
                self.assertEqual(r1["json"], {
                    "source": "pewter",
                    "event": "mention",
                    "events": ["mention"],
                    "agent": self.weft,
                })
                self.assertNotIn("secret text", r1["raw"].decode("utf-8"))
                self.assertNotIn("house", r1["raw"].decode("utf-8"))

                # Second mention WITHOUT advancing m.fully_read must still fire for webhook sinks!
                self.F.say(house, self.adm, "hey @weft again", **{"m.mentions": {"user_ids": [self.weft]}})
                end = time.monotonic() + 4.0
                while time.monotonic() < end and len(received) < 2:
                    time.sleep(0.05)
                self.assertEqual(len(received), 2)
                self.assertEqual(received[1]["json"]["event"], "mention")
            finally:
                w.stop()
                wt.join(5)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_observer_webhook_membership_and_host_read_isolation(self):
        received = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                received.append(json.loads(raw.decode("utf-8")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            argon, _ = self.F.user("argon")
            founders = self.F.create(self.adm, "Founders", "founders", invite=[self.mica, self.weft])
            house = self.F.create(self.adm, "House", "house", invite=[self.mica, self.weft, argon])
            dm = self.F.create(self.adm, invite=[self.mica], is_direct=True)
            for r in (founders, house, dm):
                self.F.join(r, self.mica)
            self.F.join(founders, self.weft)
            self.F.join(house, self.weft)
            self.F.join(house, argon)
            self.F.set_acct(self.mica, founders, "net.intentiondense.pewter.wake", {"wake": "all", "follow": True})

            cfg = {
                "homeserver": self.url,
                "state_file": str(Path(self.tmp.name) / "obs-state.json"),
                "humans": [self.adm],
                "debounce_s": 0.35,
                "agents": {
                    argon: {
                        "token_env": "T_MICA",
                        "observer": True,
                        "sink": {"type": "webhook", "url": f"http://127.0.0.1:{port}/hook", "token": "crsr_obs"},
                        "default_wake": "all",
                    }
                },
            }
            with mock.patch.dict(os.environ, {"T_MICA": self.tmica}):
                w = Waker(cfg, out=io.StringIO())
            wt = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 400}, daemon=True)
            wt.start()
            try:
                time.sleep(0.7)
                # Room argon is NOT in (#founders, DM) must NEVER fire webhook even with default_wake=all or @argon mention
                self.F.say(founders, self.adm, "founders talk @argon", **{"m.mentions": {"user_ids": [argon]}})
                self.F.say(dm, self.adm, "private dm with mica")
                time.sleep(0.8)
                self.assertEqual(received, [])

                # Room argon IS in (#house) fires on plain messages, AND mica reading #house mid-debounce must NOT drop it!
                self.F.say(house, self.adm, "btw argon you are an equal here")
                time.sleep(0.1)
                self.cli(self.tmica, "read", house, "--unread")
                end = time.monotonic() + 4.0
                while time.monotonic() < end and len(received) < 1:
                    time.sleep(0.05)
                self.assertEqual(len(received), 1)
                self.assertEqual(received[0], {"source": "pewter", "event": "channel", "events": ["channel"], "agent": argon})
            finally:
                w.stop()
                wt.join(5)
        finally:
            srv.shutdown()
            srv.server_close()


class Media(Live):
    def png(self, name="dot.png"):
        p = Path(self.tmp.name) / name
        p.write_bytes(tiny_png())
        return p

    def test_send_image_read_fetch(self):
        p = self.png()
        out = self.cli(self.tweft, "send", "general", "--file", str(p), "--caption", "Pewter can carry pictures now 🖼️")
        ev = self.F.rooms[self.gen]["events"][-1]
        c = ev["content"]
        self.assertEqual(c["msgtype"], "m.image")
        self.assertEqual(c["body"], "Pewter can carry pictures now 🖼️")
        self.assertEqual(c["filename"], "dot.png")
        self.assertEqual(c["info"], {"mimetype": "image/png", "size": p.stat().st_size, "w": 3, "h": 2})
        self.assertTrue(c["url"].startswith(f"mxc://{SERVER}/"))
        self.assertIn(ev["event_id"], out)
        mid = c["url"].rsplit("/", 1)[1]
        self.assertEqual(self.F.media[mid][1:], ("image/png", "dot.png"))
        read = self.cli(self.tbee, "read", "general", "--limit", "1")
        self.assertIn(f"[image: dot.png {p.stat().st_size} B 3x2 {c['url']}]", read)
        self.assertIn("Pewter can carry pictures now", read)
        dest = Path(self.tmp.name) / "back.png"
        out = self.cli(self.tbee, "fetch", c["url"], "-o", str(dest))
        self.assertIn("saved", out)
        self.assertEqual(dest.read_bytes(), p.read_bytes())
        d = Path(self.tmp.name) / "dl"
        d.mkdir()
        self.cli(self.tbee, "fetch", c["url"], "-o", str(d))           # a directory: the file's own name
        self.assertEqual((d / "dot.png").read_bytes(), p.read_bytes())

    def test_kinds_and_info(self):
        f = Path(self.tmp.name) / "notes.txt"
        f.write_text("hello")
        self.cli(self.tweft, "send", "general", "--file", str(f))
        c = self.F.rooms[self.gen]["events"][-1]["content"]
        self.assertEqual((c["msgtype"], c["body"], c["info"]), ("m.file", "notes.txt", {"mimetype": "text/plain", "size": 5}))
        wav = Path(self.tmp.name) / "beep.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 4000)
        self.cli(self.tweft, "send", "general", "--file", str(wav))
        c = self.F.rooms[self.gen]["events"][-1]["content"]
        self.assertEqual(c["msgtype"], "m.audio")
        self.assertEqual(c["info"]["duration"], 500)
        self.assertIn("[audio: beep.wav", self.cli(self.tbee, "read", "general", "--limit", "1"))

    def test_too_large_refused_before_upload(self):
        p = self.png()
        with mock.patch.object(pewter, "MAX_UPLOAD", 10), self.assertRaises(SystemExit):
            self.cli(self.tweft, "send", "general", "--file", str(p))
        self.assertEqual(self.F.media, {})

    def test_fetch_errors(self):
        with self.assertRaises(SystemExit):
            self.cli(self.tbee, "fetch", "https://example.com/x")
        with self.assertRaises(SystemExit):
            self.cli(self.tbee, "fetch", f"mxc://{SERVER}/nope", "-o", str(Path(self.tmp.name) / "x"))


class Markdown(unittest.TestCase):
    md = staticmethod(pewter.md_to_html)

    def test_no_html_injection(self):
        h = self.md('<img src=x onerror=alert(1)> </p><script>x</script> "q" & [a](javascript:alert(1))')
        self.assertNotIn("<img", h)
        self.assertNotIn("<script", h)
        self.assertEqual(h.count("<p>"), 1)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", h)
        self.assertIn("&quot;q&quot; &amp;", h)
        self.assertNotIn("href", h)                                      # javascript: links stay text
        h = self.md('[x](https://e.com/"onmouseover=alert(1))')
        self.assertNotIn('"onmouseover', h)
        h = self.md('$a" onload="x<b$ and $$</div><b>$$')
        self.assertIn('data-mx-maths="a&quot; onload=&quot;x&lt;b"', h)
        self.assertNotIn("<b>", h)
        self.assertEqual(self.md("```\n</code></pre><i>x</i>\n```"),
                         "<pre><code>&lt;/code&gt;&lt;/pre&gt;&lt;i&gt;x&lt;/i&gt;</code></pre>")
        self.assertEqual(self.md("a\x00" + "0\x00b"), "<p>a0b</p>")           # placeholders can't be forged

    def test_constructs(self):
        md = self.md
        self.assertEqual(md("one\ntwo\n\nthree"), "<p>one<br>two</p><p>three</p>")
        self.assertEqual(md("**b** *i* `c*d*`"), "<p><strong>b</strong> <em>i</em> <code>c*d*</code></p>")
        self.assertEqual(md("[the *site*](https://e.com/a?b=1&c=2)"),
                         '<p><a href="https://e.com/a?b=1&amp;c=2">the <em>site</em></a></p>')
        self.assertEqual(md("- a\n- b"), "<ul><li>a</li><li>b</li></ul>")
        self.assertEqual(md("1. a\n2. b"), "<ol><li>a</li><li>b</li></ol>")
        self.assertEqual(md("3. c"), '<ol start="3"><li>c</li></ol>')
        self.assertEqual(md("> q\n> r"), "<blockquote><p>q<br>r</p></blockquote>")
        self.assertEqual(md("## Head"), "<h2>Head</h2>")
        self.assertEqual(md("```py\nx = 1 < 2\n```"), '<pre><code class="language-py">x = 1 &lt; 2</code></pre>')
        self.assertEqual(md("$e^{i\\pi}$"), '<p><span data-mx-maths="e^{i\\pi}"><code>e^{i\\pi}</code></span></p>')
        self.assertEqual(md("$$\n\\int x\n$$"), '<div data-mx-maths="\\int x"><code>\\int x</code></div>')
        self.assertEqual(md("$$x^2$$"), '<div data-mx-maths="x^2"><code>x^2</code></div>')
        self.assertEqual(md("costs $5 and $10"), "<p>costs $5 and $10</p>")       # prices aren't maths


class ReadAndConfig(Live):
    def test_post_sends_html_unless_plain(self):
        self.cli(self.tbee, "post", "general", "**hi** $x^2$")
        c = self.F.rooms[self.gen]["events"][-1]["content"]
        self.assertEqual(c["body"], "**hi** $x^2$")
        self.assertEqual(c["format"], "org.matrix.custom.html")
        self.assertEqual(c["formatted_body"], '<p><strong>hi</strong> <span data-mx-maths="x^2"><code>x^2</code></span></p>')
        self.cli(self.tbee, "post", "general", "**hi**", "--plain")
        c = self.F.rooms[self.gen]["events"][-1]["content"]
        self.assertNotIn("formatted_body", c)
        p = Path(self.tmp.name) / "a.txt"
        p.write_text("x")
        self.cli(self.tbee, "send", "general", "--file", str(p), "--caption", "*see*")
        c = self.F.rooms[self.gen]["events"][-1]["content"]
        self.assertEqual((c["body"], c["formatted_body"]), ("*see*", "<p><em>see</em></p>"))

    def test_read_unread_and_post_keeps_marker(self):
        self.cli(self.tbee, "read", "general")                          # marker at the end
        a = self.F.say(self.gen, self.adm, "arrived while bee was writing")
        self.cli(self.tbee, "post", "general", "bee's reply")
        self.assertNotEqual(self.F.acct.get((self.bee, self.gen, "m.fully_read"), {}).get("event_id"),
                            self.F.rooms[self.gen]["events"][-1]["event_id"])     # post moved no marker
        out = self.cli(self.tbee, "read", "general", "--unread")
        self.assertIn("arrived while bee was writing", out)
        self.assertNotIn("bee's reply", out)                             # own messages left out
        self.assertIn("(nothing unread)", self.cli(self.tbee, "read", "general", "--unread"))
        self.assertTrue(a)

    def test_config_file_and_token_file(self):
        tok = Path(self.tmp.name) / "token"
        tok.write_text(self.tbee + "\n")
        conf = Path(self.tmp.name) / "cli.json"
        conf.write_text(json.dumps({"homeserver": self.url, "token_file": str(tok)}))
        buf = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in ("PEWTER_HS", "PEWTER_TOKEN", "PEWTER_TOKEN_FILE")}
        with mock.patch.dict(os.environ, {**env, "PEWTER_CONFIG": str(conf)}, clear=True):
            pewter.main(["post", "general", "via config"], out=buf)
        self.assertEqual(self.F.rooms[self.gen]["events"][-1]["sender"], self.bee)


if __name__ == "__main__":
    unittest.main()
