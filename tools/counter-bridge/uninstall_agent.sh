#!/bin/bash
# Stop the bridge agent and remove it. The log and the venv are left alone.
set -euo pipefail

LABEL="io.github.scottmclesly.zakvaska-bridge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "Bridge agent removed."
