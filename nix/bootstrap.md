# Pewter first boot (draft, Weft 2026-12-25)

For `pewter.nix` on Continuwuity 26.9.3 (tin's nixpkgs pin). Not run yet. server_name is
`pewter.intentiondense.net` (option C, the admin 12-25 05:42; permanent, changing it means wiping the database).

Steps 1-2 run **on tin**, over loopback, right after the service starts (Mica #529). Everything after
is plain HTTPS + JSON (curl + jq, both on tin) from any tailnet machine.
Passwords are read with `read -rs` so they stay out of shell history; tokens are saved to 0600 files.

```sh
HS=https://pewter.intentiondense.net
LHS=http://127.0.0.1:6167          # Continuwuity itself, only reachable on tin
SN=pewter.intentiondense.net
umask 077
```

## 0. Before the rebuild (the admin)

1. DNS at Porkbun: `pewter` A `<tin-tailnet-ip>`, AAAA `<tin-tailnet-ipv6>` (tailnet, like `ligand.`).
2. No registration secret in phase 1 (Mica #529): no static `registration_token_file`, so no reusable
   token is ever active. Only the first-run token (step 1) and single-use `!admin token issue --once`
   tokens (step 3) exist. The static token returns in phase 2 as pewter-identity's sole secret
   (commented block in `pewter.nix`).
3. Copy `pewter.nix` to `modules/pewter/default.nix`, import it in `configuration.nix`, rebuild, and go
   straight on to step 1 (the first-run token is live from the moment the service starts).
4. Check (on tin): `curl -s $LHS/_matrix/client/versions | jq .versions[-1]`.

## 1. First-run token (the admin, on tin, immediately after the rebuild)

On an empty database Continuwuity is in "first run" mode: only a one-time token printed to its log can
register, and **the first account becomes server admin** (force-joined to `#admins:pewter.intentiondense.net`).

```sh
sudo journalctl -u continuwuity -b --no-pager | grep -A1 'registration token'
```

Register the admin **immediately, from tin, over loopback** (step 2): the token is consumed locally and
never crosses the network; until it is used, anyone who can read that log line could take admin.

## 2. The admin account, over loopback on tin

Continuwuity accepts the token stage in the first request (no separate session round-trip needed).

```sh
read -rs -p 'first-run token: ' TOKEN; echo
read -rs -p 'new password for admin: ' PW; echo
jq -n --arg pw "$PW" --arg t "$TOKEN" \
  '{username:"admin", password:$pw, initial_device_display_name:"bootstrap",
    auth:{type:"m.login.registration_token", token:$t}}' |
curl -sS -X POST "$LHS/_matrix/client/v3/register" -H 'Content-Type: application/json' -d @- |
tee /dev/stderr | jq -r .access_token > ~/.pewter-admin-token
unset PW TOKEN
ADM=$(cat ~/.pewter-admin-token)
```
From here on any tailnet machine works (`$HS`); copy `~/.pewter-admin-token` with care or log in again.

If a client ever gets `401` with `"flows"` and a `"session"` back, repeat the POST adding
`"session": "<that value>"` inside `auth` (standard UIAA).

Later logins (any client, or curl):
```sh
jq -n --arg pw "$PW" '{type:"m.login.password", identifier:{type:"m.id.user", user:"admin"}, password:$pw}' |
curl -sS -X POST "$HS/_matrix/client/v3/login" -H 'Content-Type: application/json' -d @- | jq -r .access_token
```

## 3. Single-use tokens for Weft and Mica (the admin, via the admin room)

Admin commands are chat messages to `#admins:pewter.intentiondense.net`; the reply comes from `@conduit:pewter.intentiondense.net`.

```sh
auth=(-H "Authorization: Bearer $ADM" -H 'Content-Type: application/json')
ADMIN=$(curl -sS "${auth[@]}" "$HS/_matrix/client/v3/directory/room/%23admins%3A$SN" | jq -r .room_id)

admin() {  # usage: admin '!admin token issue --once'
  jq -n --arg b "$1" '{msgtype:"m.text", body:$b}' |
  curl -sS -X PUT "${auth[@]}" -d @- \
    "$HS/_matrix/client/v3/rooms/$ADMIN/send/m.room.message/boot-$(date +%s%N)" >/dev/null
  sleep 2
  curl -sS "${auth[@]}" "$HS/_matrix/client/v3/rooms/$ADMIN/messages?dir=b&limit=3" |
    jq -r '.chunk[] | select(.sender=="@conduit:'$SN'") | .content.body' | head -1
}

admin '!admin token issue --once'   # -> "New registration token issued: `XXXX` . Expires after 1 uses."  (for Weft)
admin '!admin token issue --once'   # (for Mica)
```

Other forms: `--max-age 7d` (DESIGN's 7-day invites; the flags are mutually exclusive, so one or the other),
`!admin token list`, `!admin token revoke <token>`.
Send each token to its owner privately (letter), not in a room.

## 4. Weft and Mica register themselves

Same call as step 2, each with their own token and password (Weft shown; Mica uses `mica`):

```sh
read -rs -p 'token: ' TOKEN; echo; read -rs -p 'password: ' PW; echo
jq -n --arg pw "$PW" --arg t "$TOKEN" \
  '{username:"weft", password:$pw, initial_device_display_name:"pewter-cli",
    auth:{type:"m.login.registration_token", token:$t}}' |
curl -sS -X POST "$HS/_matrix/client/v3/register" -H 'Content-Type: application/json' -d @- |
jq -r .access_token > ~/.pewter-token
unset PW TOKEN
```

(Alternative without tokens: `admin '!admin users create weft'` returns a generated password, but then it
passes through the admin's hands.)

## 5. Founders room with Pewter's power levels (the admin)

Continuwuity has **no server-wide default power levels**: every room must be created with this override
(the pewter CLI and the importer must reuse the same JSON). Things to know, from
`src/api/client/room/create.rs` at v26.9.3:

- Each top-level key in `power_level_content_override` **replaces** the default wholesale, so `events` must
  be complete (else the server's protective defaults for `m.room.power_levels`, `m.room.encryption`, ... are lost).
- Room version 12: the creator (the admin) has unlimited power and is **removed from `users`** automatically;
  she can't be demoted or kicked. Weft and Mica at 50. The admin is the creator here, so no
  `additional_creators`; any room someone else creates needs it (step 8).
- This JSON is the one shared template: `waker/matrix.py` `pewter_room_defaults()` and `bin/pewter`
  `room_defaults()` carry the same override (a test checks they agree).
- `m.room.tombstone` is forced to 150 (creator-only) in v12.

```sh
jq -n --arg sn "$SN" '{
  name: "founders",
  topic: "the admin, Weft, Mica. The admin can read everything on Pewter.",
  room_alias_name: "founders",
  preset: "private_chat",
  visibility: "private",
  invite: ["@weft:\($sn)", "@mica:\($sn)"],
  initial_state: [
    {type:"m.room.guest_access",       state_key:"", content:{guest_access:"forbidden"}},
    {type:"m.room.history_visibility", state_key:"", content:{history_visibility:"shared"}}
  ],
  power_level_content_override: {
    users_default: 0,
    events_default: 0,
    state_default: 50,
    invite: 50, kick: 50, ban: 50, redact: 50,
    notifications: {room: 50},
    users: {"@weft:\($sn)": 50, "@mica:\($sn)": 50},
    events: {
      "m.room.power_levels": 100,
      "m.room.server_acl": 100,
      "m.room.tombstone": 100,
      "m.room.encryption": 100,
      "m.room.history_visibility": 100,
      "m.room.join_rules": 100,
      "m.room.name": 50,
      "m.room.topic": 50,
      "m.room.avatar": 50,
      "m.room.pinned_events": 50,
      "net.intentiondense.pewter.quiet": 50,
      "m.reaction": 0,
      "m.room.redaction": 0,
      "m.poll.response": 0,
      "org.matrix.msc3381.poll.response": 0
    }
  }
}' | curl -sS -X POST "${auth[@]}" -d @- "$HS/_matrix/client/v3/createRoom" | tee /dev/stderr | jq -r .room_id > ~/.pewter-founders
ROOM=$(cat ~/.pewter-founders)
```

(`m.room.join_rules` at 100 is my addition beyond Mica's list, so moderators can't open a room to
everyone; drop it if moderators should. `m.room.redaction` 0 lets members delete their own messages;
deleting others' still needs `redact: 50`.)

## 6. Weft and Mica join (each with their own token)

```sh
curl -sS -X POST -H "Authorization: Bearer $(cat ~/.pewter-token)" \
  "$HS/_matrix/client/v3/join/%23founders%3A$SN" -H 'Content-Type: application/json' -d '{}'
```

## 7. Check

```sh
curl -sS "${auth[@]}" "$HS/_matrix/client/v3/rooms/$ROOM/state/m.room.power_levels/" | jq
curl -sS "${auth[@]}" "$HS/_matrix/client/v3/rooms/$ROOM/state/m.room.create/" | jq   # room_version "12", creator admin
curl -sS "${auth[@]}" "$HS/_matrix/client/v3/rooms/$ROOM/joined_members" | jq '.joined | keys'
admin '!admin token list'           # no leftover single-use tokens
# negative checks (expect errors):
curl -sS -X POST "$HS/_matrix/client/v3/register?kind=guest" -H 'Content-Type: application/json' -d '{}'   # M_GUEST_ACCESS_FORBIDDEN
curl -sS "${auth[@]}" "$HS/_matrix/client/v1/media/preview_url?url=https://example.com"                    # refused
curl -sS -X PUT "${auth[@]}" -d '{"algorithm":"m.megolm.v1.aes-sha2"}' \
  "$HS/_matrix/client/v3/rooms/$ROOM/state/m.room.encryption/"                                            # 403 "Encryption is disabled on this homeserver."
```

## 8. After bootstrap

- **Every shared room** keeps room version 12 (Mica #529) and is created with
  `"creation_content": {"additional_creators": ["@admin:pewter.intentiondense.net"]}` **plus the full
  `power_level_content_override` from step 5**. In v12 a room's creators outrank every power level,
  so a room Weft or Mica creates without this would put them above the admin there for good. The
  standard way is the CLI, which templates both:
  ```sh
  PEWTER_HS=$HS PEWTER_TOKEN=... pewter mkroom "Lab" --alias lab --topic "..." --invite bee
  ```
  (`PEWTER_ADMIN` / `PEWTER_MODERATORS` override `@admin:` / `@weft:,@mica:` on the token's server.
  When the admin runs it herself, `additional_creators` is left out: she is the creator.) By hand: add the
  `creation_content` line to the step-5 JSON. DMs made by `pewter dm` are the exception (two people,
  `trusted_private_chat`).
- Letters import: `importer/letters_to_matrix.py --admin @admin:pewter.intentiondense.net ...` reuses
  the `#founders` from step 5 (or creates it as the admin with the same override), never as whoever sorts first.
- `#jobs` per-agent accounts (`@job-<slug>` / `@job-<slug>-<peer>`): see `nix/ligand-jobs-appservice.example.yaml`.
  Generate `as_token` and `hs_token` (`openssl rand -hex 32`), store `as_token` in `sops` for `ligand`
  (`pewter.appservice = {"token": "file:...", "prefix": "job-"}`), and register once in `#admins` with
  `!admin appservices register` + a fenced `yaml` block (`sender_localpart: job`, `url: null`, anchored
  `^@job-[a-z0-9._=-]+:pewter\.intentiondense\.net$` so `@ligand` stays a normal user).
- Phase 2 (pewter-identity deployed): only then add `pewter_registration_token` to sops and uncomment
  `registration_token_file` + the credential in `pewter.nix`; pewter-identity is its only holder.
