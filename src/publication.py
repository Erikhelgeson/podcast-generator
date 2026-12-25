"""Private GitHub release operations. Never log API bodies, headers or URLs."""
import array
import hashlib
import json
import os
import subprocess
import time
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path

from . import generate_script as podcast


def gh(*args, timeout=90):
    return subprocess.run(["gh", *args], capture_output=True, check=True,
                          timeout=timeout).stdout


def api(path, *args):
    return json.loads(gh("api", "repos/{owner}/{repo}/" + path, *args))


def claim_generation(day):
    """Create once, immediately before paid work. Never overwrite an existing claim."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    if day != podcast.now().date():
        raise RuntimeError("Refusing to start a stale episode")
    _, release = inspect(day)
    if release is not None:
        raise RuntimeError("Release appeared during preparation")
    # GitHub rejects an existing ref atomically, even on manual reruns.
    api("git/refs", "-f", f"ref=refs/tags/render-{day}",
        "-f", "sha=" + os.environ["GITHUB_SHA"])
    print(f"Reserved one render for {day}.", flush=True)


def asset_for(release, day):
    name = podcast.files(day)[1].name
    matches = [a for a in release["assets"] if a["name"] == name and
               a["state"] == "uploaded" and 16000 < a["size"] <= 128 * 1024**2]
    if len(matches) == 1 and len(release["assets"]) == 1:
        return matches[0]


def inspect(day):
    releases = api("releases?per_page=50")
    start = None
    current = None
    for item in releases:
        tag = item["tag_name"]
        if not tag.startswith("episode-"):
            continue
        stamp = date.fromisoformat(tag[8:])
        if stamp == day:
            if current is not None:
                raise RuntimeError("Conflicting releases")
            current = item
        if stamp < day and not item["draft"] and asset_for(item, stamp):
            start = max(start or stamp, stamp)
    return start, current


def decode(path):
    if not podcast.playable(path):
        raise ValueError("Invalid MP3")
    pcm = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                          "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         check=True, capture_output=True, timeout=90).stdout
    peak = max(array.array("h", pcm), default=0)
    print(f"Decoded {len(pcm)/32000:.1f} seconds, peak {peak}", flush=True)
    if len(pcm) < 60 * 32000 or peak <= 128:
        raise ValueError("Short or silent episode")


def restore(day):
    """Recover only the exact finished file from a trusted workflow on main."""
    path = podcast.files(day)[1]
    results = api(f"actions/artifacts?name=audio-{day}&per_page=10")
    for item in results["artifacts"]:
        run = item["workflow_run"]
        if item["expired"] or run["head_branch"] != "main":
            continue
        details = api(f"actions/runs/{int(run['id'])}")
        if (details["path"] != ".github/workflows/daily.yml" or
                details["event"] not in ("push", "schedule", "workflow_dispatch")):
            continue
        archive = gh("api", "repos/{owner}/{repo}/actions/artifacts/%d/zip" % item["id"])
        if "sha256:" + hashlib.sha256(archive).hexdigest() != item["digest"]:
            raise ValueError("Archive digest mismatch")
        with zipfile.ZipFile(BytesIO(archive)) as bundle:
            if bundle.namelist() != [path.name] or bundle.getinfo(path.name).file_size > 128 * 1024**2:
                raise ValueError("Unexpected archive contents")
            path.write_bytes(bundle.read(path.name))
        decode(path)
        print("Recovered validated MP3 without generation.")
        return True
    return False


def plan(day, publish):
    from datetime import timedelta
    start, release = inspect(day)
    needed = release is None or not asset_for(release, day)
    if release and needed and (not release["draft"] or release["assets"]):
        raise RuntimeError("Conflicting or incomplete release. Refusing paid rebuild.")
    podcast.STATE.mkdir(mode=0o700, exist_ok=True)
    if publish and needed:
        if restore(day):
            needed = False
        elif release:
            raise RuntimeError("Unfinished publication, no safe backup. Refusing paid rebuild.")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"day={day}", file=output)
        print(f"start={start or day - timedelta(days=1)}", file=output)
        print(f"needed={'true' if needed else 'false'}", file=output)
        print(f"present={'true' if release and not release['draft'] else 'false'}", file=output)
    print("New build needed." if needed else "Reusing existing episode.")


def publish_once(day):
    tag = f"episode-{day}"
    path = podcast.files(day)[1]
    _, release = inspect(day)
    if release is None:
        decode(path)
        gh("release", "create", tag, "--draft", "--target", os.environ["GITHUB_SHA"],
           "--title", f"Daily Podcast {day}", "--notes", "Daily episode")
        _, release = inspect(day)
    if release["draft"] and not release["assets"]:
        gh("release", "upload", tag, str(path))
        _, release = inspect(day)
    asset = asset_for(release, day)
    if not asset or not asset.get("digest"):
        raise ValueError("Missing or invalid asset")
    if release["draft"]:
        # Validate any recovered draft before exposing it to the phone.
        verify_asset(asset, path)
        gh("release", "edit", tag, "--draft=false", "--latest")
    print(f"Published {tag} privately.")


def verify_asset(asset, path):
    data = gh("api", "repos/{owner}/{repo}/releases/assets/%d" % asset["id"],
              "-H", "Accept: application/octet-stream")
    if len(data) != asset["size"] or "sha256:" + hashlib.sha256(data).hexdigest() != asset["digest"]:
        raise ValueError("Private download integrity failure")
    if path.exists() and path.read_bytes() != data:
        raise ValueError("Unexpected remote file")
    path.write_bytes(data)
    decode(path)


def verify(day):
    release = api(f"releases/tags/episode-{day}")
    asset = asset_for(release, day)
    if release["tag_name"] != f"episode-{day}" or release["draft"] or not asset:
        raise ValueError("Wrong release")
    verify_asset(asset, podcast.files(day)[1])
    print(f"Verified private download, SHA-256 and full decode for {day}.", flush=True)
    # A lightweight ref lets the external watchdog check without downloading audio.
    ref = f"refs/tags/ready-{day}"
    if not api(f"git/matching-refs/tags/ready-{day}"):
        api("git/refs", "-f", "ref=" + ref, "-f", "sha=" + os.environ["GITHUB_SHA"])


def retry(step, day):
    for delay in (0, 10, 30):
        time.sleep(delay)
        try:
            return step(day)
        except Exception as error:
            print(f"{step.__name__} failed ({type(error).__name__})", flush=True)
    raise RuntimeError("Release retries exhausted")
