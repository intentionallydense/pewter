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

No shell: argv is run as a list, so a room name someone chose can't become shell syntax. Other
sinks (ligand session, Antigravity) are configs of the command sink, or later their own class
here."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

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
        return False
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
    else:
        raise SinkError(f"unknown sink type {kind!r}")
