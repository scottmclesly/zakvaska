#!/bin/bash
# Stop the sandbox Zakvaska agent and remove it. Its data folder is left alone.
set -euo pipefail

LABEL="io.github.scottmclesly.zakvaska-sandbox"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Sandbox Zakvaska agent removed."
