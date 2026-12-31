"""Tests for Pewter's authenticated Whisper voice-to-text endpoint (`waker.transcribe`)."""
from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading
import unittest
import urllib.error
import urllib.request

from tests.test_live import Live
from waker import transcribe


class TranscribeTests(Live):
    def setUp(self):
        super().setUp()
        self.calls: list[tuple[bytes, str]] = []

        def fake_whisper(audio: bytes, ext: str, model: Path, threads: int, language: str) -> str:
            self.calls.append((audio, ext))
            raw = audio.decode("utf-8", "replace")
            if raw == "SILENCE":
                return transcribe.clean_transcript("[BLANK_AUDIO]\n (silence) ")
            return transcribe.clean_transcript(f"hello from whisper ({ext}) [BLANK_AUDIO]")

        self.svc = transcribe.TranscribeService(
            verifier=transcribe.AuthVerifier(self.url),
            model=Path(self.tmp.name) / "ggml-small.en.bin",
            transcribe_fn=fake_whisper,
            max_bytes=1024,
        )
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), transcribe.make_handler(self.svc))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def _post(self, body: bytes, token: str | None = None, ctype: str = "audio/webm;codecs=opus") -> tuple[int, dict]:
        headers = {"Content-Type": ctype}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/_pewter/transcribe",
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_requires_valid_matrix_bearer_token(self):
        code, body = self._post(b"fake-opus")
        self.assertEqual(code, 401)
        self.assertEqual(self.calls, [])

        code, body = self._post(b"fake-opus", token="not-a-real-token")
        self.assertEqual(code, 401)
        self.assertEqual(self.calls, [])

    def test_authenticated_transcribe_maps_mime_and_strips_blank_audio(self):
        code, body = self._post(b"fake-mp4-bytes", token=self.tweft, ctype="audio/mp4")
        self.assertEqual(code, 200)
        self.assertEqual(body, {"text": "hello from whisper (.m4a)", "user_id": self.weft})
        self.assertEqual(self.calls, [(b"fake-mp4-bytes", ".m4a")])

        # Silent clip cleans [BLANK_AUDIO] / (silence) down to ""
        code2, body2 = self._post(b"SILENCE", token=self.tweft, ctype="audio/webm;codecs=opus")
        self.assertEqual(code2, 200)
        self.assertEqual(body2["text"], "")

    def test_rejects_oversized_payload(self):
        code, body = self._post(b"x" * 2000, token=self.tweft)
        self.assertEqual(code, 413)
        self.assertIn("limit", body["error"])


class AudioCtxTests(unittest.TestCase):
    def test_audio_ctx_scales_with_clip_and_is_clamped(self):
        self.assertEqual(transcribe.audio_ctx_for(0.5), 384)
        self.assertEqual(transcribe.audio_ctx_for(2.1), 384)
        self.assertEqual(transcribe.audio_ctx_for(10.6), 704)
        self.assertEqual(transcribe.audio_ctx_for(26.0), 1472)
        self.assertEqual(transcribe.audio_ctx_for(60.0), 1500)
        for s in (1, 5, 9.9, 20):
            self.assertEqual(transcribe.audio_ctx_for(s) % 64 if transcribe.audio_ctx_for(s) < 1500 else 0, 0)
            self.assertGreaterEqual(transcribe.audio_ctx_for(s), (s + 3) * 50)


class DictateTests(TranscribeTests):
    """docs/dictate.md: POST /_pewter/dictate + long-poll GET /_pewter/dictate/events."""

    def _dpost(self, body: bytes, token, source="watch", cid=None, ctype="audio/wav"):
        headers = {"Content-Type": ctype, "X-Dictate-Source": source}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if cid:
            headers["X-Dictate-Id"] = cid
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/_pewter/dictate",
                                     data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _events(self, token, query=""):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/_pewter/dictate/events?{query}",
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_auth_required(self):
        self.assertEqual(self._dpost(b"a", None)[0], 401)
        self.assertEqual(self._events(None, "wait=0")[0], 401)
        self.assertEqual(self.calls, [])

    def test_post_returns_text_and_feeds_events(self):
        code, head = self._events(self.tweft, "wait=0")
        self.assertEqual((code, head["items"], head["next"]), (200, [], 0))
        code, body = self._dpost(b"clip", self.tweft)
        self.assertEqual(code, 200)
        self.assertEqual(body["text"], "hello from whisper (.wav)")
        self.assertEqual((body["seq"], body["source"], body["epoch"]), (1, "watch", head["epoch"]))
        code, ev = self._events(self.tweft, "after=0&wait=0")
        self.assertEqual([it["text"] for it in ev["items"]], ["hello from whisper (.wav)"])
        self.assertNotIn("ms", ev["items"][0])
        self.assertEqual(ev["next"], 1)

    def test_users_never_see_each_others_transcripts(self):
        self._dpost(b"clip", self.tweft)
        code, ev = self._events(self.tbee, "after=0&wait=0")
        self.assertEqual((code, ev["items"], ev["next"]), (200, [], 0))

    def test_no_after_means_only_new(self):
        self._dpost(b"old", self.tweft)
        code, ev = self._events(self.tweft, "wait=0")
        self.assertEqual((ev["items"], ev["next"]), ([], 1))

    def test_long_poll_wakes_on_new_transcript(self):
        out = {}
        t = threading.Thread(target=lambda: out.update(r=self._events(self.tweft, "after=0&wait=5")))
        t.start()
        import time; time.sleep(0.3)
        self._dpost(b"clip", self.tweft, source="mac")
        t.join(6)
        code, ev = out["r"]
        self.assertEqual([it["source"] for it in ev["items"]], ["mac"])

    def test_silence_not_broadcast(self):
        code, body = self._dpost(b"SILENCE", self.tweft)
        self.assertEqual((code, body["text"], body["seq"]), (200, "", None))
        self.assertEqual(self._events(self.tweft, "after=0&wait=0")[1]["items"], [])

    def test_retry_with_same_id_does_not_retranscribe(self):
        c1, b1 = self._dpost(b"clip", self.tweft, cid="u-1")
        c2, b2 = self._dpost(b"clip", self.tweft, cid="u-1")
        self.assertEqual((c1, c2), (200, 200))
        self.assertEqual((b1["id"], b1["seq"]), (b2["id"], b2["seq"]))
        self.assertTrue(b2["repeat"])
        self.assertEqual(len(self.calls), 1)
        # another user reusing the id is independent
        self.assertEqual(self._dpost(b"clip", self.tbee, cid="u-1")[1]["seq"], 1)
        self.assertEqual(len(self.calls), 2)

    def test_stopped_at_reports_arrival_lag(self):
        import time as _t
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/_pewter/dictate", data=b"clip", method="POST",
                                     headers={"Authorization": f"Bearer {self.tweft}", "Content-Type": "audio/wav",
                                              "X-Dictate-Stopped-At": str(_t.time() - 2.5)})
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read())
        self.assertTrue(2400 <= body["arrive_ms"] < 4000, body)
        self.assertEqual(self._dpost(b"clip", self.tweft)[1].get("arrive_ms"), None)

    def test_bad_headers_and_params(self):
        self.assertEqual(self._dpost(b"a", self.tweft, source="bad source!")[0], 400)
        self.assertEqual(self._dpost(b"a", self.tweft, cid="x" * 65)[0], 400)
        self.assertEqual(self._events(self.tweft, "after=abc")[0], 400)
        self.assertEqual(self._events(self.tweft, "wait=-1")[0], 400)
        self.assertEqual(self.calls, [])

    def test_stale_after_from_old_epoch_resets_to_head(self):
        self._dpost(b"clip", self.tweft)
        code, ev = self._events(self.tweft, "after=99&wait=0")
        self.assertEqual((ev["items"], ev["next"]), ([], 1))

    def test_keeps_last_n_only(self):
        self.svc.dictate.keep = 3
        for _ in range(5):
            self._dpost(b"clip", self.tweft)
        ev = self._events(self.tweft, "after=0&wait=0")[1]
        self.assertEqual([it["seq"] for it in ev["items"]], [3, 4, 5])


class JobControlBridgeTests(TranscribeTests):
    """POST /_pewter/jobs/<swm_*|ses_*>/<pause|resume|stop> authenticated Matrix -> ligand bridge."""

    def setUp(self):
        super().setUp()
        self.lig_calls: list[tuple[str, str, dict, dict]] = []

        class FakeLigandHandler(transcribe.BaseHTTPRequestHandler):
            outer = self
            def log_message(self, *a): pass
            def do_GET(self):
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                self.outer.lig_calls.append((self.command, self.path, {}, hdrs))
                if self.path.startswith("/api/pewter/projects"):
                    payload = {"projects": [{"name": "ligand", "folder": "~/src/ligand", "sandbox": True}]}
                elif self.path.startswith("/api/pewter/dirs"):
                    payload = {"path": "src", "dirs": [{"name": "ligand", "path": "src/ligand"}, {"name": "bio", "path": "src/bio"}]}
                else:
                    payload = {}
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                self.outer.lig_calls.append((self.command, self.path, body, hdrs))
                raw = json.dumps({"swarm": {"state": "ok"}, "path": self.path, **body}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_PATCH = do_POST

        self.lig_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLigandHandler)
        self.lig_srv.daemon_threads = True
        threading.Thread(target=self.lig_srv.serve_forever, daemon=True).start()
        self.key_file = Path(self.tmp.name) / "ligand-ctrl-key"
        self.key_file.write_text("lgk_test_owner_secret\n", encoding="utf-8")
        self.svc.ligand_url = f"http://127.0.0.1:{self.lig_srv.server_address[1]}"
        self.svc.ligand_key_file = self.key_file
        self.ligand_bot, _ = self.F.user("ligand")
        self.F._member(self.gen, self.ligand_bot, "join")
        self.F._emit(
            self.gen,
            "net.intentiondense.pewter.job",
            self.ligand_bot,
            {"swarm_id": "swm_alpha1", "session_id": "ses_solo9", "project": "ligand", "state": "running"},
            state_key="$rootJob1",
        )

    def tearDown(self):
        self.lig_srv.shutdown()
        self.lig_srv.server_close()
        super().tearDown()

    def _job_ctrl(self, target_id: str, action: str, payload: dict, token: str | None) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/_pewter/jobs/{target_id}/{action}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_requires_moderator_power_and_bound_job_state(self):
        # Unauthenticated -> 401
        self.assertEqual(self._job_ctrl("swm_alpha1", "pause", {"room_id": self.gen}, None)[0], 401)
        # Regular room member bee (power 0) -> 403, zero calls to ligand
        code_bee, err_bee = self._job_ctrl("swm_alpha1", "pause", {"room_id": self.gen}, self.tbee)
        self.assertEqual(code_bee, 403, err_bee)
        self.assertEqual(self.lig_calls, [])
        # Unbound swarm id not in room state -> 404
        code_unb, _ = self._job_ctrl("swm_other2", "pause", {"room_id": self.gen}, self.tweft)
        self.assertEqual(code_unb, 404)
        self.assertEqual(self.lig_calls, [])

    def test_moderator_and_v12_creator_forward_pause_resume_stop_and_session_interrupt(self):
        # Moderator weft (PL 50) pauses swarm -> POST /api/swarms/swm_alpha1/pause
        c1, b1 = self._job_ctrl("swm_alpha1", "pause", {"room_id": self.gen}, self.tweft)
        self.assertEqual(c1, 200, b1)
        self.assertEqual(self.lig_calls[-1][1], "/api/swarms/swm_alpha1/pause")
        self.assertEqual(self.lig_calls[-1][3]["authorization"], "Bearer lgk_test_owner_secret")
        self.assertEqual(self.lig_calls[-1][3]["x-ligand"], "1")

        # Room v12 creator without explicit entry in power_levels.users -> CREATOR_PL (1000) allowed!
        v12_room = self.F.create(self.adm, "Jobs", "jobs", invite=[self.weft, self.ligand_bot], power={self.weft: 50, self.ligand_bot: 50})
        self.F._member(v12_room, self.ligand_bot, "join")
        self.F._emit(
            v12_room,
            "net.intentiondense.pewter.job",
            self.ligand_bot,
            {"swarm_id": "swm_v12", "project": "pewter", "state": "paused"},
            state_key="$rootV12",
        )
        # Forged job state event sent by non-@ligand moderator weft -> ignored (404)!
        self.F._emit(
            self.gen,
            "net.intentiondense.pewter.job",
            self.weft,
            {"session_id": "ses_forged_by_mod", "project": "ligand", "state": "running"},
            state_key="$forgedRoot",
        )
        self.assertEqual(self._job_ctrl("ses_forged_by_mod", "stop", {"room_id": self.gen}, self.tweft)[0], 404)

        # GET /_pewter/jobs/projects works at power >= 50; GET /_pewter/jobs/dirs requires admin power >= 100!
        def job_get(subpath: str, token: str) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/_pewter/jobs/{subpath}",
                headers={"Authorization": f"Bearer {token}"},
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        cp, bp = job_get(f"projects?room_id={urllib.parse.quote(v12_room, safe='')}", self.tadm)
        self.assertEqual(cp, 200, bp)
        self.assertTrue(bp["can_pick_folder"])
        self.assertEqual(job_get(f"dirs?room_id={urllib.parse.quote(self.gen, safe='')}&path=src", self.tweft)[0], 403)
        self.assertEqual(job_get(f"dirs?room_id={urllib.parse.quote(v12_room, safe='')}&path=../etc", self.tadm)[0], 400)
        cd, bd = job_get(f"dirs?room_id={urllib.parse.quote(v12_room, safe='')}&path=src", self.tadm)
        self.assertEqual(cd, 200, bd)
        self.assertEqual(bd["dirs"][1]["path"], "src/bio")
        c2, b2 = self._job_ctrl("swm_v12", "resume", {"room_id": v12_room, "limits": {"tokens": 5_000_000}}, self.tadm)
        self.assertEqual(c2, 200, b2)
        self.assertEqual(self.lig_calls[-1][1], "/api/swarms/swm_v12/resume")
        self.assertEqual(self.lig_calls[-1][2], {"limits": {"tokens": 5_000_000}})

        # Swarm stop maps to ligand /end; solo session stop maps to /interrupt
        c3, _ = self._job_ctrl("swm_alpha1", "stop", {"room_id": self.gen}, self.tadm)
        self.assertEqual(c3, 200)
        self.assertEqual(self.lig_calls[-1][1], "/api/swarms/swm_alpha1/end")

        c4, _ = self._job_ctrl("ses_solo9", "stop", {"room_id": self.gen}, self.tweft)
        self.assertEqual(c4, 200)
        self.assertEqual(self.lig_calls[-1][1], "/api/sessions/ses_solo9/interrupt")
        self.assertEqual(self._job_ctrl("ses_solo9", "pause", {"room_id": self.gen}, self.tweft)[0], 400)

        # VM finish & resize require room admin (PL >= 100): moderator weft (PL 50) gets 403; admin/v12 creator forwards cleanly
        self.assertEqual(self._job_ctrl("ses_solo9", "finish", {"room_id": self.gen}, self.tweft)[0], 403)
        self.assertEqual(self._job_ctrl("swm_alpha1", "finish", {"room_id": self.gen}, self.tadm)[0], 400)
        c5, b5 = self._job_ctrl("ses_solo9", "finish", {"room_id": self.gen, "push": True}, self.tadm)
        self.assertEqual(c5, 200, b5)
        self.assertEqual(self.lig_calls[-1][1], "/api/sessions/ses_solo9/vm/finish")
        self.assertEqual(self.lig_calls[-1][2], {"push": True})

        self.assertEqual(self._job_ctrl("ses_solo9", "resize", {"room_id": self.gen, "server_type": "cx53"}, self.tweft)[0], 403)
        self.assertEqual(self._job_ctrl("swm_alpha1", "resize", {"room_id": self.gen, "server_type": "cx53"}, self.tadm)[0], 400)
        self.assertEqual(self._job_ctrl("ses_solo9", "resize", {"room_id": self.gen, "server_type": "../bad"}, self.tadm)[0], 400)
        c6, b6 = self._job_ctrl("ses_solo9", "resize", {"room_id": self.gen, "server_type": "cx53"}, self.tadm)
        self.assertEqual(c6, 200, b6)
        self.assertEqual(self.lig_calls[-1][1], "/api/sessions/ses_solo9/vm/resize")
        self.assertEqual(self.lig_calls[-1][2], {"server_type": "cx53"})

        # Backend/model switch (POST /_pewter/jobs/<ses>/model -> ligand PATCH /api/sessions/<ses>, admin only)
        self.assertEqual(self._job_ctrl("ses_solo9", "model", {"room_id": self.gen, "model": "claude-opus-5-5"}, self.tweft)[0], 403)
        self.assertEqual(self._job_ctrl("swm_alpha1", "model", {"room_id": self.gen, "model": "claude-opus-5-5"}, self.tadm)[0], 400)
        self.assertEqual(self._job_ctrl("ses_solo9", "model", {"room_id": self.gen}, self.tadm)[0], 400)
        self.assertEqual(self._job_ctrl("ses_solo9", "model", {"room_id": self.gen, "backend": "bogus"}, self.tadm)[0], 400)
        self.assertEqual(self._job_ctrl("ses_solo9", "model", {"room_id": self.gen, "model": "../bad"}, self.tadm)[0], 400)
        c7, b7 = self._job_ctrl("ses_solo9", "model", {"room_id": self.gen, "backend": "cc", "model": "claude-opus-5-5"}, self.tadm)
        self.assertEqual(c7, 200, b7)
        self.assertEqual(self.lig_calls[-1][0], "PATCH")
        self.assertEqual(self.lig_calls[-1][1], "/api/sessions/ses_solo9")
        self.assertEqual(self.lig_calls[-1][2], {"backend": "claude-code", "model": "claude-opus-5-5"})


if __name__ == "__main__":
    unittest.main()
