#!/bin/bash
set -eu
umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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

# launchd already directs both streams to podcast.log. Keep the Mac awake
# through the run, including a retry after a network outage.
exec /usr/bin/caffeinate -i /usr/bin/python3 -Bu "$SCRIPT_DIR/src/generate_script.py" "$@"
