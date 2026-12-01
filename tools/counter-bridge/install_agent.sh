#!/bin/bash
# Run the bridge in the background for this user, from login on, restarted if
# it ever exits.
#
#   ./install_agent.sh                          post to http://127.0.0.1:8420
#   ./install_agent.sh http://127.0.0.1:8421    post somewhere else
#
# Safe to run again: it replaces the agent, for example to change the address.
# Log: ~/Library/Logs/zakvaska-bridge.log     Remove: ./uninstall_agent.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
URL="${1:-http://127.0.0.1:8420}"
LABEL="io.github.scottmclesly.zakvaska-bridge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/zakvaska-bridge.log"

if [ ! -x "$HERE/.venv/bin/python" ]; then
  python3 -m venv "$HERE/.venv"
fi
"$HERE/.venv/bin/pip" install -q -r "$HERE/requirements.txt"

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$HERE/.venv/bin/python</string>
    <string>-u</string>
    <string>$HERE/bridge.py</string>
    <string>--url</string><string>$URL</string>
    <string>--verbose</string>
  </array>
  <key>WorkingDirectory</key><string>$HERE</string>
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
echo "Bridge agent installed, posting to $URL"
echo "Log: $LOG"
