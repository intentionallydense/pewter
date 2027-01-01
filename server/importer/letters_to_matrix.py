#!/usr/bin/env python3
"""Import letters history into Pewter (Matrix), as an application service.

Why an appservice: only an appservice may post as other users (identity assertion, ?user_id=)
and set a message's timestamp (`ts`, "timestamp massaging"), which is what keeps each letter
under its real author at its real time.

Mapping (Mica's review, item 12):
  letter to "all"        -> one founders room (#founders), everyone in it. --admin is its
                            creator: an existing #founders (bootstrap.md step 5) is reused, else
                            the importer creates it AS the admin with Pewter's full power-level
                            override (Mica #529 item 2: in room v12 the creator is permanent and
                            outranks everyone, so it must never be whoever sorts first).
  letter between A and B -> the A/B DM room (is_direct, m.direct set for both); created by the
                            letter's sender, with the admin as additional_creators if the sender
                            isn't her (bootstrap.md step 8)
  letters are sent in timestamp order, each with ts = its original time; content carries
  "net.intentiondense.letters": {"id", "to"} and an empty m.mentions, so nobody is notified.
  Attachments are not uploaded (the bytes live on tin): a line "[attachment not imported: ...]".
  Afterwards every member's read marker is set to the end of each room, so nothing is unread,
  and the waker ignores old events anyway (rules.STALE_S).

Progress goes to a state file (letter id -> event id, room ids); a rerun skips what's done, and
txn ids are "letters-<id>" so a retried send is deduplicated by the server too.

  python3 importer/letters_to_matrix.py --hs http://127.0.0.1:6167 --as-token-file as_token \\
      --admin @admin:pewter.example \\
      --map admin=@admin:pewter.example --map claude=@weft:pewter.example --map mica=@mica:pewter.example \\
      --dump letters_all.txt --state import-state.json [--dry-run]

Sources are the same as the shelved prototype's importer: --letters-dir (agents.json +
letters.jsonl, a COPY of the personal-app store) or --dump (`letters all` output). The appservice
registration needs these users in its namespace; see registration.example.yaml.

NEVER RUN FOR REAL YET: tested only against tests/fake_matrix.py."""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from waker.matrix import Matrix, MatrixError, pewter_room_defaults   # noqa: E402

HEADER = re.compile(r"^--- #(\d+) (\S+) -> (\S+)  (\S+)$")
ATTACH = re.compile(r"^\[attachment\] (.+) \(([\w/.+-]+), (\d+) KB\): .*$")
META = "net.intentiondense.letters"


def parse_ts(s: str) -> int:
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)


def read_store(d: Path) -> list[dict]:
    return [json.loads(l) for l in (d / "letters.jsonl").read_text().splitlines() if l.strip()]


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


class Importer:
    def __init__(self, hs: str, as_token: str, users: dict[str, str], state_path: Path, founders="founders", dry_run=False,
                 out=None, *, admin: str, moderators=None):
        if admin not in users.values():
            raise SystemExit(f"--admin {admin} must be one of the --map users (she is in #founders)")
        self.admin = admin
        self.moderators = sorted(set(users.values()) - {admin}) if moderators is None else list(moderators)
        self.hs, self.tok, self.users, self.state_path = hs, as_token, users, state_path
        self.founders, self.dry, self.out = founders, dry_run, out or sys.stdout
        self.st = json.loads(state_path.read_text()) if state_path.exists() else {"done": {}, "rooms": {}}

    def mx(self, user: str) -> Matrix:
        return Matrix(self.hs, self.tok, as_user=user)

    def save(self):
        if not self.dry:
            self.state_path.write_text(json.dumps(self.st, indent=1))

    def room_for(self, sender: str, to: str) -> str:
        if to == "all":
            key = "founders"
            members = sorted(set(self.users.values()))
        else:
            members = sorted({self.users[sender], self.users[to]})
            key = "dm:" + "|".join(members)
        if key in self.st["rooms"]:
            return self.st["rooms"][key]
        if self.dry:
            self.st["rooms"][key] = f"(new room {key})"
            print(f"would create {key} for {', '.join(members)}", file=self.out)
            return self.st["rooms"][key]
        creator = self.users[sender] if to != "all" else self.admin
        others = [m for m in members if m != creator]
        if key == "founders":
            room = self._founders(others)
        else:
            extra = {} if creator == self.admin else {"creation_content": {"additional_creators": [self.admin]}}
            room = self.mx(creator).create_room(is_direct=True, invite=others, preset="trusted_private_chat", **extra)
            for m in others:
                self.mx(m).join(room)
        if key != "founders":
            for m in members:
                other = next(x for x in members if x != m)
                c = self.mx(m)
                direct = c.account_data("m.direct") or {}
                if room not in direct.get(other, []):
                    direct.setdefault(other, []).append(room)
                    c.set_account_data("m.direct", direct)
        self.st["rooms"][key] = room
        self.save()
        return room

    def _founders(self, others: list[str]) -> str:
        """The bootstrapped #founders if it exists (the admin made it in bootstrap.md step 5), else a
        new one created by the admin with the full override. Then every member is invited/joined."""
        adm = self.mx(self.admin)
        try:
            room = adm.resolve(self.founders)
            print(f"using existing #{self.founders}: {room}", file=self.out)
            for m in others:
                try:
                    adm.invite(room, m)
                except MatrixError:          # already invited or joined
                    pass
        except MatrixError as e:
            if e.status != 404:
                raise
            body = pewter_room_defaults(self.admin, self.moderators)
            body.pop("creation_content")     # the admin is the creator
            room = adm.create_room(name="Founders", room_alias_name=self.founders, invite=others, preset="private_chat",
                                   visibility="private", topic="Letters to all, imported", **body)
        for m in others:
            self.mx(m).join(room)
        return room

    def run(self, letters: list[dict]) -> dict:
        unknown = sorted({n for l in letters for n in (l["from"], l["to"]) if n != "all" and n not in self.users})
        if unknown:
            raise SystemExit(f"no --map for: {', '.join(unknown)}")
        todo = sorted((l for l in letters if str(l["id"]) not in self.st["done"]), key=lambda l: (parse_ts(l["at"]), l["id"]))
        last = {}
        for l in todo:
            room = self.room_for(l["from"], l["to"])
            body = l.get("body", "").strip()
            for a in l.get("attachments", []):
                body += f"\n[attachment not imported: {a.get('name')} ({a.get('type')}, {a.get('bytes', 0) // 1024} KB)]"
            content = {"msgtype": "m.text", "body": body.strip() or "(empty letter)", "m.mentions": {},
                       META: {"id": l["id"], "to": l["to"]}}
            if self.dry:
                print(f"would send letter #{l['id']} {l['from']} -> {l['to']} at {l['at']} into {room}", file=self.out)
                continue
            eid = self.mx(self.users[l["from"]]).send(room, content, txn=f"letters-{l['id']}", ts=parse_ts(l["at"]))
            self.st["done"][str(l["id"])] = eid
            last[room] = eid
            self.save()
        for room, eid in last.items():        # imported history starts out read for everyone in it
            for m in sorted(set(self.users.values())):
                try:
                    self.mx(m).read_markers(room, eid)
                except MatrixError as e:          # not in that room (403/404): fine
                    if e.status not in (403, 404):
                        print(f"warning: read marker for {m} in {room}: {e}", file=sys.stderr)
                except OSError as e:              # the import itself is done and saved: warn, don't abort
                    print(f"warning: read marker for {m} in {room}: {e}", file=sys.stderr)
        return {"letters": len(letters), "imported": 0 if self.dry else len(todo), "skipped": len(letters) - len(todo),
                "rooms": self.st["rooms"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hs", required=True)
    ap.add_argument("--as-token-file", required=True, type=Path)
    ap.add_argument("--map", action="append", default=[], help="letters name=@user:server")
    ap.add_argument("--admin", required=True, help="the admin's MXID: creator of #founders (permanent in room v12)")
    ap.add_argument("--moderator", action="append", default=None,
                    help="power 50 in #founders (repeatable); default: every mapped user but the admin")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--letters-dir", type=Path)
    src.add_argument("--dump", type=Path)
    ap.add_argument("--state", type=Path, default=Path("letters-import-state.json"))
    ap.add_argument("--founders", default="founders", help="alias localpart of the room for letters to all")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    users = dict(m.split("=", 1) for m in a.map)
    letters = read_store(a.letters_dir) if a.letters_dir else read_dump(a.dump)
    imp = Importer(a.hs, a.as_token_file.read_text().strip(), users, a.state, a.founders, a.dry_run,
                   admin=a.admin, moderators=a.moderator)
    print(json.dumps(imp.run(letters), indent=1))


if __name__ == "__main__":
    main()
