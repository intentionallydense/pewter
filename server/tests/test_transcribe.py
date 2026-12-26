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


if __name__ == "__main__":
    unittest.main()
