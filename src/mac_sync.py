"""Read-only, bounded mirror of the dated private podcast release."""
import fcntl
import hashlib
import json
import os
import re
import ssl
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

import certifi

from src.generate_script import STATE, files, playable, LIBRARY, now, log, save

def repository():
    name = (STATE / "hosted").read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", name):
        raise ValueError("Expected owner/repository in .podcast/hosted")
    return name

# Up to 19 checks before 09:00 Eastern, then hourly into the evening.
MAX_TRIES = 32


def credential():
    scoped = STATE.parent / ".secrets" / "playback"
    if scoped.is_file():
        return scoped.read_text().strip()
    login = subprocess.run(
        ["/usr/bin/git", "-c", "credential.helper=osxkeychain", "credential", "fill"],
        input=f"protocol=https\nhost=github.com\nusername={repository().split('/')[0]}\n\n",
        text=True, capture_output=True, timeout=20, check=True, cwd=STATE,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/usr/bin/false"})
    return next(line.partition("=")[2] for line in login.stdout.splitlines()
                if line.startswith("password="))


def download(endpoint, token, limit, media="application/vnd.github+json"):
    stage = ("access" if endpoint.startswith("?") else
             "asset" if endpoint.startswith("assets/") else "release")
    api = f"https://api.github.com/repos/{repository()}/releases"
    req = urllib.request.Request(api + ("" if stage == "access" else "/") + endpoint,
                                 headers={"Accept": media})
    req.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=60,
                                    context=ssl.create_default_context(cafile=certifi.where())) as response:
            data = response.read(limit + 1)
            log(f"mirror {stage} HTTP {response.status}")
            return data
    except urllib.error.HTTPError as error:
        code = error.code
        reason = {401: "authentication", 403: "permission or throttling",
                  404: "missing or inaccessible", 429: "rate limited"}.get(
                      code, "server" if code >= 500 else "request")
        if code == 403 and error.headers.get("X-RateLimit-Remaining") == "0":
            reason = "rate limited"
        if code == 404 and stage == "release":
            # A private repository also returns 404 when the token lacks access.
            log("mirror release HTTP 404, checking access")
            download("?per_page=1", token, 65536)
            reason = "not yet published"
        log(f"mirror {stage} HTTP {code} ({reason})")
        raise


def sync(day, transition=False):
    _, destination = files(day, LIBRARY)
    if destination.is_symlink():
        raise ValueError("Unexpected link")
    token = credential()
    release = json.loads(download(f"tags/episode-{day}", token, 1024 * 1024))
    if release["tag_name"] != f"episode-{day}" or release["draft"]:
        raise ValueError("Wrong episode")
    asset, = [a for a in release["assets"] if a["name"] == destination.name
              and a["state"] == "uploaded"]
    size = asset["size"]
    if not 16000 <= size <= 128 * 1024 * 1024:
        raise ValueError("Invalid size")

    def matches(data):
        return len(data) == size and "sha256:" + hashlib.sha256(data).hexdigest() == asset["digest"]

    if (destination.is_file() and destination.stat().st_size == size
            and matches(destination.read_bytes()) and playable(destination)):
        return size
    data = download(f"assets/{int(asset['id'])}", token, size, "application/octet-stream")
    if not matches(data):
        raise ValueError("Integrity failure")
    with TemporaryDirectory(dir=STATE) as tmp:
        source = Path(tmp) / destination.name
        source.write_bytes(data)
        if not playable(source):
            raise ValueError("Audio did not decode")
        if destination.exists():
            if destination.is_symlink() or not destination.is_file():
                raise ValueError("Unexpected destination")
            # Preserve a conflicting copy locally before any repair.
            with (STATE / (destination.name + ".original")).open("xb") as backup:
                backup.write(destination.read_bytes())
        source.replace(destination)
        if not playable(destination):
            raise RuntimeError("Delivery failed")
    return size


def main():
    os.umask(0o077)
    current = now()
    day = current.date()
    if (current.hour, current.minute) < (5, 55):
        return 0
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        path = STATE / "mirror.json"
        state = json.loads(path.read_text()) if path.exists() else {}
        if state.get("day") != str(day):
            state = {"day": str(day), "tries": 0}
        dest = files(day, LIBRARY)[1]
        if (state.get("size") and dest.is_file() and dest.stat().st_size == state["size"]
                and dest.stat().st_mtime_ns == state["mtime"]):
            return 0
        if state["tries"] >= MAX_TRIES or current.timestamp() < state.get("next", 0):
            return 0
        state["tries"] += 1
        delay = 10 if current.hour < 9 else 60
        state["next"] = current.timestamp() + delay * 60
        save(path, json.dumps(state))
        try:
            size = sync(day)
            state.update(size=size, mtime=dest.stat().st_mtime_ns)
            save(path, json.dumps(state))
            log(f"mirror {day} SHA-256 verified in iCloud folder ({size} bytes)")
            return 0
        except Exception as error:
            log(f"mirror {day} attempt {state['tries']}/{MAX_TRIES} failed ({type(error).__name__})")
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
