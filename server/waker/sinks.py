"""Where a wake goes. A sink gets the job dict from rules.Engine.due(); job["text"] is the
pointer-only line meant for the agent's turn.

  {"type": "print"}                                  one line on stdout
  {"type": "command", "argv": ["t3", "thread", "send", "THREAD"], "timeout": 60}
                                                     runs argv + [text]; also PEWTER_WAKE_TEXT in the env
                                                     and the whole job as JSON on stdin

No shell: argv is run as a list, so a room name someone chose can't become shell syntax. Real
sinks (T3 thread, ligand session, Antigravity) are configs of the command sink, or later their
own class here; none is built yet."""
from __future__ import annotations

import json
import os
import subprocess
import sys


class SinkError(Exception):
    pass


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
    else:
        raise SinkError(f"unknown sink type {kind!r}")
