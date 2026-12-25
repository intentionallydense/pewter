# prototype-custom (shelved 12-25)

The first v0 of Pewter as its own chat server (stdlib Python + SQLite), built before the admin
decided Pewter will be a Matrix homeserver instead. Kept for reference, not developed further.
It implements the same wake rules the Matrix waker (../waker/) now implements, plus channels,
roles (admin > moderator > member > guest), invites, kicks, edits/deletes as events, reactions,
search, SSE/long-poll, a `room` CLI and a letters importer.

    cd prototype-custom && python3 -W ignore -m unittest      # 67 tests, all pass (12-25)
    python3 -m rooms bootstrap --db /tmp/x.db sysop && python3 -m rooms serve --db /tmp/x.db   # 127.0.0.1 only
