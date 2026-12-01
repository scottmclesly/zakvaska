#!/bin/bash
# Run a second Zakvaska from this checkout, all the time, for the counter node
# to post to while the installed app is older than the scale endpoint.
#
#   ./install_sandbox_agent.sh            port 8421, data in <repo>/data/counter-node-sandbox
#   ./install_sandbox_agent.sh 8422
#
# It has its own empty notebook and never touches the real one. Needs the
# repo's own .venv (scripts/setup.sh). Starts at login, restarted if it exits.
# Log: ~/Library/Logs/zakvaska-sandbox.log     Remove: ./uninstall_sandbox_agent.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
PORT="${1:-8421}"
DATA="$REPO/data/counter-node-sandbox"
LABEL="io.github.scottmclesly.zakvaska-sandbox"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/zakvaska-sandbox.log"

[ -x "$REPO/.venv/bin/python" ] || { echo "No $REPO/.venv: run scripts/setup.sh first." >&2; exit 1; }
mkdir -p "$DATA" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$REPO/.venv/bin/python</string>
    <string>-m</string><string>uvicorn</string>
    <string>app.main:app</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>$PORT</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>ZAKVASKA_DATA_DIR</key><string>$DATA</string>
    <key>ZAKVASKA_HOST</key><string>127.0.0.1</string>
    <key>ZAKVASKA_PORT</key><string>$PORT</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PLIST

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Sandbox Zakvaska agent installed: http://127.0.0.1:$PORT"
echo "Log: $LOG"
