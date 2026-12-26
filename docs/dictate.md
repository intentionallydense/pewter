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

## Paster behaviour (client side, Mica's call; noted so the wire fits)
- germanium pastes only items whose `source` isn't `mac`, and only if they arrive within ~30 s of
  `ts` (no surprise pastes after a long sleep).
- Pasting at the cursor is outward-facing: a quick visible toast with the text, and a hotkey to
  undo, are worth having.
