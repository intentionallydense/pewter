#!/usr/bin/env python3
"""Authenticated voice-to-text endpoint (`POST /_pewter/transcribe`) for Pewter's web client.

Stdlib only; shells out to `ffmpeg` and `whisper-cli` (`whisper.cpp`) with `--nostdin` and a
single-worker semaphore (same flags and `ggml-small.en.bin` model as `personal-app` on `tin`).
Verifies the caller's `Authorization: Bearer <token>` against Continuwuity's `/account/whoami`
(cached by SHA-256 of token for 5 minutes) so only signed-in Pewter accounts can transcribe.

    python3 -I -m waker.transcribe \
        --homeserver http://127.0.0.1:6167 \
        --model /var/lib/personal-app/models/ggml-small.en.bin \
        --listen 127.0.0.1:6169
"""
from __future__ import annotations

import argparse
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MiB (~12 min of compressed Opus/AAC speech)
AUTH_TTL_S = 300.0
MAX_AUTH_CACHE = 256

EXT_BY_CTYPE = {
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/ogg": ".ogg",
    "application/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "video/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/wave": ".wav",
    "audio/x-wav": ".wav",
}

# whisper.cpp emits bracketed/parenthesized non-speech markers on silent or noisy clips.
BLANK_RE = re.compile(
    r"^(?:\[blank_audio\]|\(blank audio\)|\[silence\]|\(silence\)|\[music\]|\[inaudible\])+$",
    re.IGNORECASE,
)
INLINE_BLANK_RE = re.compile(r"\s*\[BLANK_AUDIO\]\s*", re.IGNORECASE)


def clean_transcript(raw: str) -> str:
    joined = " ".join(line.strip() for line in raw.splitlines() if line.strip())
    joined = INLINE_BLANK_RE.sub(" ", joined).strip()
    if not joined or BLANK_RE.match(joined):
        return ""
    return joined


def run_whisper(audio_bytes: bytes, ext: str, model: Path, threads: int = 4, language: str = "en") -> str:
    if not model.is_file():
        raise RuntimeError(f"whisper model not found at {model}")
    with tempfile.TemporaryDirectory(prefix="pewter-stt-") as tmp:
        root = Path(tmp)
        src = root / f"in{ext}"
        wav = root / "in.wav"
        out = root / "out"
        src.write_bytes(audio_bytes)
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(src),
                "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        cmd = [
            "whisper-cli", "-m", str(model), "-f", str(wav),
            "-t", str(threads), "-np", "-nt", "-otxt", "-of", str(out),
        ]
        if language:
            cmd.extend(["-l", language])
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        txt_path = out.with_suffix(".txt")
        if not txt_path.is_file():
            return ""
        return clean_transcript(txt_path.read_text(encoding="utf-8", errors="replace"))


class AuthVerifier:
    def __init__(self, homeserver: str, clock=time.monotonic):
        self.homeserver = homeserver.rstrip("/")
        self.clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[str, float]] = {}

    def verify(self, auth_header: str | None) -> str | None:
        if not auth_header or not auth_header.lower().startswith("bearer "):
            return None
        token = auth_header[7:].strip()
        if not token:
            return None
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = self.clock()
        with self._lock:
            cached = self._cache.get(digest)
            if cached and cached[1] > now:
                return cached[0]

        req = urllib.request.Request(
            f"{self.homeserver}/_matrix/client/v3/account/whoami",
            headers={"Authorization": f"Bearer {token}"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read(8192).decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError):
            return None

        if data.get("is_guest"):
            return None
        uid = data.get("user_id")
        if not isinstance(uid, str) or not uid.startswith("@"):
            return None

        with self._lock:
            if len(self._cache) >= MAX_AUTH_CACHE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[digest] = (uid, now + AUTH_TTL_S)
        return uid


class TranscribeService:
    def __init__(
        self,
        *,
        verifier: AuthVerifier,
        model: Path,
        threads: int = 4,
        language: str = "en",
        transcribe_fn=run_whisper,
        max_bytes: int = MAX_AUDIO_BYTES,
    ):
        self.verifier = verifier
        self.model = model
        self.threads = threads
        self.language = language
        self.transcribe_fn = transcribe_fn
        self.max_bytes = max_bytes
        self.sem = threading.Semaphore(1)


def make_handler(svc: TranscribeService):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pewter-transcribe"

        def log_message(self, fmt, *args):
            print(f"pewter-transcribe: {fmt % args}", file=sys.stderr, flush=True)

        def _json(self, status: int, body: dict):
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/_pewter/transcribe/health":
                return self._json(HTTPStatus.OK, {"ok": True})
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path != "/_pewter/transcribe":
                return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

            user_id = svc.verifier.verify(self.headers.get("Authorization"))
            if not user_id:
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "valid Matrix Bearer token required"})

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                return self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
            try:
                length = int(raw_len)
            except ValueError:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            if length <= 0:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "empty audio payload"})
            if length > svc.max_bytes:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "audio exceeds 15 MiB limit"})

            audio = self.rfile.read(length)
            if len(audio) != length:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "truncated audio upload"})

            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            ext = EXT_BY_CTYPE.get(ctype, ".webm")

            if not svc.sem.acquire(timeout=45.0):
                return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "transcriber busy, try again"})
            try:
                text = svc.transcribe_fn(audio, ext, svc.model, svc.threads, svc.language)
            except subprocess.CalledProcessError as e:
                err = (e.stderr or b"").decode("utf-8", "replace").strip()[:240]
                return self._json(HTTPStatus.BAD_REQUEST, {"error": f"audio decode/transcribe failed: {err or e.returncode}"})
            except subprocess.TimeoutExpired:
                return self._json(HTTPStatus.GATEWAY_TIMEOUT, {"error": "transcription timed out"})
            except Exception as e:
                return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)[:240]})
            finally:
                svc.sem.release()

            return self._json(HTTPStatus.OK, {"text": text, "user_id": user_id})

    return Handler


class ThreadingUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pewter Whisper voice-to-text HTTP daemon")
    ap.add_argument("--homeserver", default="http://127.0.0.1:6167", help="Continuwuity base URL for /whoami auth")
    ap.add_argument("--model", type=Path, required=True, help="Path to whisper.cpp ggml model (e.g. ggml-small.en.bin)")
    ap.add_argument("--threads", type=int, default=4, help="whisper-cli CPU threads")
    ap.add_argument("--language", default="en", help="Whisper language code (empty for auto)")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--listen", default="127.0.0.1:6169", help="host:port to bind (default 127.0.0.1:6169)")
    grp.add_argument("--socket", type=Path, help="Unix domain socket path instead of TCP")
    args = ap.parse_args(argv)

    svc = TranscribeService(
        verifier=AuthVerifier(args.homeserver),
        model=args.model,
        threads=args.threads,
        language=args.language,
    )
    handler = make_handler(svc)

    if args.socket:
        args.socket.parent.mkdir(parents=True, exist_ok=True)
        if args.socket.exists():
            args.socket.unlink()
        srv = ThreadingUnixServer(str(args.socket), handler)
        os.chmod(args.socket, 0o660)
    else:
        host, port_s = args.listen.rsplit(":", 1)
        srv = ThreadingHTTPServer((host, int(port_s)), handler)
        srv.daemon_threads = True

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
