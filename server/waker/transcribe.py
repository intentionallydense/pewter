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
import secrets
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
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


def audio_ctx_for(seconds: float) -> int:
    """Whisper encodes a padded 30 s window (1500 frames, 50/s) however short the clip, which is most of the
    latency for a 2-5 s dictation. Encode only the clip plus 3 s of slack, rounded up to 64 frames, never below
    384 (too small a context made whisper.cpp loop on a 10 s clip at -ac 512 in testing, 2026-12-26).
    Measured on tin, small.en, 8 threads: 2.1 s clip 1.84 -> 1.08 s; 10.6 s clip 2.20 -> 1.73 s, same text."""
    frames = int((seconds + 3.0) * 50)
    frames = -(-frames // 64) * 64
    return max(384, min(1500, frames))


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
        seconds = max(0.0, (wav.stat().st_size - 44) / 32000.0)  # 16 kHz mono s16 PCM
        if seconds < 27.0:
            cmd.extend(["-ac", str(audio_ctx_for(seconds))])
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


DICTATE_KEEP = 50          # transcripts kept per user, in memory only
DICTATE_IDS_KEEP = 200     # client X-Dictate-Id results remembered per user (retry idempotency)
DICTATE_MAX_WAITING = 3    # dictate uploads allowed to queue for the whisper worker
DICTATE_MAX_WAIT_S = 55.0  # long-poll ceiling (nginx proxy_read_timeout is 70 s)
DICTATE_SOURCE_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
DICTATE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")

JOB_ROUTE_RE = re.compile(r"^/_pewter/jobs/((?:swm|ses)_[A-Za-z0-9_]{1,64})/(pause|resume|stop|finish|resize|model)$")
VM_SERVER_TYPE_RE = re.compile(r"^[a-z0-9]{2,16}$")
JOB_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,80}$")
JOB_BACKEND_ALIASES = {
    "native": "native",
    "claude-code": "claude-code",
    "cc": "claude-code",
    "agy": "agy",
    "antigravity": "agy",
}
ROOM_ID_RE = re.compile(r"^![A-Za-z0-9._~+/=:-]{1,255}$")
LIGAND_SENDER_RE = re.compile(r"^@ligand(?:-[A-Za-z0-9._=/+-]+)?:", re.IGNORECASE)
JOB_STATE_TYPE = "net.intentiondense.pewter.job"
LEGACY_ROOM_VERSIONS = {str(v) for v in range(1, 12)}
MODERATOR_PL = 50
ADMIN_PL = 100
CREATOR_PL = 1000
MAX_JOB_CTRL_BYTES = 16384
MAX_REL_FOLDER_LEN = 512


def clean_rel_folder(raw: str) -> str | None:
    """Validate an optional home-relative directory query (`""` for `~`, or `"src/foo"`)."""
    s = raw.strip().strip("/")
    if not s:
        return ""
    if len(s) > MAX_REL_FOLDER_LEN or raw.strip().startswith(("/", "~")) or re.search(r"[\x00-\x1f\x7f\\]", s):
        return None
    parts = s.split("/")
    if any(not p or p in (".", "..") for p in parts):
        return None
    return s


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect refused ({code})", headers, fp)


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect)


def room_power_from_state(state: list[dict], user_id: str) -> int:
    """Compute `user_id`'s power level from Matrix `/rooms/{roomId}/state` events (Room v12+ aware)."""
    create = next((e for e in state if isinstance(e, dict) and e.get("type") == "m.room.create" and e.get("state_key") == ""), None)
    pl = next((e for e in state if isinstance(e, dict) and e.get("type") == "m.room.power_levels" and e.get("state_key") == ""), None)
    c = (create or {}).get("content") or {}
    if create and str(c.get("room_version", "1")) not in LEGACY_ROOM_VERSIONS:
        extra = c.get("additional_creators") if isinstance(c.get("additional_creators"), list) else []
        if user_id in {create.get("sender"), *(u for u in extra if isinstance(u, str))}:
            return CREATOR_PL
    if pl is None:
        return 100 if create and user_id == (c.get("creator") or create.get("sender")) else 0
    pc = pl.get("content") or {}
    users = pc.get("users") if isinstance(pc.get("users"), dict) else {}
    try:
        return int(users.get(user_id, pc.get("users_default", 0)))
    except (TypeError, ValueError):
        return 0


class DictateHub:
    """Per-user in-memory feed of finished dictation transcripts (docs/dictate.md).

    Nothing touches disk; everything is gone on restart, which `epoch` tells clients about.
    """

    def __init__(self, clock=time.time, keep: int = DICTATE_KEEP, ids_keep: int = DICTATE_IDS_KEEP):
        self.clock = clock
        self.keep = keep
        self.ids_keep = ids_keep
        self.epoch = secrets.token_hex(8)
        self._cond = threading.Condition()
        self._items: dict[str, list[dict]] = {}
        self._seq: dict[str, int] = {}
        self._ids: dict[str, dict[str, dict]] = {}
        self.waiting = 0

    def head(self, user: str) -> int:
        with self._cond:
            return self._seq.get(user, 0)

    def lookup(self, user: str, client_id: str | None) -> dict | None:
        if not client_id:
            return None
        with self._cond:
            return self._ids.get(user, {}).get(client_id)

    def add(self, user: str, text: str, source: str, ms: int, client_id: str | None = None,
            arrive_ms: int | None = None) -> dict:
        with self._cond:
            if client_id and client_id in self._ids.get(user, {}):
                return self._ids[user][client_id]
            item = {"id": secrets.token_hex(8), "seq": None, "text": text, "source": source,
                    "ts": round(self.clock(), 3), "ms": ms}
            if arrive_ms is not None:
                item["arrive_ms"] = arrive_ms
            if text:
                seq = self._seq.get(user, 0) + 1
                self._seq[user] = seq
                item["seq"] = seq
                items = self._items.setdefault(user, [])
                items.append({k: item[k] for k in ("id", "seq", "text", "source", "ts")})
                del items[:-self.keep]
                self._cond.notify_all()
            if client_id:
                ids = self._ids.setdefault(user, {})
                ids[client_id] = item
                while len(ids) > self.ids_keep:
                    ids.pop(next(iter(ids)))
            return item

    def events(self, user: str, after: int | None, wait: float) -> tuple[list[dict], int]:
        deadline = time.monotonic() + max(0.0, min(wait, DICTATE_MAX_WAIT_S))
        with self._cond:
            if after is None or after > self._seq.get(user, 0):
                after = self._seq.get(user, 0)
            while True:
                new = [dict(it) for it in self._items.get(user, []) if it["seq"] > after]
                left = deadline - time.monotonic()
                if new or left <= 0:
                    return new, (new[-1]["seq"] if new else after)
                self._cond.wait(left)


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
        ligand_url: str = "http://127.0.0.1:8790",
        ligand_key_file: Path | None = None,
    ):
        self.verifier = verifier
        self.model = model
        self.threads = threads
        self.language = language
        self.transcribe_fn = transcribe_fn
        self.max_bytes = max_bytes
        self.ligand_url = (ligand_url or "http://127.0.0.1:8790").rstrip("/")
        self.ligand_key_file = ligand_key_file
        self.sem = threading.Semaphore(1)
        self.dictate = DictateHub()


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

        def _auth(self) -> str | None:
            user_id = svc.verifier.verify(self.headers.get("Authorization"))
            if not user_id:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "valid Matrix Bearer token required"})
            return user_id

        def _read_audio(self) -> bytes | None:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
                return None
            try:
                length = int(raw_len)
            except ValueError:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
                return None
            if length <= 0:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "empty audio payload"})
                return None
            if length > svc.max_bytes:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "audio exceeds 15 MiB limit"})
                return None
            audio = self.rfile.read(length)
            if len(audio) != length:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "truncated audio upload"})
                return None
            return audio

        def _transcribe(self, audio: bytes, default_ext: str = ".webm") -> str | None:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            ext = EXT_BY_CTYPE.get(ctype, default_ext)
            if not svc.sem.acquire(timeout=45.0):
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "transcriber busy, try again"})
                return None
            try:
                return svc.transcribe_fn(audio, ext, svc.model, svc.threads, svc.language)
            except subprocess.CalledProcessError as e:
                err = (e.stderr or b"").decode("utf-8", "replace").strip()[:240]
                self._json(HTTPStatus.BAD_REQUEST, {"error": f"audio decode/transcribe failed: {err or e.returncode}"})
            except subprocess.TimeoutExpired:
                self._json(HTTPStatus.GATEWAY_TIMEOUT, {"error": "transcription timed out"})
            except Exception as e:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e)[:240]})
            finally:
                svc.sem.release()
            return None

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path == "/_pewter/transcribe/health":
                return self._json(HTTPStatus.OK, {"ok": True})
            if path == "/_pewter/dictate/events":
                return self._dictate_events(query)
            if path == "/_pewter/jobs/projects":
                return self._job_browse_get(query, kind="projects")
            if path == "/_pewter/jobs/dirs":
                return self._job_browse_get(query, kind="dirs")
            return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path == "/_pewter/dictate":
                return self._dictate_post()
            jm = JOB_ROUTE_RE.match(path)
            if jm:
                return self._job_control_post(jm.group(1), jm.group(2))
            if path != "/_pewter/transcribe":
                return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            user_id = self._auth()
            if not user_id:
                return
            audio = self._read_audio()
            if audio is None:
                return
            text = self._transcribe(audio)
            if text is None:
                return
            return self._json(HTTPStatus.OK, {"text": text, "user_id": user_id})

        def _fetch_room_state(self, mx_token: str, room_id: str) -> list[dict] | None:
            st_req = urllib.request.Request(
                f"{svc.verifier.homeserver}/_matrix/client/v3/rooms/{urllib.parse.quote(room_id, safe='')}/state",
                headers={"Authorization": f"Bearer {mx_token}"},
                method="GET",
            )
            try:
                with _NO_REDIRECT_OPENER.open(st_req, timeout=8) as st_resp:
                    state = json.loads(st_resp.read(4 * 1024 * 1024).decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 404):
                    self._json(HTTPStatus.FORBIDDEN, {"error": "cannot access room state"})
                else:
                    self._json(HTTPStatus.BAD_GATEWAY, {"error": f"homeserver HTTP {e.code}"})
                return None
            except (urllib.error.URLError, OSError, ValueError):
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "cannot reach homeserver"})
                return None
            if not isinstance(state, list):
                self._json(HTTPStatus.BAD_GATEWAY, {"error": "invalid room state response"})
                return None
            return state

        def _read_ligand_key(self) -> str | None:
            key_file = svc.ligand_key_file
            if not key_file:
                env_kf = os.environ.get("LIGAND_CONTROL_KEY")
                if env_kf:
                    key_file = Path(env_kf)
            if not key_file:
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "ligand control key not configured"})
                return None
            try:
                ligand_key = key_file.read_text(encoding="utf-8").strip()
            except OSError:
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "cannot read ligand control key"})
                return None
            if not ligand_key:
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "empty ligand control key"})
                return None
            return ligand_key

        def _job_browse_get(self, query: str, kind: str):
            auth_hdr = self.headers.get("Authorization") or ""
            user_id = self._auth()
            if not user_id:
                return
            mx_token = auth_hdr[7:].strip()
            qs = urllib.parse.parse_qs(query, keep_blank_values=True)
            room_id = (qs.get("room_id") or [""])[0]
            if not isinstance(room_id, str) or not ROOM_ID_RE.match(room_id):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "valid room_id required"})

            state = self._fetch_room_state(mx_token, room_id)
            if state is None:
                return
            pl = room_power_from_state(state, user_id)
            min_pl = ADMIN_PL if kind == "dirs" else MODERATOR_PL
            if pl < min_pl:
                msg = "admin power (>= 100) required to browse folders" if kind == "dirs" else "moderator or admin power (>= 50) required"
                return self._json(HTTPStatus.FORBIDDEN, {"error": msg})

            if kind == "dirs":
                rel = clean_rel_folder((qs.get("path") or [""])[0])
                if rel is None:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "path must be relative to home without '..'"})
                lig_path = f"/api/pewter/dirs?path={urllib.parse.quote(rel, safe='')}"
            else:
                lig_path = "/api/pewter/projects"

            ligand_key = self._read_ligand_key()
            if ligand_key is None:
                return
            lig_req = urllib.request.Request(
                f"{svc.ligand_url}{lig_path}",
                headers={
                    "Authorization": f"Bearer {ligand_key}",
                    "User-Agent": "pewter-jobs-bridge/1.0",
                },
                method="GET",
            )
            try:
                with _NO_REDIRECT_OPENER.open(lig_req, timeout=10) as lresp:
                    ldata = json.loads(lresp.read(262144).decode("utf-8") or "{}")
                    if isinstance(ldata, dict):
                        ldata.setdefault("can_pick_folder", pl >= ADMIN_PL)
                    return self._json(HTTPStatus.OK, ldata if isinstance(ldata, dict) else {"items": ldata})
            except urllib.error.HTTPError as e:
                try:
                    err_body = json.loads(e.read(16384).decode("utf-8") or "{}")
                    msg = err_body.get("error") or f"ligand HTTP {e.code}"
                except ValueError:
                    msg = f"ligand HTTP {e.code}"
                status = e.code if e.code in (400, 403, 404) else HTTPStatus.BAD_GATEWAY
                return self._json(status, {"error": str(msg)[:240]})
            except (urllib.error.URLError, OSError, ValueError):
                return self._json(HTTPStatus.BAD_GATEWAY, {"error": "cannot reach ligand"})

        def _job_control_post(self, target_id: str, action: str):
            auth_hdr = self.headers.get("Authorization") or ""
            user_id = self._auth()
            if not user_id:
                return
            mx_token = auth_hdr[7:].strip()
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len or "0")
            except ValueError:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            if length < 0 or length > MAX_JOB_CTRL_BYTES:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid control payload size"})
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
            except ValueError:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "body must be JSON"})
            if not isinstance(payload, dict):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "body must be a JSON object"})
            room_id = payload.get("room_id")
            if not isinstance(room_id, str) or not ROOM_ID_RE.match(room_id):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "valid room_id required"})

            state = self._fetch_room_state(mx_token, room_id)
            if state is None:
                return
            pl = room_power_from_state(state, user_id)
            if pl < MODERATOR_PL:
                return self._json(HTTPStatus.FORBIDDEN, {"error": "moderator or admin power (>= 50) required"})
            if action in ("finish", "resize", "model") and pl < ADMIN_PL:
                return self._json(HTTPStatus.FORBIDDEN, {"error": f"admin power (>= 100) required to {action} a job"})

            # Only trust `net.intentiondense.pewter.job` state events authored by `@ligand` (or `@ligand-*`),
            # so a power-50 moderator cannot forge a state event binding buttons to another room's job.
            bound = any(
                isinstance(ev, dict)
                and ev.get("type") == JOB_STATE_TYPE
                and isinstance(ev.get("sender"), str)
                and bool(LIGAND_SENDER_RE.match(ev["sender"]))
                and isinstance(ev.get("state_key"), str)
                and ev["state_key"].startswith("$")
                and isinstance(ev.get("content"), dict)
                and (ev["content"].get("swarm_id") == target_id or ev["content"].get("session_id") == target_id)
                for ev in state
            )
            if not bound:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "no matching job in this room"})

            ligand_key = self._read_ligand_key()
            if ligand_key is None:
                return

            lig_timeout = 15
            lig_method = "POST"
            if target_id.startswith("swm_"):
                if action in ("finish", "resize", "model"):
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": f"swarms do not support {action}"})
                lig_verb = "end" if action == "stop" else action
                lig_path = f"/api/swarms/{target_id}/{lig_verb}"
                fwd_body = {"limits": payload["limits"]} if (action == "resume" and isinstance(payload.get("limits"), dict)) else {}
            else:
                if action == "stop":
                    lig_path = f"/api/sessions/{target_id}/interrupt"
                    fwd_body = {}
                elif action == "finish":
                    lig_path = f"/api/sessions/{target_id}/vm/finish"
                    fwd_body = {"push": payload["push"]} if isinstance(payload.get("push"), bool) else {}
                    lig_timeout = 120
                elif action == "resize":
                    raw_stype = payload.get("server_type")
                    stype = raw_stype.strip() if isinstance(raw_stype, str) else ""
                    if not VM_SERVER_TYPE_RE.match(stype):
                        return self._json(HTTPStatus.BAD_REQUEST, {"error": "valid server_type required (e.g. cx33, cx43, cx53)"})
                    lig_path = f"/api/sessions/{target_id}/vm/resize"
                    fwd_body = {"server_type": stype}
                    lig_timeout = 300
                elif action == "model":
                    fwd_body = {}
                    if "backend" in payload and payload["backend"] is not None:
                        raw_bk = payload["backend"].strip().lower() if isinstance(payload["backend"], str) else ""
                        norm_bk = JOB_BACKEND_ALIASES.get(raw_bk)
                        if not norm_bk:
                            return self._json(HTTPStatus.BAD_REQUEST, {"error": "backend must be native, claude-code, or agy"})
                        fwd_body["backend"] = norm_bk
                    if "model" in payload and payload["model"] is not None:
                        raw_md = payload["model"].strip() if isinstance(payload["model"], str) else ""
                        if not JOB_MODEL_RE.match(raw_md):
                            return self._json(HTTPStatus.BAD_REQUEST, {"error": "valid model id required"})
                        fwd_body["model"] = raw_md
                    if not fwd_body:
                        return self._json(HTTPStatus.BAD_REQUEST, {"error": "backend or model required"})
                    lig_path = f"/api/sessions/{target_id}"
                    lig_method = "PATCH"
                else:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "single sessions only support stop, finish, resize, or model"})

            lig_req = urllib.request.Request(
                f"{svc.ligand_url}{lig_path}",
                data=json.dumps(fwd_body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {ligand_key}",
                    "X-Ligand": "1",
                    "Content-Type": "application/json",
                    "User-Agent": "pewter-jobs-bridge/1.0",
                },
                method=lig_method,
            )
            try:
                with _NO_REDIRECT_OPENER.open(lig_req, timeout=lig_timeout) as lresp:
                    ldata = json.loads(lresp.read(65536).decode("utf-8") or "{}")
                    return self._json(HTTPStatus.OK, {"ok": True, "target_id": target_id, "action": action, "user_id": user_id, "ligand": ldata})
            except urllib.error.HTTPError as e:
                try:
                    err_body = json.loads(e.read(16384).decode("utf-8") or "{}")
                    msg = err_body.get("error") or f"ligand HTTP {e.code}"
                except ValueError:
                    msg = f"ligand HTTP {e.code}"
                status = e.code if e.code in (400, 403, 404, 409, 503) else HTTPStatus.BAD_GATEWAY
                return self._json(status, {"error": str(msg)[:240]})
            except (urllib.error.URLError, OSError, ValueError):
                return self._json(HTTPStatus.BAD_GATEWAY, {"error": "cannot reach ligand"})

        def _dictate_post(self):
            hub = svc.dictate
            user_id = self._auth()
            if not user_id:
                return
            source = (self.headers.get("X-Dictate-Source") or "").strip() or "unknown"
            if not DICTATE_SOURCE_RE.match(source):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "X-Dictate-Source: 1-32 of [A-Za-z0-9._-]"})
            client_id = (self.headers.get("X-Dictate-Id") or "").strip() or None
            if client_id and not DICTATE_ID_RE.match(client_id):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "X-Dictate-Id: 1-64 of [A-Za-z0-9._:-]"})
            arrived = time.time()
            stopped_raw = (self.headers.get("X-Dictate-Stopped-At") or "").strip()
            arrive_ms = None
            if stopped_raw:
                try:
                    stopped = float(stopped_raw)
                except ValueError:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "X-Dictate-Stopped-At: unix seconds"})
                lag = (arrived - stopped) * 1000
                if stopped == stopped and -60_000 < lag < 3_600_000:   # ignore NaN / wildly skewed clocks
                    arrive_ms = int(lag)
            audio = self._read_audio()
            if audio is None:
                return
            done = hub.lookup(user_id, client_id)
            if done is not None:
                return self._json(HTTPStatus.OK, {**done, "epoch": hub.epoch, "repeat": True})
            with hub._cond:
                if hub.waiting >= DICTATE_MAX_WAITING:
                    full = True
                else:
                    full = False
                    hub.waiting += 1
            if full:
                return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "dictation queue full, retry shortly"})
            try:
                t0 = time.monotonic()
                text = self._transcribe(audio, ".wav")
            finally:
                with hub._cond:
                    hub.waiting -= 1
            if text is None:
                return
            ms = int((time.monotonic() - t0) * 1000)
            item = hub.add(user_id, text, source, ms, client_id, arrive_ms)
            self.log_message("dictate %s %d bytes %d ms arrive=%s seq=%s", user_id, len(audio), ms, arrive_ms, item["seq"])
            return self._json(HTTPStatus.OK, {**item, "epoch": hub.epoch})

        def _dictate_events(self, query: str):
            hub = svc.dictate
            user_id = self._auth()
            if not user_id:
                return
            q = urllib.parse.parse_qs(query)
            try:
                after = int(q["after"][0]) if "after" in q else None
                wait = float(q.get("wait", ["25"])[0])
            except ValueError:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "after must be int, wait a number"})
            if wait != wait or wait < 0:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "wait must be >= 0"})
            items, nxt = hub.events(user_id, after, wait)
            return self._json(HTTPStatus.OK, {"items": items, "next": nxt, "epoch": hub.epoch})

    return Handler


class ThreadingUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pewter Whisper voice-to-text HTTP daemon")
    ap.add_argument("--homeserver", default="http://127.0.0.1:6167", help="Continuwuity base URL for /whoami auth")
    ap.add_argument("--model", type=Path, required=True, help="Path to whisper.cpp ggml model (e.g. ggml-small.en.bin)")
    ap.add_argument("--threads", type=int, default=4, help="whisper-cli CPU threads")
    ap.add_argument("--language", default="en", help="Whisper language code (empty for auto)")
    ap.add_argument("--ligand-url", default="http://127.0.0.1:8790", help="Local ligand HTTP base URL for /_pewter/jobs controls")
    ap.add_argument("--ligand-key-file", type=Path, default=None, help="Path to ligand participant key file for /_pewter/jobs controls")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--listen", default="127.0.0.1:6169", help="host:port to bind (default 127.0.0.1:6169)")
    grp.add_argument("--socket", type=Path, help="Unix domain socket path instead of TCP")
    args = ap.parse_args(argv)

    svc = TranscribeService(
        verifier=AuthVerifier(args.homeserver),
        model=args.model,
        threads=args.threads,
        language=args.language,
        ligand_url=args.ligand_url,
        ligand_key_file=args.ligand_key_file,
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
