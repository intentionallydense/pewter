"""The waker service: one /sync long-poll loop per agent (each with the agent's own access token,
so it sees exactly what the agent can see and the agent's own read markers), one shared rules
engine, and a ticker that hands due wakes to sinks.

Why per-agent sync rather than one bot in every room: a bot would have to be invited into every
DM, would see rooms its agents don't, and can't read the agents' read markers. (An appservice
could do it in one stream later; README, "Open questions".)

Config (JSON):
  {"homeserver": "http://127.0.0.1:6167",
   "state_file": "waker-state.json",
   "humans": ["@admin:pewter.example"],
   "directory_room": "#directory:pewter.example",
   "debounce_s": 4,
   "agents": {"@weft:pewter.example": {"token_file": "~/.config/pewter/token",
                                       "sink": {"type": "command", "argv": ["t3", "thread", "send", "T"]},
                                       "default_wake": "mentions",
                                       "rooms": {"#general:pewter.example": {"wake": "all"}}}}}
`humans` lists human accounts only (Mica is an agent: listing an agent there resets hop chains
on its messages and lets it @room). It is the bootstrap fallback: once `directory_room` exists,
the `kind` in its net.intentiondense.pewter.identity state events wins for every account listed
there. An alias is resolved to a room id once at start. Anyone not known as human counts as an
agent for the hop guard and can't @room."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

from .matrix import Matrix, MatrixError
from .rules import SETTINGS_TYPE, Engine
from .sinks import SinkError, deliver, is_busy

SYNC_FILTER = {"presence": {"not_types": ["*"]},
               "room": {"timeline": {"limit": 50}, "state": {"lazy_load_members": True}}}
RETRIES = 3


def token_for(conf: dict) -> str:
    if conf.get("token_env"):
        return os.environ[conf["token_env"]]
    return Path(os.path.expanduser(conf["token_file"])).read_text().strip()


class Waker:
    def __init__(self, config: dict, clock=time.time, out=None):
        self.cfg, self.clock, self.out = config, clock, out
        self.state_path = Path(config.get("state_file", "waker-state.json"))
        state = json.loads(self.state_path.read_text()) if self.state_path.exists() else None
        self.engine = Engine(config, state)
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.retry: list[tuple[float, int, dict]] = []
        self._delivering: set[str] = set()
        self._delivery_threads: list[threading.Thread] = []
        self.clients = {a: Matrix(config["homeserver"], token_for(c)) for a, c in config["agents"].items()}
        d = config.get("directory_room")
        if d and not d.startswith("!") and self.clients:
            try:        # pin the room id: only state in that exact room counts
                self.engine.directory = next(iter(self.clients.values())).resolve(d)
            except (MatrixError, OSError, KeyError) as e:
                print(f"waker: directory room {d}: {e}; using config humans only", file=sys.stderr, flush=True)
                self.engine.directory = None

    def save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.engine.s))
        tmp.chmod(0o600)
        tmp.replace(self.state_path)

    def sync_loop(self, agent: str, timeout_ms: int = 30000):
        mx, backoff = self.clients[agent], 1
        obs = bool((self.cfg["agents"].get(agent) or {}).get("observer"))
        refreshed_settings = obs
        while not self.stopping.is_set():
            try:
                since = self.engine.s["agents"][agent]["since"]
                if not refreshed_settings:
                    if since is not None:
                        # An older waker may have consumed a SETTINGS_TYPE account_data event with
                        # fields/modes it couldn't parse yet and advanced `since` past it; re-read
                        # per-room settings once on resumed startup so upgrades stay authoritative.
                        loaded = [(r, mx.account_data(SETTINGS_TYPE, r)) for r in mx.joined_rooms()]
                        with self.lock:
                            for r, st in loaded:
                                self.engine.apply_room_settings(agent, r, st)
                            self.save()
                    refreshed_settings = True
                resp = mx.sync(since, timeout_ms, SYNC_FILTER)
                if self.stopping.is_set():
                    break
                joined_sets: dict[str, list[str]] = {}
                if obs:
                    with self.lock:
                        # a limited (gappy) timeline may have skipped m.room.member events, and
                        # lazy-loaded state won't carry them: refetch instead of trusting the cache
                        need = [r for r, jr in (resp.get("rooms", {}).get("join") or {}).items()
                                if r not in self.engine.s["room_members"]
                                or ((jr or {}).get("timeline") or {}).get("limited")]
                    for r in need:
                        try:
                            joined_sets[r] = list(mx.joined_members(r).keys())
                        except (MatrixError, OSError, ValueError) as e:
                            print(f"waker: joined_members {r} for {agent}: {e}", file=sys.stderr, flush=True)
                with self.lock:
                    for r, members in joined_sets.items():
                        self.engine.set_room_members(r, members)
                    self.engine.ingest(agent, resp, self.clock())
                    self.save()
                backoff = 1
            except (MatrixError, OSError, ValueError) as e:
                print(f"waker: sync for {agent}: {e}", file=sys.stderr, flush=True)
                self.stopping.wait(backoff)
                backoff = min(backoff * 2, 60)
            except Exception as e:      # intentionally broad: an unexpected error (a malformed event,
                # a bug in ingest) must not end this agent's only sync thread without a trace of why
                # it stopped waking; log loudly and retry the same batch with backoff
                print(f"waker: sync for {agent}: unexpected {type(e).__name__}: {e}", file=sys.stderr, flush=True)
                traceback.print_exc()
                self.stopping.wait(backoff)
                backoff = min(backoff * 2, 60)

    def _deliver_one(self, job: dict, n: int) -> None:
        agent = job["agent"]
        try:
            deliver(self.cfg["agents"][agent].get("sink", {"type": "print"}), job, self.out)
        except Exception as e:      # SinkError, or anything a sink didn't map: either way the wake
            # was already taken off the engine's queue, so dropping it without a retry loses it
            print(f"waker: sink for {agent}: {e if isinstance(e, SinkError) else repr(e)}", file=sys.stderr, flush=True)
            if n + 1 < RETRIES:
                with self.lock:
                    self.retry.append((self.clock() + 30 * (n + 1), n + 1, job))
        finally:
            with self.lock:
                self._delivering.discard(agent)

    def tick(self, async_deliver: bool = False):
        now = self.clock()
        with self.lock:
            candidates = self.engine.due_candidates(now)
            in_flight = set(self._delivering)

        ready_agents: set[str] = set()
        fresh_markers: list[tuple[str, str, str]] = []
        dirty = False

        for agent, rooms in candidates:
            sink_cfg = self.cfg["agents"][agent].get("sink", {"type": "print"})
            if agent in in_flight or is_busy(sink_cfg):
                with self.lock:
                    if self.engine.defer_busy(agent, self.clock()):
                        dirty = True
                        continue
            obs = bool((self.cfg["agents"].get(agent) or {}).get("observer"))
            mx = None if obs else self.clients.get(agent)
            if mx is not None:
                for r in rooms:
                    try:
                        acct = mx.account_data("m.fully_read", r)
                    except (MatrixError, OSError, ValueError):
                        acct = None
                    eid = (acct or {}).get("event_id")
                    if isinstance(eid, str) and eid:
                        fresh_markers.append((agent, r, eid))
            ready_agents.add(agent)

        now = self.clock()
        with self.lock:
            ready_agents -= self._delivering
            for agent, r, eid in fresh_markers:
                if self.engine.has_indexed_event(r, eid):
                    self.engine._read(agent, r, eid)
                elif self.engine.defer_for_sync(agent, now):
                    ready_agents.discard(agent)
                    dirty = True
            jobs = [(j, 0) for j in self.engine.due(now, agents=ready_agents)] if ready_agents else []
            if jobs or dirty:
                self.save()
            due_retries = []
            keep_retries = []
            for t, n, j in self.retry:
                if t <= now and j["agent"] not in self._delivering and all(x["agent"] != j["agent"] for x, _ in jobs):
                    due_retries.append((j, n))
                else:
                    keep_retries.append((t, n, j))
            self.retry = keep_retries
            jobs += due_retries
            if async_deliver and jobs:
                self._delivery_threads = [dt for dt in self._delivery_threads if dt.is_alive()]
                for job, _ in jobs:
                    self._delivering.add(job["agent"])

        if async_deliver:
            for job, n in jobs:
                dt = threading.Thread(target=self._deliver_one, args=(job, n), daemon=True)
                with self.lock:
                    self._delivery_threads.append(dt)
                dt.start()
        else:
            for job, n in jobs:
                self._deliver_one(job, n)

    def run(self, tick_s: float = 0.5, timeout_ms: int = 30000):
        threads = [threading.Thread(target=self.sync_loop, args=(a, timeout_ms), daemon=True) for a in self.clients]
        for t in threads:
            t.start()
        while not self.stopping.is_set():
            self.tick(async_deliver=True)
            self.stopping.wait(tick_s)
        for t in threads:           # let in-flight syncs finish (bounded by timeout_ms) before state goes away
            t.join(timeout_ms / 1000 + 5)
        with self.lock:
            inflight_deliveries = list(self._delivery_threads)
        for dt in inflight_deliveries:
            dt.join(5)

    def stop(self):
        self.stopping.set()
