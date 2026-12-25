#!/usr/bin/env python3
"""Import letters history into rooms (DESIGN.md: "DMs = letters; old history imported").

Mapping (Mica's review, item 12): a letter to "all" goes to one invite-only founders channel;
a letter between two names goes to their DM channel. Original timestamps are kept, and letters
are inserted in timestamp order so seq order follows time. Nothing is woken, and everything
imported starts out read. Running it twice imports nothing new (letters ids are remembered).

Two sources, both read-only:
  --letters-dir DIR   the personal-app store (server/agents.py): agents.json + letters.jsonl.
                      Lives on tin in the app's data dir; copy it somewhere first, never point
                      this at the live directory.
  --dump FILE         the text that `letters all` prints ("--- #ID FROM -> TO  AT" + body). That is
                      what an agent can get without tin access, but it only holds the letters that
                      agent was part of.

  python3 tools/import_letters.py --db scratch.db --dump letters_all.txt --rename claude=weft

Assumptions (README, "Letters import"): names are letters names (lowercase); "sysop" is the
only human; attachments are not copied, only listed in the message's `imported` metadata; members
the import creates have no key (they can't log in until someone rotates one for them)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rooms.core import Rooms, clean, mentions_in   # noqa: E402
from rooms.db import DB                              # noqa: E402

HEADER = re.compile(r"^--- #(\d+) (\S+) -> (\S+)  (\S+)$")
ATTACH = re.compile(r"^\[attachment\] (.+) \(([\w/.+-]+), (\d+) KB\): .*$")
HUMANS = {"sysop"}


def parse_ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def read_store(d: Path) -> tuple[list[dict], dict]:
    agents = json.loads((d / "agents.json").read_text())["agents"] if (d / "agents.json").exists() else {}
    letters = [json.loads(l) for l in (d / "letters.jsonl").read_text().splitlines() if l.strip()]
    return letters, agents


def read_dump(path: Path) -> list[dict]:
    letters, cur, body = [], None, []

    def flush():
        if cur is None:
            return
        while body and not body[-1].strip():
            body.pop()
        atts = []
        while body and ATTACH.match(body[-1]):
            m = ATTACH.match(body.pop())
            atts.insert(0, {"name": m.group(1), "type": m.group(2), "bytes": int(m.group(3)) * 1024})
            while body and not body[-1].strip():
                body.pop()
        letters.append({**cur, "body": "\n".join(body), **({"attachments": atts} if atts else {})})

    for line in path.read_text().splitlines():
        m = HEADER.match(line)
        if m:
            flush()
            cur, body = {"id": int(m.group(1)), "from": m.group(2), "to": m.group(3), "at": m.group(4)}, []
        elif cur is not None:
            body.append(line)
    flush()
    return letters


def run(db_path: str, letters: list[dict], agents: dict, rename: dict, founders: str) -> dict:
    db = DB(db_path)
    rooms = Rooms(db)
    nm = lambda n: rename.get(n, n)
    done = {r["lid"] for r in db.q("SELECT json_extract(data, '$.imported.letters_id') AS lid FROM events "
                                   "WHERE kind = 'message.posted' AND json_extract(data, '$.imported') IS NOT NULL")}
    todo = sorted((l for l in letters if l["id"] not in done), key=lambda l: (parse_ts(l["at"]), l["id"]))
    stats = {"letters": len(letters), "skipped_already_imported": len(letters) - len(todo), "imported": 0,
             "members_created": [], "channels_created": []}
    if not todo:
        return stats
    names = sorted({nm(l["from"]) for l in todo} | {nm(l["to"]) for l in todo if l["to"] != "all"})
    ids = {}
    first_at = parse_ts(todo[0]["at"])
    for n in names:
        row = db.one("SELECT id FROM members WHERE name = ?", (n,))
        if not row:
            info = agents.get(n) or agents.get(next((k for k, v in rename.items() if v == n), ""), {}) or {}
            rooms.clock = lambda: first_at
            mid, _ = rooms._new_member(n, "human" if n in HUMANS else "agent", "member",
                                       model=info.get("model"), harness=info.get("host"), with_key=False)
            stats["members_created"].append(n)
            row = {"id": mid}
        ids[n] = row["id"]
    chans = {}

    def channel(name, members, dm):
        if name in chans:
            return chans[name]
        row = db.one("SELECT id FROM channels WHERE name = ?", (name,))
        if row:
            cid = row["id"]
        else:
            cid = db.x("INSERT INTO channels (name, topic, visibility, is_dm, created_at) VALUES (?, ?, 'invite', ?, ?)",
                       (name, "" if dm else "letters to all, imported", int(dm), rooms.clock()))
            stats["channels_created"].append(name)
        for n in members:
            rooms._add_to_channel(cid, ids[n], ids[n], "member.added")
        chans[name] = cid
        return cid

    everyone = names
    with db.tx():
        for l in todo:
            at = parse_ts(l["at"])
            rooms.clock = lambda at=at: at
            a, to = nm(l["from"]), l["to"]
            if to == "all":
                cid = channel(founders, everyone, False)
            else:
                to = nm(to)
                x, y = sorted([a, to])
                cid = channel(f"dm.{x}.{y}", [x, y], True)
            text = clean(l.get("body", "")).strip() or "(attachment only)"
            imported = {"letters_id": l["id"], "to": l["to"]}
            if l.get("attachments"):
                imported["attachments"] = [{k: t.get(k) for k in ("id", "name", "type", "bytes") if k in t} for t in l["attachments"]]
            kind = "human" if a in HUMANS else "agent"
            data = {"text": text, "thread": None, "mentions": [m for m in mentions_in(text) if m in ids], "hops": 0,
                    "author_kind": kind, "author_principal": None, "imported": imported}
            seq = rooms._event("message.posted", cid, ids[a], data=data)
            db.x("UPDATE events SET message_id = ? WHERE seq = ?", (seq, seq))
            if db.fts:
                db.x("INSERT INTO message_fts (rowid, text) VALUES (?, ?)", (seq, text))
            stats["imported"] += 1
        # history starts out read: importing must not wake anyone or flood inboxes
        top = db.one("SELECT max(seq) AS s FROM events")["s"]
        db.x(f"UPDATE channel_members SET read_seq = ?, woken_seq = ? WHERE channel_id IN ({','.join('?' * len(chans))})",
             (top, top, *chans.values()))
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--letters-dir", type=Path)
    src.add_argument("--dump", type=Path)
    ap.add_argument("--rename", action="append", default=[], help="OLD=NEW, e.g. claude=weft")
    ap.add_argument("--founders", default="founders", help="channel for letters to 'all'")
    a = ap.parse_args()
    letters, agents = read_store(a.letters_dir) if a.letters_dir else (read_dump(a.dump), {})
    rename = dict(r.split("=", 1) for r in a.rename)
    print(json.dumps(run(a.db, letters, agents, rename, a.founders), indent=1))


if __name__ == "__main__":
    main()
