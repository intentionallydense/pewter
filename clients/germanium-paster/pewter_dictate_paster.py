#!/usr/bin/env python3
"""Pewter Dictate cursor paster for germanium (macOS).

Long-polls `GET /_pewter/dictate/events` using a dedicated Matrix device access token
and pastes fresh non-Mac transcripts (`source != "mac"`, age <= 30s) at the active
macOS cursor, with a floating non-activating HUD toast and `Ctrl+Opt+Z` undo.

Stdlib-only Python 3.10+.
"""
from __future__ import annotations

import argparse
import collections
import getpass
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

DEFAULT_HOMESERVER = "https://pewter.intentiondense.net"
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "pewter" / "dictate-token"
DEFAULT_HELPER_BIN = Path.home() / ".local" / "libexec" / "pewter-mac-paster-helper"
DEFAULT_MAX_AGE_S = 30.0
AFTER_CHOICES = ("send", "newline", "none")
DEFAULT_WAIT_S = 25
SEEN_CAP = 256

# Prefer IPv4 first so Tailscale `tag:` / IPv4 ACLs on `tin` never stall on IPv6.
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_first_getaddrinfo(*args, **kwargs):
    res = _orig_getaddrinfo(*args, **kwargs)
    return sorted(res, key=lambda item: 0 if item[0] == socket.AF_INET else 1)


socket.getaddrinfo = _ipv4_first_getaddrinfo


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    sys.stdout.write(f"[{ts}] {msg}\n")
    sys.stdout.flush()


class FatalAuthError(RuntimeError):
    """Raised when the Matrix device token is rejected with HTTP 401/403."""


def read_token(token_file: Path) -> str:
    raw = token_file.expanduser().read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError(f"Empty Matrix token in {token_file}")
    return raw


def write_secret_token(token_file: Path, token: str) -> None:
    path = token_file.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token.strip() + "\n")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def login_device_token(
    homeserver: str,
    username: str,
    password: str,
    token_file: Path,
    device_name: str = "germanium-dictate-paster",
) -> dict:
    """Mints a dedicated Matrix access token so it can be revoked independently."""
    url = homeserver.rstrip("/") + "/_matrix/client/v3/login"
    payload = json.dumps(
        {
            "type": "m.login.password",
            "identifier": {"type": "m.id.user", "user": username},
            "password": password,
            "initial_device_display_name": device_name,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tok = data.get("access_token")
    if not isinstance(tok, str) or not tok.strip():
        raise RuntimeError("Login response missing access_token")
    write_secret_token(token_file, tok)
    return {
        "user_id": data.get("user_id"),
        "device_id": data.get("device_id"),
        "token_file": str(token_file.expanduser()),
    }


class MacHelperBackend:
    """Drives the compiled Swift AppKit/CGEvent paster helper, or falls back to pbcopy+osascript."""

    def __init__(self, helper_bin: Path = DEFAULT_HELPER_BIN, keep_clipboard: bool = False, after: str = "send"):
        self.helper_bin = helper_bin.expanduser()
        self.keep_clipboard = keep_clipboard
        self.after = after if after in AFTER_CHOICES else "none"
        self._proc: subprocess.Popen[str] | None = None

    def _ensure_helper(self) -> subprocess.Popen[str] | None:
        if sys.platform != "darwin" or not self.helper_bin.is_file():
            return None
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        try:
            self._proc = subprocess.Popen(
                [str(self.helper_bin)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=sys.stderr,
                text=True,
                bufsize=1,
            )
            return self._proc
        except OSError as exc:
            log(f"helper launch failed ({exc}); falling back to osascript")
            self._proc = None
            return None

    def paste(self, text: str, item_id: str, source: str) -> None:
        proc = self._ensure_helper()
        if proc is not None and proc.stdin is not None:
            cmd = {
                "cmd": "paste",
                "text": text,
                "id": item_id,
                "source": source,
                "keepClipboard": self.keep_clipboard,
                "after": self.after,
            }
            try:
                proc.stdin.write(json.dumps(cmd, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                if proc.stdout is not None:
                    _ = proc.stdout.readline()
                return
            except OSError as exc:
                log(f"helper pipe broke ({exc}); retrying via fallback")
                self.close()

        self._fallback_osascript_paste(text, source)

    def _fallback_osascript_paste(self, text: str, source: str) -> None:
        if sys.platform != "darwin":
            log(f"[dry-run non-macOS] would paste ({len(text)} chars from {source})")
            return
        prev: bytes | None = None
        if not self.keep_clipboard:
            try:
                prev = subprocess.check_output(["pbpaste"], timeout=2)
            except (subprocess.SubprocessError, OSError):
                prev = None
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=3)
        subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to keystroke "v" using command down'],
            check=True,
            timeout=4,
        )
        if self.after in ("send", "newline"):
            time.sleep(0.15)
            mod = " using shift down" if self.after == "newline" else ""
            subprocess.run(["osascript", "-e", f'tell application "System Events" to key code 36{mod}'], check=False, timeout=4)
        preview = (text[:64] + "…") if len(text) > 64 else text
        esc_preview = preview.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(
            [
                "osascript",
                "-e",
                f'display notification "{esc_preview}" with title "Dictated ({source})"',
            ],
            check=False,
            timeout=3,
        )
        if not self.keep_clipboard and prev is not None:
            time.sleep(0.25)
            subprocess.run(["pbcopy"], input=prev, check=False, timeout=3)

    def close(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


class DictatePoller:
    """Pure state machine + long-poll client for `/_pewter/dictate/events`."""

    def __init__(
        self,
        homeserver: str,
        token_getter: Callable[[], str],
        on_paste: Callable[[str, str, str], None],
        *,
        wait_s: int = DEFAULT_WAIT_S,
        max_age_s: float = DEFAULT_MAX_AGE_S,
        ignore_sources: set[str] | None = None,
        trailing_space: bool = False,
        now_fn: Callable[[], float] = time.time,
    ):
        self.homeserver = homeserver.rstrip("/")
        self.token_getter = token_getter
        self.on_paste = on_paste
        self.wait_s = max(1, min(55, int(wait_s)))
        self.max_age_s = float(max_age_s)
        self.ignore_sources = {s.lower() for s in (ignore_sources if ignore_sources is not None else {"mac"})}
        self.trailing_space = trailing_space
        self.now_fn = now_fn

        self.epoch: str | None = None
        self.after: int | None = None
        self._seen: collections.OrderedDict[str, None] = collections.OrderedDict()

    def _remember(self, item_id: str) -> bool:
        """Returns True if item_id is new, False if already processed."""
        if item_id in self._seen:
            self._seen.move_to_end(item_id)
            return False
        self._seen[item_id] = None
        while len(self._seen) > SEEN_CAP:
            self._seen.popitem(last=False)
        return True

    def fetch_events_once(self) -> dict:
        qs: dict[str, str | int] = {"wait": self.wait_s}
        if self.after is not None:
            qs["after"] = self.after
        url = f"{self.homeserver}/_pewter/dictate/events?{urllib.parse.urlencode(qs)}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self.token_getter()}",
                "Accept": "application/json",
            },
        )
        timeout = float(self.wait_s) + 15.0
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.HTTPError as err:
            code = err.code
            err.close()
            if code in (401, 403):
                raise FatalAuthError(f"HTTP {code} from {url} — device token invalid or revoked") from None
            raise

    def process_payload(self, data: dict) -> int:
        """Updates cursor/epoch state and pastes qualifying items. Returns count pasted."""
        if not isinstance(data, dict):
            return 0
        new_epoch = data.get("epoch")
        next_seq = data.get("next")
        items = data.get("items")
        if not isinstance(items, list):
            items = []

        was_initial = self.after is None
        epoch_changed = isinstance(new_epoch, str) and new_epoch != "" and self.epoch is not None and new_epoch != self.epoch

        if isinstance(new_epoch, str) and new_epoch:
            self.epoch = new_epoch

        if epoch_changed:
            log("pewter-transcribe daemon epoch changed; resyncing cursor to head")
            if isinstance(next_seq, int):
                self.after = next_seq
            else:
                self.after = None
                return 0

        if isinstance(next_seq, int):
            self.after = next_seq

        # Initial head-sync response carries empty items per spec, and even if non-empty
        # we never replay pre-startup transcripts at the user's cursor.
        if was_initial:
            for it in items:
                if isinstance(it, dict) and isinstance(it.get("id"), str):
                    self._remember(it["id"])
            return 0

        now = self.now_fn()
        pasted = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            item_id = str(it.get("id") or "")
            raw_text = it.get("text")
            if not isinstance(raw_text, str):
                continue
            text = raw_text.strip()
            if not text:
                continue
            source = str(it.get("source") or "unknown").strip()
            if source.lower() in self.ignore_sources:
                continue
            ts = it.get("ts")
            if isinstance(ts, (int, float)):
                age = now - float(ts)
                if age > self.max_age_s:
                    log(f"skipping stale dictate seq={it.get('seq')} age={age:.1f}s > {self.max_age_s:.0f}s")
                    if item_id:
                        self._remember(item_id)
                    continue
            if item_id and not self._remember(item_id):
                continue
            out_text = (text + " ") if self.trailing_space else text
            self.on_paste(out_text, item_id or f"seq-{it.get('seq')}", source)
            pasted += 1
        return pasted

    def step(self) -> int:
        payload = self.fetch_events_once()
        return self.process_payload(payload)

    def run_forever(self, stop_check: Callable[[], bool] | None = None) -> None:
        backoff = 1.0
        log(f"pewter-dictate-paster watching {self.homeserver}/_pewter/dictate/events (max_age={self.max_age_s:.0f}s)")
        while stop_check is None or not stop_check():
            try:
                count = self.step()
                if count:
                    log(f"pasted {count} dictate item(s) (cursor={self.after})")
                backoff = 1.0
            except FatalAuthError as exc:
                log(f"FATAL: {exc}")
                raise
            except KeyboardInterrupt:
                log("stopping on SIGINT")
                break
            except Exception as exc:
                # Never log transcript text; only connection/status diagnostics.
                log(f"poll error ({type(exc).__name__}: {exc}); retrying in {backoff:.0f}s")
                time.sleep(backoff)
                backoff = min(20.0, backoff * 2.0)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Paste whispered Watch/iPhone Pewter dictations at the Mac cursor.")
    ap.add_argument("--homeserver", default=os.environ.get("PEWTER_HS", DEFAULT_HOMESERVER))
    ap.add_argument("--token-file", type=Path, default=Path(os.environ.get("PEWTER_DICTATE_TOKEN_FILE", DEFAULT_TOKEN_FILE)))
    ap.add_argument("--helper-bin", type=Path, default=DEFAULT_HELPER_BIN)
    ap.add_argument("--wait", type=int, default=DEFAULT_WAIT_S, help="Long-poll wait seconds (1..55)")
    ap.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE_S, help="Drop transcripts older than N seconds")
    ap.add_argument("--ignore-sources", default="mac", help="Comma-separated sources to ignore (default: mac)")
    ap.add_argument("--keep-clipboard", action="store_true", help="Leave dictated text on the macOS clipboard")
    ap.add_argument("--after", choices=AFTER_CHOICES, default=os.environ.get("PEWTER_DICTATE_AFTER", "send"),
                    help="Key after each paste: send = Return (default), newline = Shift+Return, none")
    ap.add_argument("--trailing-space", action="store_true", help="Append a trailing space to each paste")
    ap.add_argument("--login", metavar="USERNAME", help="Mint a dedicated Matrix device token and save to --token-file")
    ap.add_argument("--device-name", default="germanium-dictate-paster", help="Matrix device display name for --login")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.login:
        pw = os.environ.get("PEWTER_PASSWORD") or getpass.getpass(f"Matrix password for {args.login}: ")
        info = login_device_token(args.homeserver, args.login, pw, args.token_file, device_name=args.device_name)
        log(f"saved dedicated Matrix token for {info['user_id']} (device={info['device_id']}) -> {info['token_file']}")
        return 0

    if not args.token_file.expanduser().is_file():
        sys.stderr.write(
            f"Missing token file {args.token_file}.\n"
            f"Run `{sys.argv[0]} --login <matrix-username>` once to create a dedicated germanium device token.\n"
        )
        return 2

    ignore = {s.strip().lower() for s in args.ignore_sources.split(",") if s.strip()}
    backend = MacHelperBackend(helper_bin=args.helper_bin, keep_clipboard=args.keep_clipboard, after=args.after)
    poller = DictatePoller(
        homeserver=args.homeserver,
        token_getter=lambda: read_token(args.token_file),
        on_paste=backend.paste,
        wait_s=args.wait,
        max_age_s=args.max_age,
        ignore_sources=ignore,
        trailing_space=args.trailing_space,
    )
    try:
        poller.run_forever()
    except FatalAuthError:
        return 3
    finally:
        backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
