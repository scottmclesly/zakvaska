#!/bin/bash
# Stop the bridge agent and remove it. The log and the venv are left alone,
# and so is the pairing token, so installing again needs no new pairing.
#
#   ./uninstall_agent.sh                  remove the agent
#   ./uninstall_agent.sh --forget-token   and delete the token file too
#
# Deleting the token here does not unpair the bridge: do that in Settings.
set -euo pipefail

FORGET=0
case "${1:-}" in
  "") ;;
  --forget-token) FORGET=1 ;;
  *) echo "Unknown option: $1" >&2; exit 2 ;;
esac

LABEL="io.github.scottmclesly.zakvaska-bridge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
TOKEN_FILE="${ZAKVASKA_BRIDGE_TOKEN_FILE:-$HOME/.config/zakvaska/bridge-token}"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "Bridge agent removed."
if [ "$FORGET" = 1 ]; then
  rm -f "$TOKEN_FILE"
  echo "Pairing token deleted. Unpair the bridge in Zakvaska's Settings as well."
elif [ -f "$TOKEN_FILE" ]; then
  echo "Its pairing token is still in $TOKEN_FILE (--forget-token deletes it)."
fi
