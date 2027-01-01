"""Where a wake goes. A sink gets the job dict from rules.Engine.due(); job["text"] is the
pointer-only line meant for the agent's turn.

  {"type": "print"}                                  one line on stdout
  {"type": "command", "argv": ["t3", "thread", "send", "THREAD"], "timeout": 60}
                                                     runs argv + [text]; also PEWTER_WAKE_TEXT in the env
                                                     and the whole job as JSON on stdin
  {"type": "t3", "thread": "THREAD_ID"}              posts t3_text(job) into a T3 thread with
                                                     `t3 thread send THREAD TEXT` (stdout dropped), the
                                                     same delivery as the letters-watch timer. Optional
                                                     "bin" (default "t3", looked up on PATH) and "timeout".
  {"type": "webhook", "url_file": "...",             JSON POST to an HTTPS webhook (or loopback HTTP in
   "token_file": "..."}                              tests) with Authorization: Bearer <key> and
                                                     X-Hub-Signature-256 HMAC-SHA256. Also accepts
                                                     url/url_env and token/token_env. Minimal pointer
                                                     body by default (no room names or message text sent
                                                     off-box); set "include_rooms": true for internal hooks.

No shell: argv is run as a list, so a room name someone chose can't become shell syntax. Other
sinks (ligand session, Antigravity) are configs of the command sink, or later their own class
here."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from .rules import clean

# what `pewter read` may be pointed at in a wake: a bare alias localpart or a room id
SAFE_ALIAS = re.compile(r"^#([A-Za-z0-9._=-]{1,64})$")
SAFE_ROOM = re.compile(r"^![A-Za-z0-9._~=:-]{1,255}$")


class SinkError(Exception):
    pass


def read_ref(room: dict) -> str:
    """The ROOM argument for `pewter read`: the alias localpart when the label is a clean alias
    (#founders -> founders), else the room id. Never free text a room member chose."""
    m = SAFE_ALIAS.match(room.get("label", ""))
    if m:
        return m.group(1)
    return room["room"] if SAFE_ROOM.match(room["room"]) else "ROOM"


def t3_text(job: dict) -> str:
    """Pointer-only wake line in the letters-watch style. Never message bodies."""
    parts = []
    for r in job.get("rooms", []):
        who = ", ".join(clean(s[1:].split(":", 1)[0])[:40] for s in r["senders"])
        label = clean(r.get("label") or r["room"])[:80]
        where = label if label.startswith("DM") else f"{label} from {who}"
        why = clean(str(r.get("reason") or ""))[:30]
        parts.append(f"{'(' + why + ') ' if why else ''}{r['count']} new message(s) in {where} (last {r['last_event']}). "
                     f"Read with `pewter read {read_ref(r)} --unread`")
    for inv in job.get("invites", []):
        room = inv["room"] if SAFE_ROOM.match(inv["room"]) else "ROOM"
        parts.append(f"invited to {clean(inv['label'])[:80]} by {clean(inv['inviter'][1:].split(':', 1)[0])[:40]}. "
                     f"Accept with `pewter join {room}`")
    text = "[pewter, automated] " + "; ".join(parts) + "."
    if len(job.get("rooms", [])) > 1:
        text += " Or `pewter inbox` for all of it."
    if job.get("held_before"):
        text += f" ({job['held_before']} earlier wake(s) held back by the rate limit.)"
    return text


def _t3_target(sink: dict) -> tuple[str, str] | None:
    """Return (t3_bin, thread_id) if this sink targets a T3 thread and hold_while_busy is enabled."""
    if not sink.get("hold_while_busy", True):
        return None
    kind = sink.get("type", "print")
    if kind == "t3":
        thread = sink.get("thread")
        if isinstance(thread, str) and thread:
            return (sink.get("bin", "t3"), thread)
    elif kind == "command":
        argv = sink.get("argv")
        if (isinstance(argv, list) and len(argv) == 4 and all(isinstance(a, str) for a in argv)
                and os.path.basename(argv[0]).startswith("t3") and argv[1:3] == ["thread", "send"] and argv[3]):
            return (argv[0], argv[3])
    return None


def is_busy(sink: dict) -> bool:
    """True if the target T3 thread is currently mid-turn (status == 'running', activeRunId set,
    or waiting on an interactive prompt), so the waker should hold & coalesce rather than enqueueing
    a stale wake behind the active turn. Fails open (False) on any error."""
    target = _t3_target(sink)
    if target is None:
        return False
    t3_bin, thread = target
    try:
        r = subprocess.run([t3_bin, "thread", "show", "--messages", "0", "--json", thread],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        if r.returncode != 0 or not r.stdout.strip():
            return False
        info = json.loads(r.stdout).get("thread") or {}
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return False        # intentional fail-open: an unreadable T3 status must never hold a wake
    return bool(info.get("status") == "running" or info.get("activeRunId")
                or (isinstance(info.get("pendingRequestCount"), int) and info["pendingRequestCount"] > 0))


def deliver(sink: dict, job: dict, out=None) -> None:
    kind = sink.get("type", "print")
    if kind == "print":
        print(f"{job['agent']}: {job['text']}", file=out or sys.stdout, flush=True)
    elif kind == "command":
        argv = sink.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise SinkError("command sink needs argv: a non-empty list of strings")
        env = {**os.environ, "PEWTER_WAKE_TEXT": job["text"], "PEWTER_AGENT": job["agent"]}
        try:
            r = subprocess.run(argv + [job["text"]], input=json.dumps(job), text=True, env=env,
                               capture_output=True, timeout=sink.get("timeout", 60))
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SinkError(f"{argv[0]}: {e}") from None
        if r.returncode != 0:
            raise SinkError(f"{argv[0]} exited {r.returncode}: {r.stderr.strip()[:300]}")
    elif kind == "t3":
        thread = sink.get("thread")
        if not isinstance(thread, str) or not thread:
            raise SinkError("t3 sink needs thread: the T3 thread id")
        argv = [sink.get("bin", "t3"), "thread", "send", thread, t3_text(job)]
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True, timeout=sink.get("timeout", 60))
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SinkError(f"{argv[0]}: {e}") from None
        if r.returncode != 0:
            raise SinkError(f"{argv[0]} exited {r.returncode}: {r.stderr.strip()[:300]}")
    elif kind == "webhook":
        _deliver_webhook(sink, job)
    else:
        raise SinkError(f"unknown sink type {kind!r}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect refused ({code})", headers, fp)


_WEBHOOK_OPENER = urllib.request.build_opener(_NoRedirect)
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def _sink_secret(sink: dict, field: str) -> str | None:
    env_name = sink.get(f"{field}_env")
    if env_name:
        if env_name not in os.environ:
            raise SinkError(f"webhook sink {field}_env {env_name!r} is not set")
        return os.environ[env_name].strip()
    file_path = sink.get(f"{field}_file")
    if file_path:
        try:
            return Path(os.path.expanduser(str(file_path))).read_text().strip()
        except OSError as e:
            raise SinkError(f"webhook sink {field}_file: {e}") from None
    val = sink.get(field)
    return val.strip() if isinstance(val, str) and val.strip() else None


def webhook_payload(job: dict, include_rooms: bool = False) -> dict:
    """Minimal JSON body for external routine webhooks (no message bodies, and no room/sender
    metadata unless include_rooms=True)."""
    events: list[str] = []
    for rw in job.get("reasons") or ():
        if isinstance(rw, str) and rw and rw not in events:
            events.append(rw)
    for r in job.get("rooms") or ():
        for rw in r.get("reasons") or ():
            if isinstance(rw, str) and rw and rw not in events:
                events.append(rw)
    if job.get("invites") and "invite" not in events:
        events.append("invite")
    primary = events[0] if events else ("digest" if job.get("digest") else "wake")
    body = {
        "source": "pewter",
        "event": primary,
        "events": events or [primary],
        "agent": job["agent"],
    }
    if include_rooms:
        body["text"] = t3_text(job)
        body["rooms"] = job.get("rooms", [])
        if job.get("invites"):
            body["invites"] = job["invites"]
        if job.get("held_before"):
            body["held_before"] = job["held_before"]
    return body


def _deliver_webhook(sink: dict, job: dict) -> None:
    url = _sink_secret(sink, "url")
    if not url:
        raise SinkError("webhook sink needs url, url_file, or url_env")
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" and not (parsed.scheme == "http" and (host in _LOOPBACK_HOSTS or sink.get("allow_http"))):
        raise SinkError("webhook sink requires an https:// URL (or loopback http:// for local relays)")
    token = _sink_secret(sink, "token")
    if token and token.lower().startswith("bearer "):
        token = token[7:].strip()
    raw = json.dumps(webhook_payload(job, include_rooms=bool(sink.get("include_rooms", False))),
                     separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "pewter-waker/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
        if sink.get("hmac", True):
            sig = hmac.new(token.encode("utf-8"), raw, hashlib.sha256).hexdigest()
            headers["X-Hub-Signature-256"] = f"sha256={sig}"
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with _WEBHOOK_OPENER.open(req, timeout=sink.get("timeout", 15)) as resp:
            status = getattr(resp, "status", 200)
            resp.read(256)
            if not 200 <= status < 300:
                raise SinkError(f"webhook HTTP {status}")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(200).decode("utf-8", "replace").strip()
        except OSError:
            pass
        raise SinkError(f"webhook HTTP {e.code}{': ' + detail if detail else ''}") from None
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as e:
        # HTTPException: a cut-off/garbled response; ValueError: a malformed URL. Both must reach the retry path
        raise SinkError(f"webhook request failed: {e!r}") from None
