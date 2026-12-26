#!/usr/bin/env bash
set -euo pipefail

# Installs the Pewter Dictate cursor paster LaunchAgent on germanium (macOS):
#   1. Compiles `mac_paster_helper.swift` -> `~/.local/libexec/pewter-mac-paster-helper`
#   2. Installs `pewter_dictate_paster.py` -> `~/.local/libexec/pewter_dictate_paster.py`
#   3. Prompts for a dedicated Matrix device login if `~/.config/pewter/dictate-token` is missing
#   4. Loads `~/Library/LaunchAgents/net.intentiondense.pewter-dictate.plist`

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
DEST_DIR="$HOME/.local/libexec"
CFG_DIR="$HOME/.config/pewter"
PLIST_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/Library/Logs"
LABEL="net.intentiondense.pewter-dictate"
PLIST_PATH="$PLIST_DIR/$LABEL.plist"
TOKEN_FILE="$CFG_DIR/dictate-token"
HOMESERVER="${PEWTER_HS:-https://pewter.intentiondense.net}"

mkdir -p "$DEST_DIR" "$CFG_DIR" "$PLIST_DIR" "$LOG_DIR"
chmod 700 "$CFG_DIR"

install -m 0755 "$SRC_DIR/pewter_dictate_paster.py" "$DEST_DIR/pewter_dictate_paster.py"

if command -v swiftc >/dev/null 2>&1; then
  echo "Compiling native macOS HUD/CGEvent paster helper..."
  swiftc -O "$SRC_DIR/mac_paster_helper.swift" -o "$DEST_DIR/pewter-mac-paster-helper"
  chmod 0755 "$DEST_DIR/pewter-mac-paster-helper"
else
  echo "Note: swiftc not found; paster will use pbcopy + osascript fallback."
fi

PYTHON_BIN="$(command -v python3 || echo /usr/bin/python3)"

if [[ ! -s "$TOKEN_FILE" ]]; then
  USER_NAME="${1:-sylvia}"
  echo "Minting dedicated Matrix device token for '$USER_NAME' on $HOMESERVER..."
  "$PYTHON_BIN" "$DEST_DIR/pewter_dictate_paster.py" \
    --homeserver "$HOMESERVER" \
    --token-file "$TOKEN_FILE" \
    --login "$USER_NAME"
fi

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON_BIN</string>
    <string>$DEST_DIR/pewter_dictate_paster.py</string>
    <string>--homeserver</string>
    <string>$HOMESERVER</string>
    <string>--token-file</string>
    <string>$TOKEN_FILE</string>
    <string>--helper-bin</string>
    <string>$DEST_DIR/pewter-mac-paster-helper</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>StandardOutPath</key>
  <string>$LOG_DIR/pewter-dictate.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/pewter-dictate.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
echo "Installed and started $LABEL (log: $LOG_DIR/pewter-dictate.log)."
echo "Note: grant Accessibility access when prompted so macOS allows pasting at the active cursor."
