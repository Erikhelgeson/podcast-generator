"""Build a single dated episode in a private, ephemeral workspace."""

import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import generate_script as podcast, publication
from .audio_turns import parse_turns
from .episode import SCRIPT_MODEL
from .realtime_audio import MODEL
from .newsletters import session


def release_plan():
    publication.plan(podcast.now().date(), os.environ.get("PUBLISH") == "true")


def build(day, start):
    """Each retry reuses the draft, completed segments and any validated MP3."""
    podcast.STATE.mkdir(mode=0o700, exist_ok=True)
    script, mp3 = podcast.files(day)
    ledger = podcast.STATE / "history.json"
    state = json.loads(ledger.read_text()) if ledger.exists() else {
        "start": start.isoformat(), "processed": [], "pending": [],
    }
    if state.get("draft", {}).get("day") != day.isoformat() or not script.is_file():
        if mp3.exists():
            raise RuntimeError("Audio exists without a matching draft")
        podcast.prepare(day, False, state, before_draft=publication.claim_generation)
    if not podcast.playable(mp3):
        cost = podcast.render_audio(parse_turns(script.read_text()), mp3, recover=True)
        if not podcast.playable(mp3):
            raise RuntimeError("Audio validation failed")
        print(f"Validated {day} MP3. Estimated audio cost USD {cost:.4f}", flush=True)
    return script, mp3


def build_with_retries(day, start=None):
    os.umask(0o077)
    if start is None:
        start = day - timedelta(days=1)
    for delay in (0, 30, 90):
        if delay:
            time.sleep(delay)
        try:
            return build(day, start)
        except Exception as error:
            # API exceptions can include credentials or newsletter contents.
            print(f"Episode build failed ({type(error).__name__})", flush=True)
    raise RuntimeError("Episode build retries exhausted")


def smoke_test():
    if os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Run the offline test without credentials")
    with TemporaryDirectory(dir=podcast.ROOT) as folder:
        path = Path(folder) / "sample.mp3"
        sample = "ALEX: Good morning and welcome to the podcast.\nTAYLOR: This is an audio check."
        podcast.render_audio(parse_turns(sample), path, recover=True)
        if not podcast.playable(path):
            raise RuntimeError("Offline MP3 validation failed")
        print("Both offline voices and MP3 validation passed.")


def preflight():
    with session():
        print("Read-only Gmail login passed.")
    client = podcast.OpenAI(timeout=20, max_retries=1)
    for model in (SCRIPT_MODEL, MODEL):
        if client.models.retrieve(model).id != model:
            raise RuntimeError("Unexpected model ID")
        print(f"Model access confirmed: {model}")


if __name__ == "__main__":
    try:
        mode = sys.argv[1] if len(sys.argv) > 1 else "test"
        if mode == "plan":
            release_plan()
        elif mode in ("publish", "verify"):
            day = date.fromisoformat(sys.argv[2])
            podcast.STATE.mkdir(mode=0o700, exist_ok=True)
            publication.retry(publication.verify if mode == "verify" else publication.publish_once, day)
        elif mode == "preflight":
            preflight()
        elif mode == "build":
            build_with_retries(date.fromisoformat(sys.argv[2]), date.fromisoformat(sys.argv[3]))
        elif mode == "test":
            smoke_test()
        else:
            raise ValueError("Unknown operation")
    except Exception as error:
        print(f"Hosted step failed ({type(error).__name__}).")
        raise SystemExit(1) from None
