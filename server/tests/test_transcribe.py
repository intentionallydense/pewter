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


if __name__ == "__main__":
    unittest.main()
