import hashlib
import json
import os
import unittest
import zipfile
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from src import mac_sync as mirror, publication as cloud
from src import generate_script as podcast

DAY = date(2026, 12, 24)
NAME = "podcast_2026_12_24.mp3"
DATA = b"x" * 20000
ASSET = dict(id=22, state="uploaded", size=len(DATA), name=NAME,
             digest="sha256:" + hashlib.sha256(DATA).hexdigest())
RELEASE = dict(tag_name="episode-2026-12-24", draft=False, assets=[ASSET])


class Delivery(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=podcast.STATE)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "hosted").write_text("example/test")
        for mod, key, value in ((podcast, "STATE", self.root), (mirror, "STATE", self.root),
                                (mirror, "LIBRARY", self.root)):
            change = patch.object(mod, key, value)
            change.start()
            self.addCleanup(change.stop)

    @patch.dict(os.environ, GITHUB_ACTIONS="true", GITHUB_SHA="example")
    @patch.object(podcast, "now", return_value=datetime(2026, 12, 24, 7))
    @patch.object(cloud, "inspect", return_value=(None, None))
    @patch.object(cloud, "api", side_effect=[{}, RuntimeError("existing ref")])
    def test_no_duplicate_generation(self, api, inspect, now):
        cloud.claim_generation(DAY)
        with self.assertRaises(RuntimeError):
            cloud.claim_generation(DAY)
        self.assertEqual(api.call_args_list[0], api.call_args_list[1])
        self.assertIn("ref=refs/tags/render-2026-12-24", api.call_args.args)
        inspect.return_value = None, RELEASE
        with self.assertRaises(RuntimeError):
            cloud.claim_generation(DAY)
        self.assertEqual(api.call_count, 2)

    @patch.object(mirror, "log")
    @patch("urllib.request.urlopen")
    def test_http_redaction(self, request, log):
        for code, reason in [(401, "authentication"), (403, "permission"), (429, "rate limited"),
                             (503, "server"), (404, "not yet published")]:
            request.side_effect = [HTTPError("SECRET", code, "SECRET", {}, None),
                                   unittest.mock.MagicMock()]
            with self.assertRaises(HTTPError):
                mirror.download("tags/episode-2026-12-25", "SECRET", 100)
            self.assertIn(str(code), str(log.call_args))
            self.assertIn(reason, str(log.call_args))
            self.assertNotIn("SECRET", str(log.call_args_list))
        request.side_effect = HTTPError("SECRET", 404, "SECRET", {}, None)
        with self.assertRaises(HTTPError):
            mirror.download("tags/episode-2026-12-25", "SECRET", 100)
        self.assertIn("access HTTP 404", str(log.call_args))

    @patch.object(mirror, "credential", return_value="test")
    @patch.object(mirror, "download")
    def test_wrong_day_and_corrupt_audio_do_not_replace(self, download, credential):
        dest = self.root / NAME
        dest.write_bytes(b"previous")
        download.return_value = json.dumps(dict(RELEASE, tag_name="episode-2026-12-23"))
        with self.assertRaises(ValueError):
            mirror.sync(DAY)
        download.side_effect = [json.dumps(RELEASE), b"z" * len(DATA)]
        with self.assertRaises(ValueError):
            mirror.sync(DAY)
        self.assertEqual(dest.read_bytes(), b"previous")

    @patch.object(mirror, "now", return_value=datetime(2026, 12, 24, 6, 15))
    @patch.object(mirror, "sync", side_effect=TimeoutError)
    def test_mirror_bounded(self, sync, now):
        with patch.object(mirror, "MAX_TRIES", 1):
            self.assertEqual(mirror.main(), 1)
            now.return_value = datetime(2026, 12, 24, 12, 15)
            mirror.main()
            sync.assert_called_once()

    @patch.object(cloud, "inspect", return_value=(None, None))
    @patch.object(cloud, "gh")
    @patch.object(cloud, "api")
    @patch.object(cloud, "decode")
    def test_recover_archive_after_failed_publication(self, decode, api, gh, inspect):
        bundle = BytesIO()
        with zipfile.ZipFile(bundle, "w") as z:
            z.writestr(NAME, DATA)
        gh.return_value = bundle.getvalue()
        api.side_effect = [{"artifacts": [dict(id=1, expired=False,
            digest="sha256:" + hashlib.sha256(gh.return_value).hexdigest(),
            workflow_run=dict(head_branch="main", id=123))]},
            {"path": ".github/workflows/daily.yml", "event": "schedule"}]
        output = self.root / "output"
        with patch.dict(os.environ, GITHUB_OUTPUT=str(output)):
            cloud.plan(DAY, True)
        self.assertIn("needed=false", output.read_text())
        self.assertEqual((self.root / NAME).read_bytes(), DATA)
        decode.assert_called_once()

    @patch.object(cloud, "inspect", return_value=(None, dict(RELEASE, draft=True)))
    @patch.object(cloud, "gh")
    @patch.object(cloud, "decode")
    def test_resume_uploaded_draft(self, decode, gh, inspect):
        gh.return_value = DATA
        cloud.publish_once(DAY)
        self.assertEqual(gh.call_count, 2)
        self.assertEqual(gh.call_args.args[:2], ("release", "edit"))
        decode.assert_called_once()

    @patch.object(cloud, "api", return_value=RELEASE)
    @patch.object(cloud, "gh", return_value=b"broken")
    def test_never_mark_bad_download_ready(self, gh, api):
        with self.assertRaises(ValueError):
            cloud.verify(DAY)
        api.assert_called_once()

    @patch.object(cloud.time, "sleep")
    def test_bounded_publish(self, sleep):
        job = unittest.mock.Mock(side_effect=TimeoutError, __name__="publish")
        with self.assertRaises(RuntimeError):
            cloud.retry(job, DAY)
        self.assertEqual(job.call_count, 3)
