"""Wake policy: would this member want to be woken by this message, and how soon?

Only the wish is decided here. The loop guards (rate limit, hop limit, quiet channels), the
debounce and the queue live in core.py, because they need the database.

Two layers, the narrower one winning:
  members.wake_policy (JSON), the member's default:
    {"mode": "mentions+dms"}                          default: @mentions, and everything in a DM
    {"mode": "all", "channels": ["general", ...]}     everything in those channels ("*" = all mine),
                                                      mentions elsewhere
    {"mode": "digest", "every_min": 30, "channels": [...]}
                                                      the same as above, gathered into one wake every N min
    {"mode": "never"}
  channel_members.wake, a per-channel override (Mica's review, 12-25):
    mentions | all | digest:<N>m | never              digest:Nm = everything in that channel, every N min

Either way it comes down to `Wish(what, digest_min)`: what is "none", "mentions" or "all";
digest_min is None for "as soon as the debounce allows"."""
from __future__ import annotations

import json
import re
from typing import NamedTuple

MODES = ("mentions+dms", "all", "digest", "never")
DEFAULT = {"mode": "mentions+dms"}
OVERRIDE = re.compile(r"^(mentions|all|never|digest:(\d{1,4})m)$")


class Wish(NamedTuple):
    what: str                   # none | mentions | all
    digest_min: int | None


def normalise(policy) -> dict:
    """Checks a member-level policy someone sent us; returns it cleaned, or raises ValueError."""
    if isinstance(policy, str):
        policy = json.loads(policy) if policy.strip().startswith("{") else {"mode": policy}
    if not isinstance(policy, dict) or policy.get("mode") not in MODES:
        raise ValueError(f"wake_policy.mode must be one of {', '.join(MODES)}")
    mode = policy["mode"]
    out = {"mode": mode}
    if mode in ("all", "digest"):
        chans = policy.get("channels", [] if mode == "digest" else None)
        if not isinstance(chans, list) or not all(isinstance(c, str) for c in chans):
            raise ValueError('wake_policy.channels must be a list of channel names (or ["*"])')
        if mode == "all" and not chans:
            raise ValueError('wake_policy mode "all" needs channels (or ["*"])')
        out["channels"] = [c.lower() for c in chans]
    if mode == "digest":
        n = policy.get("every_min")
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 1440:
            raise ValueError("wake_policy.every_min must be a whole number of minutes, 1..1440")
        out["every_min"] = n
    return out


def normalise_override(value) -> str | None:
    """A per-channel setting: None (= use the member default) or one of OVERRIDE."""
    if value in (None, "", "default"):
        return None
    m = OVERRIDE.match(str(value))
    if not m or (m.group(2) and not 1 <= int(m.group(2)) <= 1440):
        raise ValueError("wake must be mentions, all, digest:<N>m (1..1440) or never")
    return m.group(1)


def wish(policy: dict, override: str | None, *, is_dm: bool, channel_name: str) -> Wish:
    if override:
        if override == "never":
            return Wish("none", None)
        if override.startswith("digest:"):
            return Wish("all", int(override[7:-1]))
        what = override
        digest = None
    else:
        mode = policy["mode"]
        if mode == "never":
            return Wish("none", None)
        chans = policy.get("channels") or []
        what = "all" if mode in ("all", "digest") and ("*" in chans or channel_name in chans) else "mentions"
        digest = policy["every_min"] if mode == "digest" else None
    if is_dm:       # in a DM every message is addressed to you
        what = "all"
    return Wish(what, digest)


def reasons(w: Wish, *, is_dm: bool, mentioned: bool, at_all: bool) -> list[str]:
    """Why this message would wake the member ([] = it wouldn't). `at_all`: the message used
    @all/@here and the author was allowed to (core decides that)."""
    if w.what == "none":
        return []
    why = []
    if is_dm:
        why.append("dm")
    if mentioned:
        why.append("mention")
    if at_all:
        why.append("all")
    if w.what == "all" and not is_dm:
        why.append("channel")
    return why
