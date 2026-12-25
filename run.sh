#!/bin/bash
set -eu
umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$SCRIPT_DIR/.podcast/hosted" ] && [ "$#" -eq 0 ]; then
    cd "$SCRIPT_DIR"
    exec /usr/bin/python3 -Bu -m src.mac_sync
fi
export GMAIL_USER=erikrhelgeson@gmail.com
if [ -s "$SCRIPT_DIR/.secrets/gmail" ]; then
    export GMAIL_APP_PASSWORD="$(cat "$SCRIPT_DIR/.secrets/gmail")"
fi
if [ -s "$SCRIPT_DIR/.secrets/openai" ]; then
    export OPENAI_API_KEY="$(cat "$SCRIPT_DIR/.secrets/openai")"
elif [ -f "$SCRIPT_DIR/.env" ]; then
    set -a
    source "$SCRIPT_DIR/.env"
    set +a
fi

# The scheduler holds an idle-sleep assertion only during active work.
exec /usr/bin/python3 -Bu "$SCRIPT_DIR/src/generate_script.py" "$@"
