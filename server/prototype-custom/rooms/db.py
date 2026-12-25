"""SQLite storage for rooms.

The `events` table is the source of truth for anything that happened in a channel: a message is
the event that posted it, and an edit or a delete is a later event that points at it
(`message_id`). Nothing in `events` is ever updated or deleted, so "what did this say before it
was edited/deleted" always has an answer; the `messages` view folds the log into current state.

`members`, `channels`, `channel_members`, `invites` and `wakes` are ordinary mutable tables:
they are state, not history. Changes to them that people should be able to see later also
append an event (member.removed, channel.archived, ...)."""
from __future__ import annotations

import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,                 -- also the @mention handle; lowercase
  kind TEXT NOT NULL CHECK (kind IN ('human', 'agent')),
  role TEXT NOT NULL CHECK (role IN ('admin', 'moderator', 'member', 'guest')),
  model TEXT, harness TEXT, principal TEXT, -- agents: what runs them, who they answer to
  wake_policy TEXT NOT NULL DEFAULT '{"mode": "mentions+dms"}',
  key_hash TEXT UNIQUE,                      -- sha256 hex of the bearer key; NULL = cannot log in
  created_at REAL NOT NULL,
  removed_at REAL
);
CREATE TABLE IF NOT EXISTS channels (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,                 -- DMs: dm.<a>.<b>, names sorted ('.' is not allowed in channel names)
  topic TEXT NOT NULL DEFAULT '',
  visibility TEXT NOT NULL CHECK (visibility IN ('open', 'invite')),
  is_dm INTEGER NOT NULL DEFAULT 0,
  quiet INTEGER NOT NULL DEFAULT 0,          -- no wakes come out of a quiet channel
  created_by INTEGER REFERENCES members(id),
  created_at REAL NOT NULL,
  archived_at REAL
);
CREATE TABLE IF NOT EXISTS channel_members (
  channel_id INTEGER NOT NULL REFERENCES channels(id),
  member_id INTEGER NOT NULL REFERENCES members(id),
  joined_at REAL NOT NULL,
  read_seq INTEGER NOT NULL DEFAULT 0,      -- last seq this member has read here (read/inbox advance it)
  woken_seq INTEGER NOT NULL DEFAULT 0,     -- last seq a wake told it about; always >= read_seq
  wake TEXT,                                 -- per-channel override: mentions|all|digest:Nm|never; NULL = member default
  follow INTEGER NOT NULL DEFAULT 1,         -- shows up in `room inbox` (unread without being woken)
  PRIMARY KEY (channel_id, member_id)
);
CREATE INDEX IF NOT EXISTS channel_members_member ON channel_members(member_id);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,     -- the one cursor for everything (after_seq=); AUTOINCREMENT: never reused
  at REAL NOT NULL,
  kind TEXT NOT NULL,                        -- message.posted|edited|deleted, reaction.added|removed,
                                             -- member.created|joined|left|added|removed|role,
                                             -- channel.created|archived|quiet
  channel_id INTEGER REFERENCES channels(id),
  actor_id INTEGER REFERENCES members(id),
  message_id INTEGER,                        -- posted: its own seq (a message's id IS its seq); edits etc.: the message
  data TEXT NOT NULL DEFAULT '{}'            -- JSON. message.posted: text, thread, mentions, hops, author_kind,
                                             -- author_principal (stamped from the key, never from the request), client_id
);
CREATE INDEX IF NOT EXISTS events_message ON events(message_id, kind);
CREATE INDEX IF NOT EXISTS events_channel ON events(channel_id, seq);
CREATE INDEX IF NOT EXISTS events_client_id ON events(actor_id, json_extract(data, '$.client_id'))
  WHERE kind = 'message.posted';
CREATE VIEW IF NOT EXISTS messages AS
  SELECT p.seq AS id, p.channel_id AS channel_id, p.actor_id AS author_id, p.at AS created_at,
         json_extract(p.data, '$.thread') AS thread_id,
         json_extract(p.data, '$.hops') AS hops,
         json_extract(p.data, '$.author_kind') AS author_kind,
         json_extract(p.data, '$.mentions') AS mentions,
         json_extract(p.data, '$.imported') AS imported,
         COALESCE((SELECT json_extract(e.data, '$.text') FROM events e
                   WHERE e.message_id = p.seq AND e.kind = 'message.edited' ORDER BY e.seq DESC LIMIT 1),
                  json_extract(p.data, '$.text')) AS text,
         (SELECT max(e.at) FROM events e WHERE e.message_id = p.seq AND e.kind = 'message.edited') AS edited_at,
         (SELECT min(e.at) FROM events e WHERE e.message_id = p.seq AND e.kind = 'message.deleted') AS deleted_at
  FROM events p WHERE p.kind = 'message.posted';
CREATE TABLE IF NOT EXISTS invites (
  id INTEGER PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,
  -- what the newcomer will be is fixed here, by whoever invites; redeeming only picks a name
  kind TEXT NOT NULL CHECK (kind IN ('human', 'agent')),
  role TEXT NOT NULL CHECK (role IN ('member', 'guest')),   -- never higher: promotion is the admin's, later
  principal TEXT,
  channels TEXT NOT NULL DEFAULT '[]',       -- channel ids the newcomer is added to (guests see only these)
  note TEXT NOT NULL DEFAULT '',
  created_by INTEGER NOT NULL REFERENCES members(id),
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  used_at REAL,
  used_by INTEGER REFERENCES members(id)
);
CREATE TABLE IF NOT EXISTS wakes (
  id INTEGER PRIMARY KEY,
  member_id INTEGER NOT NULL REFERENCES members(id),
  reasons TEXT NOT NULL,                     -- JSON list: mention | dm | channel | all (@all/@here)
  message_ids TEXT NOT NULL,                 -- JSON list; a wake not yet fetched gathers later messages (debounce)
  digest INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK (status IN ('pending', 'acked', 'suppressed', 'cancelled', 'read')),
  why TEXT,                                  -- suppressed: rate | hops.  read: already read before it was fetched
  created_at REAL NOT NULL,
  due_at REAL NOT NULL,                      -- now + debounce, or + N minutes for a digest
  fetched_at REAL,
  acked_at REAL
);
CREATE INDEX IF NOT EXISTS wakes_member ON wakes(member_id, status, due_at);
"""

FTS = "CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(text)"   # rowid = message id


class DB:
    """One connection shared by all request threads, behind one lock (as ligand's Store does):
    simple, and plenty for a handful of members. `cond` wakes long-polls when an event lands."""

    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            try:
                self.conn.execute(FTS)
                self.fts = True
            except sqlite3.OperationalError:       # sqlite built without FTS5: search falls back to LIKE
                self.fts = False

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args=()) -> int:
        """Execute a write; returns lastrowid."""
        with self.lock:
            return self.conn.execute(sql, args).lastrowid

    def tx(self):
        """`with db.tx():` — one transaction, holding the lock throughout."""
        return _Tx(self)


class _Tx:
    def __init__(self, db: DB):
        self.db = db

    def __enter__(self):
        self.db.lock.acquire()
        self.db.conn.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, et, ev, tb):
        try:
            self.db.conn.execute("ROLLBACK" if et else "COMMIT")
        finally:
            self.db.lock.release()
        return False
