#!/bin/bash

# 1. Credentials for background launchd execution
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export GMAIL_USER=erikrhelgeson@gmail.com
if [ ! -s "$SCRIPT_DIR/.secrets/gmail" ]; then
    echo "Set up Gmail with scripts/setup-gmail.command before running the podcast." >&2
    exit 1
fi
GMAIL_APP_PASSWORD="$(cat "$SCRIPT_DIR/.secrets/gmail")" || exit 1
export GMAIL_APP_PASSWORD
if [ -s "$SCRIPT_DIR/.secrets/openai" ]; then
    OPENAI_API_KEY="$(cat "$SCRIPT_DIR/.secrets/openai")" || exit 1
    export OPENAI_API_KEY
elif [ -f "$SCRIPT_DIR/.env" ]; then
    source "$SCRIPT_DIR/.env"
fi

# Wait 10 seconds for Wi-Fi reconnection if woken from sleep
sleep 10

# 2. 3-Day Cleanup: Delete MP3s and prompt scripts older than 3 days
PODCAST_OUT="$HOME/Documents/Personal/Daily podcasts"
[ ! -d "$PODCAST_OUT" ] && PODCAST_OUT="$HOME/Documents/personal/Daily podcasts"

if [ -d "$PODCAST_OUT" ]; then
    find "$PODCAST_OUT" -type f -name "*.mp3" -mtime +3 -delete
    find "$PODCAST_OUT" -type f -name "podcast_script_*.txt" -mtime +3 -delete
fi

# 3. Execute generator script from project directory
/usr/bin/caffeinate -u -t 600 /usr/bin/python3 "$SCRIPT_DIR/src/generate_script.py" >> "$SCRIPT_DIR/podcast.log" 2>&1