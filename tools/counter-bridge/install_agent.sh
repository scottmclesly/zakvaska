#!/bin/bash
# Run the bridge in the background for this user, from login on, restarted if
# it ever exits.
#
#   ./install_agent.sh                          post to http://127.0.0.1:8420
#   ./install_agent.sh http://127.0.0.1:8421    post somewhere else
#   ./install_agent.sh --token-from FILE        take the pairing token from FILE
#   ./install_agent.sh --no-token               do not ask for one
#
# Once anything is paired with Zakvaska the bridge needs a token of its own
# (Settings, Counter node, "Pair a bridge"). This asks for it to be pasted,
# or copies it from FILE, and keeps it in ~/.config/zakvaska/bridge-token
# ($ZAKVASKA_BRIDGE_TOKEN_FILE names another place), readable by you alone.
# The token is never an argument to anything: it would show in `ps`.
#
# Safe to run again: it replaces the agent, for example to change the address.
# A token already in place is kept unless a new one is given.
# Log: ~/Library/Logs/zakvaska-bridge.log     Remove: ./uninstall_agent.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
URL="http://127.0.0.1:8420"
TOKEN_FROM=""
ASK=1
while [ $# -gt 0 ]; do
  case "$1" in
    --token-from)
      [ $# -ge 2 ] || { echo "--token-from needs the file the token is in." >&2; exit 2; }
      TOKEN_FROM="$2"; shift 2 ;;
    --no-token) ASK=0; shift ;;
    -*) echo "Unknown option: $1" >&2; exit 2 ;;
    *) URL="$1"; shift ;;
  esac
done

LABEL="io.github.scottmclesly.zakvaska-bridge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/zakvaska-bridge.log"
TOKEN_FILE="${ZAKVASKA_BRIDGE_TOKEN_FILE:-$HOME/.config/zakvaska/bridge-token}"

# The token goes from the paste, or the file, into a shell variable and from
# there into the token file. It is never echoed and never on a command line
# (`printf` and `read` are the shell's own, not programs).
TOKEN=""
if [ -n "$TOKEN_FROM" ]; then
  [ -r "$TOKEN_FROM" ] || { echo "Cannot read $TOKEN_FROM." >&2; exit 1; }
  TOKEN="$(tr -d '[:space:]' < "$TOKEN_FROM")"
  [ -n "$TOKEN" ] || { echo "$TOKEN_FROM is empty." >&2; exit 1; }
elif [ "$ASK" = 1 ] && [ -t 0 ]; then
  if [ -f "$TOKEN_FILE" ]; then
    echo "This bridge has a pairing token already ($TOKEN_FILE)."
    printf 'Paste a new one to replace it, or press Return to keep it: '
  else
    echo "If anything is paired with Zakvaska, this bridge needs pairing too:"
    echo "Settings, Counter node, \"Pair a bridge\" shows a token once."
    printf 'Paste it here (it will not show), or press Return for none: '
  fi
  IFS= read -rs TOKEN || TOKEN=""
  echo
  TOKEN="$(printf '%s' "$TOKEN" | tr -d '[:space:]')"
fi

if [ -n "$TOKEN" ]; then
  case "$TOKEN" in
    *[!A-Za-z0-9_-]*) echo "That is not a pairing token. Nothing was changed." >&2; exit 1 ;;
  esac
  if [ "${#TOKEN}" -lt 16 ] || [ "${#TOKEN}" -gt 64 ]; then
    echo "That is not a pairing token. Nothing was changed." >&2; exit 1
  fi
  (
    umask 077
    mkdir -p "$(dirname "$TOKEN_FILE")"
    rm -f "$TOKEN_FILE"
    printf '%s\n' "$TOKEN" > "$TOKEN_FILE"
  )
  chmod 600 "$TOKEN_FILE"
  echo "Pairing token saved in $TOKEN_FILE, readable by you alone."
fi
unset TOKEN

if [ ! -x "$HERE/.venv/bin/python" ]; then
  python3 -m venv "$HERE/.venv"
fi
"$HERE/.venv/bin/pip" install -q -r "$HERE/requirements.txt"

# The agent is pointed at the token file only when there is one: a file
# that was named and is not there stops the bridge.
TOKEN_ARGS=""
if [ -f "$TOKEN_FILE" ]; then
  chmod 600 "$TOKEN_FILE"
  TOKEN_ARGS="    <string>--token-file</string><string>$TOKEN_FILE</string>"
fi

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
$TOKEN_ARGS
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
if [ -n "$TOKEN_ARGS" ]; then
  echo "Paired with the token in $TOKEN_FILE"
else
  echo "No pairing token. That is fine until something is paired with Zakvaska;"
  echo "then pair this bridge in Settings and run this again."
fi
echo "Log: $LOG"
