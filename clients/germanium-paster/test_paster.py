import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from pewter_dictate_paster import (
    DictatePoller,
    FatalAuthError,
    MacHelperBackend,
    build_arg_parser,
    login_device_token,
    read_token,
)


class _FakeDictateServer:
    def __init__(self):
        self.epoch = "ep-1"
        self.head = 5
        self.events_by_after: dict[str | None, dict] = {}
        self.seen_queries: list[dict] = []
        self.seen_auth: list[str] = []
        self.status_override: int | None = None
        self.login_calls: list[dict] = []

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                if self.path == "/_matrix/client/v3/login":
                    n = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(n).decode("utf-8"))
                    outer.login_calls.append(body)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps(
                            {
                                "user_id": "@sylvia:pewter.intentiondense.net",
                                "device_id": "GERMANIUM1",
                                "access_token": "syt_secret_device_tok",
                            }
                        ).encode("utf-8")
                    )
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path != "/_pewter/dictate/events":
                    self.send_response(404)
                    self.end_headers()
                    return
                outer.seen_auth.append(self.headers.get("Authorization", ""))
                qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                outer.seen_queries.append(qs)
                if outer.status_override is not None:
                    self.send_response(outer.status_override)
                    self.end_headers()
                    return
                after_key = qs.get("after")
                payload = outer.events_by_after.get(
                    after_key,
                    {"epoch": outer.epoch, "items": [], "next": outer.head},
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class DictatePasterTests(unittest.TestCase):
    def setUp(self):
        self.srv = _FakeDictateServer()

    def tearDown(self):
        self.srv.close()

    def test_initial_sync_omits_after_and_never_replays_history(self):
        pasted = []
        self.srv.events_by_after[None] = {
            "epoch": "ep-1",
            "items": [{"id": "old-1", "seq": 5, "text": "stale startup text", "source": "watch", "ts": 1000.0}],
            "next": 5,
        }
        self.srv.events_by_after["5"] = {
            "epoch": "ep-1",
            "items": [{"id": "new-6", "seq": 6, "text": "  check the loss curve  ", "source": "watch", "ts": 1005.0}],
            "next": 6,
        }
        poller = DictatePoller(
            self.srv.base_url,
            lambda: "tok-123",
            lambda text, iid, src: pasted.append((text, iid, src)),
            wait_s=1,
            max_age_s=30.0,
            now_fn=lambda: 1010.0,
        )
        self.assertEqual(poller.step(), 0)
        self.assertEqual(self.srv.seen_queries[0], {"wait": "1"})
        self.assertEqual(self.srv.seen_auth[0], "Bearer tok-123")
        self.assertEqual(poller.after, 5)
        self.assertEqual(pasted, [])

        self.assertEqual(poller.step(), 1)
        self.assertEqual(self.srv.seen_queries[1], {"wait": "1", "after": "5"})
        self.assertEqual(pasted, [("check the loss curve", "new-6", "watch")])
        self.assertEqual(poller.after, 6)

    def test_filters_mac_source_stale_age_empty_and_duplicates(self):
        pasted = []
        poller = DictatePoller(
            self.srv.base_url,
            lambda: "tok",
            lambda text, iid, src: pasted.append((text, iid, src)),
            max_age_s=30.0,
            trailing_space=True,
            now_fn=lambda: 2000.0,
        )
        # Initial head sync
        poller.process_payload({"epoch": "ep-1", "items": [], "next": 10})
        count = poller.process_payload(
            {
                "epoch": "ep-1",
                "items": [
                    {"id": "a", "seq": 11, "text": "from mac mic", "source": "mac", "ts": 1999.0},
                    {"id": "b", "seq": 12, "text": "too old from sleep", "source": "watch", "ts": 1950.0},
                    {"id": "c", "seq": 13, "text": "   ", "source": "watch", "ts": 1999.0},
                    {"id": "d", "seq": 14, "text": "run pewter inbox", "source": "watch", "ts": 1995.0},
                    {"id": "d", "seq": 14, "text": "run pewter inbox", "source": "watch", "ts": 1995.0},
                ],
                "next": 14,
            }
        )
        self.assertEqual(count, 1)
        self.assertEqual(pasted, [("run pewter inbox ", "d", "watch")])

    def test_epoch_change_resyncs_cursor_cleanly(self):
        pasted = []
        poller = DictatePoller(
            self.srv.base_url,
            lambda: "tok",
            lambda text, iid, src: pasted.append((text, iid, src)),
            now_fn=lambda: 3000.0,
        )
        poller.process_payload({"epoch": "ep-1", "items": [], "next": 42})
        self.assertEqual(poller.after, 42)

        # Daemon restarted: seq reset to 0 with new epoch "ep-2"
        poller.process_payload({"epoch": "ep-2", "items": [], "next": 0})
        self.assertEqual(poller.epoch, "ep-2")
        self.assertEqual(poller.after, 0)

        # Subsequent event on ep-2 pastes normally
        poller.process_payload(
            {
                "epoch": "ep-2",
                "items": [{"id": "fresh-1", "seq": 1, "text": "after restart", "source": "phone", "ts": 2999.0}],
                "next": 1,
            }
        )
        self.assertEqual(pasted, [("after restart", "fresh-1", "phone")])

    def test_401_raises_fatal_auth_error(self):
        self.srv.status_override = 401
        poller = DictatePoller(self.srv.base_url, lambda: "bad-tok", lambda *_: None, wait_s=1)
        with self.assertRaises(FatalAuthError):
            poller.step()

    def test_login_writes_0600_device_token(self):
        with tempfile.TemporaryDirectory() as td:
            tf = Path(td) / "pewter" / "dictate-token"
            info = login_device_token(self.srv.base_url, "sylvia", "hunter2", tf)
            self.assertEqual(info["device_id"], "GERMANIUM1")
            self.assertEqual(read_token(tf), "syt_secret_device_tok")
            mode = stat.S_IMODE(os.stat(tf).st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(self.srv.login_calls[0]["initial_device_display_name"], "germanium-dictate-paster")

    def test_after_arg_defaults_to_send_and_accepts_newline_or_none(self):
        ap = build_arg_parser()
        self.assertEqual(ap.parse_args([]).after, "send")
        self.assertEqual(ap.parse_args(["--after", "newline"]).after, "newline")
        self.assertEqual(ap.parse_args(["--after", "none"]).after, "none")
        self.assertEqual(MacHelperBackend(after="send").after, "send")
        self.assertEqual(MacHelperBackend(after="bogus").after, "none")


if __name__ == "__main__":
    unittest.main()
