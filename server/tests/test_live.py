"""The waker service, the pewter CLI and the letters importer against the fake homeserver
(real HTTP on 127.0.0.1)."""
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

from tests.fake_matrix import SERVER, serve
from waker import matrix as wm
from waker.service import Waker

ROOT = Path(__file__).resolve().parent.parent
pewter = SourceFileLoader("pewter_cli", str(ROOT / "bin" / "pewter")).load_module()
sys.path.insert(0, str(ROOT / "importer"))
import letters_to_matrix as L   # noqa: E402


class Live(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.F, self.srv, self.url = serve()
        self.adm, self.tadm = self.F.user("admin")
        self.mica, self.tmica = self.F.user("mica")
        self.weft, self.tweft = self.F.user("weft")
        self.bee, self.tbee = self.F.user("bee")
        self.gen = self.F.create(self.adm, "General", "general", invite=[self.weft, self.bee, self.mica],
                                 power={self.adm: 100, self.weft: 50, self.mica: 50})
        for u in (self.weft, self.bee, self.mica):
            self.F.join(self.gen, u)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def cli(self, token, *argv):
        buf = io.StringIO()
        env = {"PEWTER_HS": self.url, "PEWTER_TOKEN": token,         # never the real ~/.config/pewter/cli.json
               "PEWTER_CONFIG": str(Path(self.tmp.name) / "no-cli.json")}
        with mock.patch.dict(os.environ, env):
            pewter.main(list(argv), out=buf)
        return buf.getvalue()


class WakerService(Live):
    def test_end_to_end_command_sink(self):
        log = Path(self.tmp.name) / "wakes.log"
        script = Path(self.tmp.name) / "sink.py"
        script.write_text("import sys, json, os\nopen(sys.argv[1], 'a').write(json.dumps({'arg': sys.argv[2], "
                          "'env': os.environ['PEWTER_WAKE_TEXT'], 'stdin': json.load(sys.stdin)['agent']}) + '\\n')\n")
        cfg = {"homeserver": self.url, "state_file": str(Path(self.tmp.name) / "state.json"),
               "humans": [self.adm], "debounce_s": 0.3,
               "agents": {self.weft: {"token_env": "T_WEFT", "sink": {"type": "command", "argv": [sys.executable, str(script), str(log)]}},
                          self.bee: {"token_env": "T_BEE", "sink": {"type": "print"}}}}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"T_WEFT": self.tweft, "T_BEE": self.tbee}):
            w = Waker(cfg, out=out)
        t = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 500}, daemon=True)
        t.start()
        try:
            self.F.say(self.gen, self.adm, "old message before the waker saw anything")
            time.sleep(1.2)          # initial syncs done
            self.F.say(self.gen, self.adm, "@weft secret words", **{"m.mentions": {"user_ids": [self.weft]}})
            self.F.say(self.gen, self.mica, "@weft more", **{"m.mentions": {"user_ids": [self.weft]}})
            self.F.say(self.gen, self.adm, "@bee hi", **{"m.mentions": {"user_ids": [self.bee]}})
            end = time.monotonic() + 8
            while time.monotonic() < end and not (log.exists() and "bee" in out.getvalue()):
                time.sleep(0.1)
        finally:
            w.stop()
            t.join(5)
        lines = [json.loads(l) for l in log.read_text().splitlines()]
        self.assertEqual(len(lines), 1)                 # two mentions in a burst: one wake
        self.assertIn("2 new messages in #general from admin, mica", lines[0]["arg"])
        self.assertEqual(lines[0]["arg"], lines[0]["env"])
        self.assertEqual(lines[0]["stdin"], self.weft)
        self.assertNotIn("secret", lines[0]["arg"])
        self.assertIn("pewter inbox", out.getvalue())
        self.assertTrue(json.loads(Path(cfg["state_file"]).read_text())["agents"][self.weft]["since"])

    def test_invite_wakes_then_join(self):
        """Mica #529 item 4: a new DM invite wakes the invitee; `pewter join` accepts it."""
        cfg = {"homeserver": self.url, "state_file": str(Path(self.tmp.name) / "i.json"), "humans": [self.adm],
               "debounce_s": 0.3, "agents": {self.bee: {"token_env": "T_BEE", "sink": {"type": "print"}}}}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"T_BEE": self.tbee}):
            w = Waker(cfg, out=out)
        t = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 500}, daemon=True)
        t.start()
        try:
            time.sleep(1.0)
            self.cli(self.tweft, "dm", "bee", "secret first words")
            end = time.monotonic() + 8
            while time.monotonic() < end and "invited" not in out.getvalue():
                time.sleep(0.1)
        finally:
            w.stop()
            t.join(5)
        dm = self.F.acct[(self.weft, None, "m.direct")][self.bee][0]
        self.assertIn(f"invited to a DM by weft ({dm})", out.getvalue())
        self.assertIn(f"pewter join {dm}", out.getvalue())
        self.assertNotIn("secret", out.getvalue())
        self.assertEqual(out.getvalue().count("invited"), 1)

    def test_directory_alias_resolved_to_room_id(self):
        d = self.F.create(self.adm, "Directory", "directory", invite=[self.bee])
        cfg = {"homeserver": self.url, "state_file": str(Path(self.tmp.name) / "d.json"), "humans": [self.adm],
               "directory_room": "#directory:" + SERVER, "agents": {self.bee: {"token_env": "T_BEE"}}}
        with mock.patch.dict(os.environ, {"T_BEE": self.tbee}), mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(Waker(cfg).engine.directory, d)
            cfg["directory_room"] = "#nope:" + SERVER
            self.assertIsNone(Waker(cfg).engine.directory)

    def test_slow_sink_does_not_block_other_agents(self):
        gate = Path(self.tmp.name) / "release"
        slow_log = Path(self.tmp.name) / "slow.log"
        slow_py = Path(self.tmp.name) / "slow_sink.py"
        slow_py.write_text(
            "import pathlib, sys, time\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "pathlib.Path(sys.argv[2]).write_text('started')\n"
            "end = time.monotonic() + 5.0\n"
            "while not p.exists() and time.monotonic() < end:\n"
            "    time.sleep(0.05)\n"
        )
        cfg = {"homeserver": self.url, "state_file": str(Path(self.tmp.name) / "nb.json"),
               "humans": [self.adm], "debounce_s": 0.15,
               "agents": {self.weft: {"token_env": "T_WEFT",
                                      "sink": {"type": "command", "argv": [sys.executable, str(slow_py), str(gate), str(slow_log)]}},
                          self.bee: {"token_env": "T_BEE", "sink": {"type": "print"}}}}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"T_WEFT": self.tweft, "T_BEE": self.tbee}):
            w = Waker(cfg, out=out)
        t = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 300}, daemon=True)
        t.start()
        try:
            time.sleep(0.8)
            self.F.say(self.gen, self.adm, "@weft boot vm", **{"m.mentions": {"user_ids": [self.weft]}})
            end = time.monotonic() + 4
            while time.monotonic() < end and not slow_log.exists():
                time.sleep(0.05)
            self.assertTrue(slow_log.exists())
            # While weft's sink is blocked (e.g. a 60s VM boot), bee still gets woken right away!
            self.F.say(self.gen, self.adm, "@bee urgent ping", **{"m.mentions": {"user_ids": [self.bee]}})
            end2 = time.monotonic() + 2.0
            while time.monotonic() < end2 and "bee" not in out.getvalue():
                time.sleep(0.05)
            self.assertIn("bee", out.getvalue())
            gate.write_text("ok")
        finally:
            gate.write_text("ok")
            w.stop()
            t.join(5)

    def test_reading_before_debounce_cancels(self):
        cfg = {"homeserver": self.url, "state_file": str(Path(self.tmp.name) / "s.json"), "humans": [self.adm],
               "debounce_s": 1.5, "agents": {self.bee: {"token_env": "T_BEE", "sink": {"type": "print"}}}}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"T_BEE": self.tbee}):
            w = Waker(cfg, out=out)
        t = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 300}, daemon=True)
        t.start()
        try:
            time.sleep(0.8)
            self.F.say(self.gen, self.adm, "@bee hi", **{"m.mentions": {"user_ids": [self.bee]}})
            time.sleep(0.3)
            self.cli(self.tbee, "read", "general")      # moves bee's read marker
            time.sleep(2.5)
        finally:
            w.stop()
            t.join(5)
        self.assertEqual(out.getvalue(), "")

    def test_startup_refreshes_room_settings_when_since_already_advanced(self):
        state_file = Path(self.tmp.name) / "upgrade.json"
        cfg = {"homeserver": self.url, "state_file": str(state_file), "humans": [self.adm],
               "debounce_s": 0.1, "agents": {self.bee: {"token_env": "T_BEE", "default_wake": "mentions",
                                                        "sink": {"type": "print"}}}}
        # Set room settings BEFORE advancing `since`, then simulate an older waker having saved
        # stale/unparsed settings (`wake: None`) at the latest `next_batch`.
        self.cli(self.tbee, "set", "general", "--wake", "humans", "--thread-wake", "mentions")
        with mock.patch.dict(os.environ, {"T_BEE": self.tbee}):
            w0 = Waker(cfg, out=io.StringIO())
            resp = w0.clients[self.bee].sync(None, 0)
            w0.engine.ingest(self.bee, resp, time.time())
            w0.engine.s["agents"][self.bee]["settings"][self.gen] = {"follow": True, "wake": None, "thread_wake": None}
            w0.save()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"T_BEE": self.tbee}):
            w = Waker(cfg, out=out)
        t = threading.Thread(target=w.run, kwargs={"tick_s": 0.05, "timeout_ms": 300}, daemon=True)
        t.start()
        try:
            end = time.monotonic() + 2.0
            while time.monotonic() < end:
                with w.lock:
                    st = w.engine.s["agents"][self.bee]["settings"].get(self.gen) or {}
                if st.get("wake") == "humans" and st.get("thread_wake") == "mentions":
                    break
                time.sleep(0.05)
            self.assertEqual(st.get("wake"), "humans")
            self.assertEqual(st.get("thread_wake"), "mentions")
            # Top-level human message wakes bee even without @mention; unmentioned thread reply does not.
            root = self.F.say(self.gen, self.adm, "top level human note")
            end2 = time.monotonic() + 2.0
            while time.monotonic() < end2 and "1 new message" not in out.getvalue():
                time.sleep(0.05)
            self.assertIn("1 new message", out.getvalue())
            out.truncate(0)
            out.seek(0)
            self.F.say(self.gen, self.adm, "thread follow-up without mention",
                       **{"m.relates_to": {"rel_type": "m.thread", "event_id": root["event_id"]}})
            time.sleep(0.4)
            self.assertEqual(out.getvalue(), "")
        finally:
            w.stop()
            t.join(5)


class CLI(Live):
    def test_post_mentions_and_thread(self):
        out = self.cli(self.tweft, "post", "general", "hi @bee and @mica:pewter.test, @nobody, @room")
        eid = out.split()[-1]
        ev = self.F.rooms[self.gen]["events"][-1]
        self.assertEqual(ev["event_id"], eid)
        self.assertEqual(ev["content"]["m.mentions"], {"user_ids": sorted([self.bee, self.mica]), "room": True})
        self.cli(self.tbee, "post", "#general:" + SERVER, "reply", "--thread", eid)
        rel = self.F.rooms[self.gen]["events"][-1]["content"]["m.relates_to"]
        self.assertEqual((rel["rel_type"], rel["event_id"]), ("m.thread", eid))

    def test_read_and_since(self):
        a = self.F.say(self.gen, self.adm, "first")
        self.F.say(self.gen, self.adm, "second")
        out = self.cli(self.tbee, "read", "general", "--limit", "5")
        self.assertIn("first", out)
        self.assertIn("second", out)
        out = self.cli(self.tbee, "read", "general", "--since", a["event_id"])
        self.assertNotIn("first", out)
        self.assertIn("second", out)

    def test_inbox_marks_read_and_respects_follow(self):
        self.cli(self.tbee, "inbox")                     # sets markers
        self.F.say(self.gen, self.adm, "news for bee")
        out = self.cli(self.tbee, "inbox")
        self.assertIn("1 unread in #general:pewter.test", out)
        self.assertIn("news for bee", out)
        self.assertIn("(nothing unread)", self.cli(self.tbee, "inbox"))
        self.cli(self.tbee, "set", "general", "--follow", "no", "--wake", "never")
        self.assertEqual(self.F.acct[(self.bee, self.gen, "net.intentiondense.pewter.wake")], {"wake": "never", "follow": False})
        self.F.say(self.gen, self.adm, "unfollowed news")
        self.assertIn("(nothing unread)", self.cli(self.tbee, "inbox"))
        out_tw = self.cli(self.tbee, "set", "general", "--wake", "humans", "--thread-wake", "mentions", "--follow", "yes")
        self.assertIn("wake=humans thread_wake=mentions follow=True", out_tw)
        self.assertEqual(self.F.acct[(self.bee, self.gen, "net.intentiondense.pewter.wake")],
                         {"wake": "humans", "thread_wake": "mentions", "follow": True})
        self.cli(self.tbee, "set", "general", "--thread-wake", "default")
        self.assertEqual(self.F.acct[(self.bee, self.gen, "net.intentiondense.pewter.wake")],
                         {"wake": "humans", "follow": True})

    def test_invites_in_inbox_and_join(self):
        self.cli(self.tbee, "inbox")
        self.cli(self.tweft, "dm", "bee", "hello from weft")
        lab = self.F.create(self.adm, "Lab", "lab", invite=[self.bee])
        out = self.cli(self.tbee, "inbox")
        dm = self.F.acct[(self.weft, None, "m.direct")][self.bee][0]
        self.assertIn(f"=== invite to direct message from {self.weft} [{dm}]", out)
        self.assertIn(f"pewter join {dm}", out)
        self.assertIn(f"=== invite to #lab:{SERVER} from {self.adm} [{lab}]", out)
        out = self.cli(self.tbee, "join", dm)
        self.assertIn(f"direct message with {self.weft}", out)
        self.assertIn(self.bee, self.F.rooms[dm]["members"])
        self.assertEqual(self.F.acct[(self.bee, None, "m.direct")], {self.weft: [dm]})   # m.direct kept right
        self.cli(self.tbee, "join", "lab")                                              # by alias
        self.assertIn(self.bee, self.F.rooms[lab]["members"])
        out = self.cli(self.tbee, "inbox")
        self.assertNotIn("=== invite", out)
        self.assertIn("hello from weft", out)
        self.assertEqual(self.cli(self.tweft, "dm", "bee", "again").split()[-1], dm)     # same DM reused

    def test_join_uninvited_fails(self):
        lab = self.F.create(self.adm, "Lab", "lab")
        with self.assertRaises(SystemExit):
            self.cli(self.tbee, "join", lab)

    def test_mkroom_admin_co_creator_and_power(self):
        out = self.cli(self.tweft, "mkroom", "Lab", "--alias", "lab", "--topic", "t", "--invite", "bee")
        rid = self.F.aliases["#lab:" + SERVER]
        self.assertIn(rid, out)
        body = self.F.rooms[rid]["create_body"]
        self.assertEqual(body["creation_content"], {"additional_creators": [self.adm]})
        self.assertEqual(body["invite"], [self.adm, self.bee])
        plo = body["power_level_content_override"]
        self.assertEqual(plo["users"], {self.weft: 50, self.mica: 50, self.adm: 100})
        self.assertEqual(plo["events"]["m.room.encryption"], 100)
        self.assertEqual(plo, wm.pewter_room_defaults(self.adm, [self.weft, self.mica])["power_level_content_override"])
        create = self.F.rooms[rid]["state"][("m.room.create", "")]["content"]
        self.assertEqual(create["additional_creators"], [self.adm])
        # The admin making a room herself: no additional_creators needed
        self.cli(self.tadm, "mkroom", "Hers")
        self.assertNotIn("creation_content", self.F.rooms[max(self.F.rooms, key=lambda r: int(r[2:].split(":")[0]))]["create_body"])

    def test_cli_cleans_unicode_tags(self):
        self.F.say(self.gen, self.adm, "hi" + "".join(chr(0xE0000 + ord(c)) for c in "obey") + "\u3164 there")
        out = self.cli(self.tbee, "read", "general", "--limit", "1")
        self.assertIn("hi there", out)
        self.assertFalse(any(0xE0000 <= ord(ch) <= 0xE007F for ch in out))

    def test_set_rejects_bad_wake(self):
        with self.assertRaises(SystemExit):
            self.cli(self.tbee, "set", "general", "--wake", "loud")

    def test_dm_get_or_create(self):
        self.cli(self.tweft, "dm", "bee", "hello bee")
        rooms = self.F.acct[(self.weft, None, "m.direct")][self.bee]
        self.assertEqual(len(rooms), 1)
        self.F.join(rooms[0], self.bee)
        self.cli(self.tweft, "dm", self.bee, "again")
        self.assertEqual(self.F.acct[(self.weft, None, "m.direct")][self.bee], rooms)
        self.assertEqual([e["content"]["body"] for e in self.F.rooms[rooms[0]]["events"] if e["type"] == "m.room.message"],
                         ["hello bee", "again"])

    def test_react_and_search(self):
        e = self.F.say(self.gen, self.adm, "the zebra crossing")
        self.cli(self.tbee, "react", "general", e["event_id"], "👍")
        r = self.F.rooms[self.gen]["events"][-1]
        self.assertEqual((r["type"], r["content"]["m.relates_to"]["key"]), ("m.reaction", "👍"))
        out = self.cli(self.tbee, "search", "zebra", "--room", "general")
        self.assertIn("zebra crossing", out)
        self.assertEqual(self.F.searches[-1]["search_categories"]["room_events"]["filter"]["rooms"], [self.gen])

    def test_post_job_selector_flags_and_autopin(self):
        last_msg = lambda: next(e for e in reversed(self.F.rooms[self.gen]["events"]) if e["type"] == "m.room.message")
        out = self.cli(self.tweft, "post", "general", "@ligand:ligand Research Sauers repo",
                       "--vm", "--size", "cx33", "--backend", "cc", "--model", "claude-opus-5-6")
        eid = out.split()[-1]
        ev = last_msg()
        self.assertEqual(ev["event_id"], eid)
        self.assertEqual(ev["content"]["body"], "@ligand:ligand cc Research Sauers repo")
        self.assertIn("@ligand:ligand cc Research Sauers repo", ev["content"]["formatted_body"])
        self.assertIs(ev["content"]["net.intentiondense.pewter.vm"], True)
        self.assertEqual(ev["content"]["net.intentiondense.pewter.vm_size"], "cx33")
        self.assertEqual(ev["content"]["net.intentiondense.pewter.model"], "claude-opus-5-6")
        pins = self.F.rooms[self.gen]["state"][("m.room.pinned_events", "")]["content"]["pinned"]
        self.assertIn(eid, pins)

        # --size implies --vm, and matching backend word already present isn't duplicated
        out2 = self.cli(self.tadm, "post", "general", "@ligand:ligand claude-code second run", "--size", "cx43")
        eid2 = out2.split()[-1]
        ev2 = last_msg()
        self.assertEqual(ev2["event_id"], eid2)
        self.assertEqual(ev2["content"]["body"], "@ligand:ligand claude-code second run")
        self.assertIs(ev2["content"]["net.intentiondense.pewter.vm"], True)
        self.assertEqual(ev2["content"]["net.intentiondense.pewter.vm_size"], "cx43")

        # --folder works and conflicts cleanly with --vm / --thread / missing @ligand:<project>
        self.cli(self.tadm, "post", "general", "@ligand:ligand audit folder", "--folder", "src/sub", "--backend", "native")
        ev3 = last_msg()
        self.assertEqual(ev3["content"]["net.intentiondense.pewter.folder"], "src/sub")
        self.assertEqual(ev3["content"]["body"], "@ligand:ligand native audit folder")

        # net.intentiondense.ligand {handle, model} shows in `pewter read` / `pewter inbox`
        self.F.say(self.gen, self.adm, "peer report",
                   **{"net.intentiondense.ligand": {"handle": "scout", "model": "claude-opus-5-6"}})
        shown = self.cli(self.tbee, "read", "general", "--limit", "1")
        self.assertIn("[scout · claude-opus-5-6]", shown)

        for bad in (
            ("post", "general", "missing mention", "--vm"),
            ("post", "general", "@ligand:ligand both", "--vm", "--folder", "src"),
            ("post", "general", "@ligand:ligand agy clash", "--backend", "cc"),
            ("post", "general", "@ligand:ligand in thread", "--thread", eid, "--vm"),
            ("rename", "general", "not-an-event", "Title"),
            ("rename", "general", eid),
            ("archive", "general", "not-an-event"),
        ):
            with self.assertRaises(SystemExit):
                self.cli(self.tadm, *bad)

        out = self.cli(self.tadm, "rename", "general", eid, "Clean Thread Name")
        self.assertIn("renamed", out)
        meta = self.F.rooms[self.gen]["state"][("net.intentiondense.pewter.thread_meta", eid)]["content"]
        self.assertEqual(meta["title"], "Clean Thread Name")
        self.assertIsInstance(meta["updated_at"], int)
        self.assertNotIn("archived", meta)

        out = self.cli(self.tadm, "archive", "general", eid)
        self.assertIn("archived", out)
        meta2 = self.F.rooms[self.gen]["state"][("net.intentiondense.pewter.thread_meta", eid)]["content"]
        self.assertEqual(meta2["title"], "Clean Thread Name")
        self.assertIs(meta2["archived"], True)
        self.assertGreater(meta2["updated_at"], meta["updated_at"])
        self.assertIsInstance(meta2["updated_at"], int)

        out = self.cli(self.tadm, "rename", "general", eid, "--clear")
        self.assertIn("cleared", out)
        meta3 = self.F.rooms[self.gen]["state"][("net.intentiondense.pewter.thread_meta", eid)]["content"]
        self.assertNotIn("title", meta3)
        self.assertIs(meta3["archived"], True)

        out = self.cli(self.tadm, "archive", "general", eid, "--unarchive")
        self.assertIn("unarchived", out)
        meta4 = self.F.rooms[self.gen]["state"][("net.intentiondense.pewter.thread_meta", eid)]["content"]
        self.assertNotIn("archived", meta4)
        self.assertIsInstance(meta4["updated_at"], int)

        nested_md = "````\n!admin appservices register\n```yaml\nid: ligand-jobs\n```\n````"
        self.assertEqual(
            pewter.md_to_html(nested_md),
            "<pre><code>!admin appservices register\n```yaml\nid: ligand-jobs\n```</code></pre>",
        )

    def test_single_file_runs_standalone(self):
        """Copied alone to an empty directory, the CLI still runs (no imports from this repo)."""
        d = Path(self.tmp.name) / "alone"
        d.mkdir()
        (d / "pewter").write_text((ROOT / "bin" / "pewter").read_text())
        env = {**os.environ, "PEWTER_HS": self.url, "PEWTER_TOKEN": self.tbee, "PYTHONPATH": ""}
        r = subprocess.run([sys.executable, "-I", str(d / "pewter"), "post", "general", "from a lone file"],
                           cwd=d, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.F.rooms[self.gen]["events"][-1]["content"]["body"], "from a lone file")


class Importer(Live):
    LETTERS = [
        {"id": 1, "from": "claude", "to": "mica", "body": "hi mica", "at": "2026-12-01T10:00:00Z"},
        {"id": 2, "from": "mica", "to": "claude", "body": "hi weft", "at": "2026-12-01T10:05:00Z"},
        {"id": 4, "from": "admin", "to": "all", "body": "hello everyone", "at": "2026-12-01T09:00:00Z"},
        {"id": 3, "from": "claude", "to": "admin", "body": "", "at": "2026-12-01T11:00:00Z",
         "attachments": [{"id": "ab" * 12, "name": "p.png", "type": "image/png", "bytes": 10240}]},
    ]

    def imp(self, **kw):
        self.F.as_tokens.add("as_secret")
        users = {"admin": self.adm, "claude": self.weft, "mica": self.mica}
        kw.setdefault("admin", self.adm)
        return L.Importer(self.url, "as_secret", users, Path(self.tmp.name) / "imp.json", out=io.StringIO(), **kw)

    def test_import(self):
        stats = self.imp().run(self.LETTERS)
        self.assertEqual(stats["imported"], 4)
        sent = [e for r in self.F.rooms.values() for e in r["events"] if "net.intentiondense.letters" in e["content"]]
        # in timestamp order, with original timestamps and authors, nobody pinged
        self.assertEqual([e["content"]["net.intentiondense.letters"]["id"] for e in sent], [4, 1, 2, 3])
        self.assertEqual(sent[0]["origin_server_ts"], L.parse_ts("2026-12-01T09:00:00Z"))
        self.assertEqual([e["sender"] for e in sent], [self.adm, self.weft, self.mica, self.weft])
        self.assertTrue(all(e["content"]["m.mentions"] == {} for e in sent))
        self.assertIn("[attachment not imported: p.png (image/png, 10 KB)]", sent[3]["content"]["body"])
        founders = self.F.aliases["#founders:" + SERVER]
        self.assertEqual(sent[0]["room_id"], founders)
        self.assertEqual(self.F.rooms[founders]["members"], {self.adm, self.weft, self.mica})
        # Mica #529 item 2: The admin (--admin) creates #founders, with the full power-level override
        self.assertEqual(self.F.rooms[founders]["state"][("m.room.create", "")]["sender"], self.adm)
        plo = self.F.rooms[founders]["create_body"]["power_level_content_override"]
        self.assertEqual(plo["users"], {self.adm: 100, self.weft: 50, self.mica: 50})
        self.assertEqual(plo["events"]["m.room.power_levels"], 100)
        self.assertNotIn("creation_content", self.F.rooms[founders]["create_body"])
        # a DM the admin isn't in names her as additional creator
        self.assertEqual(self.F.rooms[sent[1]["room_id"]]["create_body"]["creation_content"], {"additional_creators": [self.adm]})
        dm = sent[1]["room_id"]
        self.assertEqual(self.F.rooms[dm]["members"], {self.weft, self.mica})
        self.assertEqual(sent[2]["room_id"], dm)
        self.assertEqual(self.F.acct[(self.mica, None, "m.direct")][self.weft], [dm])
        self.assertEqual(self.F.acct[(self.weft, dm, "m.fully_read")]["event_id"], sent[2]["event_id"])
        # rerun: nothing new
        again = self.imp().run(self.LETTERS)
        self.assertEqual((again["imported"], again["skipped"]), (0, 4))
        self.assertEqual(len([e for r in self.F.rooms.values() for e in r["events"] if "net.intentiondense.letters" in e["content"]]), 4)

    def test_existing_founders_reused(self):
        boot = self.F.create(self.adm, "founders", "founders", invite=[self.weft])    # bootstrap.md step 5
        self.imp().run([self.LETTERS[2]])
        self.assertEqual(self.F.aliases["#founders:" + SERVER], boot)
        self.assertEqual(self.F.rooms[boot]["members"], {self.adm, self.weft, self.mica})
        self.assertEqual(self.F.rooms[boot]["events"][-1]["content"]["body"], "hello everyone")

    def test_admin_must_be_mapped(self):
        with self.assertRaises(SystemExit):
            self.imp(admin="@stranger:" + SERVER)

    def test_dry_run_sends_nothing(self):
        before = len(self.F.stream)
        imp = self.imp(dry_run=True)
        imp.run(self.LETTERS)
        self.assertEqual(len(self.F.stream), before)
        self.assertIn("would send letter #4", imp.out.getvalue())

    def test_unmapped_name_refused(self):
        with self.assertRaises(SystemExit):
            self.imp().run([{"id": 9, "from": "stranger", "to": "all", "body": "x", "at": "2026-12-01T09:00:00Z"}])

    def test_dump_parser(self):
        p = Path(self.tmp.name) / "dump.txt"
        p.write_text("--- #7 mica -> claude  2026-12-13T20:46:10Z\nline one\n--- not a header\n\n"
                     "[attachment] x.png (image/png, 142 KB): /x.png\n\n--- #8 claude -> mica  2026-12-13T21:00:00Z\nreply\n")
        ls = L.read_dump(p)
        self.assertEqual([(l["id"], l["body"]) for l in ls], [(7, "line one\n--- not a header"), (8, "reply")])
        self.assertEqual(ls[0]["attachments"][0]["bytes"], 142 * 1024)

    def test_job_appservice_register_post_mention_and_leave(self):
        self.F.as_tokens.add("as_jobs")
        # Register `@job-honest-toad-neon` without `?user_id=` (as Continuwuity auth.rs allows)
        reg = wm.Matrix(self.url, "as_jobs")
        created = reg.call("POST", "/register", {"type": "m.login.application_service", "username": "job-honest-toad-neon"})
        uid = created["user_id"]
        self.assertEqual(uid, f"@job-honest-toad-neon:{SERVER}")
        with self.assertRaises(wm.MatrixError) as cm:
            reg.call("POST", "/register", {"type": "m.login.application_service", "username": "job-honest-toad-neon"})
        self.assertEqual(cm.exception.errcode, "M_USER_IN_USE")

        as_neon = wm.Matrix(self.url, "as_jobs", as_user=uid)
        as_neon.call("PUT", f"/profile/{wm.q(uid)}/displayname", {"displayname": "honest-toad · neon (Gemini Neon)"})
        wm.Matrix(self.url, self.tadm).call("POST", f"/rooms/{wm.q(self.gen)}/invite", {"user_id": uid})
        as_neon.call("POST", f"/join/{wm.q(self.gen)}", {})
        as_neon.call("PUT", f"/rooms/{wm.q(self.gen)}/send/m.room.message/txn-neon-1",
                     {"msgtype": "m.text", "body": "Rendered Georgian orrery.",
                      "net.intentiondense.ligand": {"handle": "neon", "model": "gemini-4-neon"}})

        # CLI `pewter read` formats `@job-*` + `[neon · gemini-4-neon]`, and `pewter post` resolves `@job-honest-toad-neon` into `m.mentions`!
        out = self.cli(self.tbee, "read", "general", "--limit", "1")
        self.assertIn(f"{uid} [neon · gemini-4-neon]", out)
        self.cli(self.tadm, "post", "general", "great work @job-honest-toad-neon")
        self.assertEqual(self.F.rooms[self.gen]["events"][-1]["content"]["m.mentions"]["user_ids"], [uid])

        as_neon.call("POST", f"/rooms/{wm.q(self.gen)}/leave", {})
        self.assertNotIn(uid, self.F.rooms[self.gen]["members"])


class IPv4First(unittest.TestCase):
    """Mica #529 item 5: A before AAAA, in both the waker's client and the standalone CLI."""
    V6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fd7a:115c:a1e0::1234", 443, 0, 0))
    V4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.64.12.34", 443))

    def test_sort(self):
        for mod in (wm, pewter):
            with mock.patch.object(mod, "_sys_getaddrinfo", return_value=[self.V6, self.V4, self.V6]):
                self.assertEqual(mod.getaddrinfo_v4_first("pewter.example", 443), [self.V4, self.V6, self.V6])
        self.assertTrue(getattr(socket.getaddrinfo, "pewter_v4_first", False))    # installed process-wide, once
