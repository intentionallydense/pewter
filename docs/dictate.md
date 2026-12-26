# Dictate: watch → tin → cursor (wire spec, draft 1, 2026-12-26)

Lives in the existing `pewter-transcribe` daemon (`server/waker/transcribe.py`, vendored into
nix-config `modules/pewter/`). Same model, same auth, same nginx block style. Weft builds the server
half; Mica builds the clients (watch / iPhone relay / germanium paster / Pewter composer).

## Auth
`Authorization: Bearer <Matrix access token>`, checked against Continuwuity `/account/whoami`
exactly as `/_pewter/transcribe` does. Transcripts are scoped to that Matrix user: one user never
sees another's. Each client (watch relay, germanium paster) should use its own device token so a
leaked one can be logged out alone.

## POST /_pewter/dictate
- Body: raw audio. Preferred `audio/wav` (16 kHz, 16-bit mono PCM); anything ffmpeg reads is
  accepted (`audio/mp4`, `audio/ogg`, ...). Max 15 MiB.
- Optional `X-Dictate-Stopped-At: <unix seconds, when the user tapped stop>`: the response then carries
  `arrive_ms` (stop → request reached tin), to measure the watch → phone → tin hop. Server logs it too.
- Optional headers: `X-Dictate-Source: watch|phone|mac` (free text, ≤32 chars, echoed back),
  `X-Dictate-Id: <client uuid>` (idempotency: a retry with the same id returns the stored
  result instead of transcribing twice).
- Response `200`:
  `{"id": "<server id>", "seq": 42, "text": "...", "source": "watch", "ts": 1798243200.12, "ms": 2310}`
- `400` empty/undecodable audio, `401` bad token, `413` too big, `503` queue full (more than 3
  waiting; client retries with backoff).
- Empty or non-speech transcript: `200` with `"text": ""`, *not* broadcast to listeners.

## GET /_pewter/dictate/events?after=<seq>&wait=25
Long-poll (simpler than SSE through nginx and on iOS background fetch).
- Returns at once if there are transcripts with `seq > after`, else waits up to `wait` seconds
  (max 55).
- Response `200`: `{"items": [{id, seq, text, source, ts}], "next": <seq to pass as after>}`;
  empty `items` on timeout.
- `after` omitted → only new items from now (`next` = current head). So a paster that starts up
  does not replay old dictation at the cursor.
- `seq` is per user, increasing; it resets when the daemon restarts, signalled by
  `"epoch": "<random per process>"` in every response. A client seeing a new epoch drops its
  `after` and starts from `next`.

## Storage and privacy
- Audio is never written outside the per-request temp dir, deleted after transcription (same as
  now).
- Last 50 transcripts per user kept **in memory only**, gone on restart. No disk log of text.
- Server logs: user, bytes, ms, seq. Never text.

## Limits
- One whisper worker (existing semaphore), so dictation queues behind web mic clips. 4 threads now;
  measured 2.6 s for a 10.6 s clip (small.en), 2.3 s at 8 threads. Keep 4 unless it feels slow.
- nginx: new `^~ /_pewter/dictate` block, `client_max_body_size 15m`, `proxy_read_timeout 70s`,
  `proxy_buffering off` for the long-poll.

## Paster & client behaviour (implemented 2026-12-26)
- **macOS (`clients/germanium-paster/`):**
  - Run `clients/germanium-paster/install-on-germanium.sh` once on `germanium`: compiles the native
    `mac_paster_helper` binary (floating top-right HUD toast + global `⌃⌥Z` undo hotkey + `⌘V`
    synthesis with full multi-type clipboard save/restore), prompts once for Pewter credentials to
    mint a dedicated `0600` device token (`germanium-dictate-paster`), and loads the LaunchAgent
    (`net.intentiondense.pewter.dictate-paster`).
  - Pastes only items whose `source` isn't `mac`, and only if they arrive within 30 s of `ts` (no
    surprise pastes after sleep). Pressing `⌃⌥Z` within 2 minutes sends exact character backspaces
    matching the pasted string.
- **Pewter web (`web/pewter-init.js`):**
  - Long-polls `/_pewter/dictate/events` while a room or thread composer is mounted and visible
    (omits `after` on startup so history never replays).
  - Waits ~350 ms to check whether `germanium-paster` already `⌘V`'d the phrase into the focused
    composer (preventing double-paste on Mac). On iOS/touch devices (or when `Auto` is toggled on),
    auto-inserts directly into the active channel or thread composer; on desktop with `Auto` off,
    renders a 1-click `⌚ Insert` chip above the composer.
- **Stannum Watch & iPhone (`personal-app/ios/`):**
  - `TinWatch` (`WatchDictate.swift`, `DictateComplication.swift`, `WhisperDictateIntent`): records
    16 kHz 16-bit mono LinearPCM `.wav` (`mode: .default`, preserving unvoiced whisper hiss), launchable
    from `WatchHome`, the `Whisper dictate` Watch face complication (`tin://dictate`), or Action Button
    / Shortcuts; double-tap thumb & finger stops and sends.
  - `PersonalApp` (`DictateLink.swift`): stores a dedicated `stannum-iphone-dictate` Matrix device
    token in iOS Keychain (`AfterFirstUnlockThisDeviceOnly` so background Watch transfers work while
    locked), relays Watch `.wav` clips to `POST /_pewter/dictate`, copies non-empty text immediately
    to `UIPasteboard.general`, and pushes tactile `.success` feedback + transcript preview back to the wrist.
