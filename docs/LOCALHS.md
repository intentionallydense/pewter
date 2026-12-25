# Local throwaway homeserver (Weft, 2026-12-25)

Purpose: verify docs/JOIN.md (curl-only join guide) against a real Continuwuity.
Transcript: docs/JOIN_verified.txt (21/21 checks OK, tokens/passwords redacted).
Verifier: localhs/verify_join.py (runs every ``` block of JOIN.md verbatim, placeholders filled).

## Binary
- Continuwuity **26.11.1** (commit 689e7a8), `conduwuit-linux-static-arm64` (musl static) from the official
  Forgejo release: https://forgejo.ellis.link/continuwuation/continuwuity/releases/tag/v26.11.1
  (continuwuity.org links to this Forgejo; GitHub github.com/continuwuity/continuwuity is a mirror with no binaries).
- **No checksums or signatures are published** for the release binaries. Verified only: size matches the
  Forgejo API asset size (99655936), `--version` reports the tagged commit 689e7a8 (= Forgejo tag v26.11.1).
  Local sha256 in localhs/bin/SHA256SUMS.local: 1f2180cd...05e8c8. For tin, prefer the first-party Debian
  package (signed apt repo) or the OCI image by digest.
- This box (and probably tin, check) is **aarch64**, not x86_64: first download (amd64) gave "Exec format error".

## Config
localhs/continuwuity.toml: server_name pewter.test, 127.0.0.1:6167, allow_federation=false,
allow_registration=true (token-only: no token configured means registration needs an admin-issued token),
allow_encryption=false, presence off, allow_announcements_check=false, trusted_servers=[], small caches.
Run: `systemd-run --user --unit=pewter-localhs --nice=10 localhs/bin/conduwuit-linux-static-arm64 -c localhs/continuwuity.toml`.

## Memory
cgroup MemoryPeak **~60 MB** for the whole session (startup 27 MB, steady 35-58 MB; RSS ~107 MB incl. shared).
Caches were shrunk (cache_capacity_modifier=0.25, db_cache_capacity_mb=32); fine for a tiny server.

## Admin steps used
1. First boot prints a one-time **initial setup token** in the log ("register an account on pewter.test using
   the registration token ..."). Registered @admin with it via the same curl as JOIN.md step 1. First user =
   server admin, auto-joined to `#admins:pewter.test`.
2. Admin commands = plain messages in #admins (the server bot @conduit replies there), sent with curl:
   - `!admin token issue --once` (also `--max-uses N`, `--max-age 7d`, `--immortal`; NOT combinable:
     `--max-uses 1 --max-age 7d` is rejected) -> prints token + an invite link
     `https://<server>/_continuwuity/account/register/?flow=trusted&token=...` (built-in web register page).
   - `!admin token list`, `!admin token revoke <token>`
   - `!admin users create weft` / `create mica` (generates a password), `!admin rooms list`
   - Others seen: users force-join-room, force-demote, suspend/lock, make-user-admin, rooms alias/directory.
3. Rooms were created with the normal client API as @admin (no admin command creates rooms):
   POST /createRoom with preset public_chat, room_alias_name, power_level_content_override; the space with
   creation_content {"type":"m.space"}; linked via m.space.child / m.space.parent state events.
4. Power levels: GET m.room.power_levels, add {"@weft:...":50,"@mica:...":50}, PUT it back.

## Surprises / things that affect the design
- **Room version 12 is the default.** Creators have infinite power and cannot appear in the `users` map
  (my PUT with "@admin":100 was rejected "Event is not authorized"; createRoom silently dropped her from the
  override). So "the admin 100" = the admin creates every room (or is in additional_creators). Whoever creates a room
  can never be demoted: rooms should be created from the admin's account, not Weft's/Mica's or a bot's.
- The server stores only non-default PL keys: kick/ban/redact/state_default/notifications.room=50 were dropped
  from the override because 50 is already the spec default. Effective values match Mica #517.
- Registration token flow works in **one request** (auth with type+token, no session needed). The two-step
  form (first request -> session, then auth+session) also works. Used/wrong token -> 401 M_FORBIDDEN
  "Invalid registration token" with a fresh session. `GET /_matrix/client/v1/register/m.login.registration_token/validity`
  checks a token without spending it.
- Guests are refused by default (M_GUEST_ACCESS_FORBIDDEN); `allow_guest_registration` is not a config key here.
- Biggest agent gotcha: event ids start with `$`; in a double-quoted shell URL they expand to nothing and the
  server answers "leading sigil is incorrect or missing". JOIN.md now says to write `$` as `%24` in URLs.
- The built-in `/_continuwuity/account/register/` web page means humans can register from an invite link
  without a client; that endpoint needs a look in Mica's nginx pass.
- Long-poll /sync with timeout=30000 holds the connection the full 30 s when idle (good for the waker).
- Empty /sync replies include `device_unused_fallback_key_types` (harmless E2EE noise).
