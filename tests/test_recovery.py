import imaplib
import json
import os
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from src import generate_script as podcast
from src import hosted
from src import newsletters as inbox

DAY = date(2026, 12, 20)
NEXT = DAY + timedelta(days=1)
EOF = imaplib.IMAP4.abort("socket EOF")


def mailbox(*responses, validity=b"123"):
    mail = Mock()
    mail.select.return_value = ("OK", [b"3"])
    mail.response.return_value = ("UIDVALIDITY", [validity])
    mail.uid.side_effect = responses
    return mail


def message(key, when="20-Dec-2026 12:02:00 +0000", domain="interactive.wsj.com", body="Article"):
    raw = (f"From: news@{domain}\r\nList-ID: bulletin\r\nSubject: Story\r\n\r\n{body}").encode()
    header = f'1 (X-GM-MSGID {key} INTERNALDATE "{when}" BODY[] {{{len(raw)}}}'
    return "OK", [(header.encode(), raw), b")"]


@patch.dict(os.environ, GMAIL_USER="example", GMAIL_APP_PASSWORD="offline")
class InboxTests(unittest.TestCase):
    def setUp(self):
        for target in ("imaplib.IMAP4_SSL", "time.sleep"):
            mock = patch(target)
            self.addCleanup(mock.stop)
            setattr(self, target.split(".")[-1], mock.start())

    def test_eastern_midnight_read_flags_and_seen_ids(self):
        mail = mailbox(("OK", [b"1 2 3 4 5 6"]),
                       message(1, "20-Dec-2026 04:59:59 +0000"),
                       message(2, "20-Dec-2026 05:00:00 +0000"),
                       message(3, "21-Dec-2026 04:59:59 +0000"),
                       message(4, "21-Dec-2026 05:00:00 +0000"),
                       message(5, domain="accounts.google.com"), message(6))
        self.IMAP4_SSL.return_value = mail
        articles, flags, partial = inbox.collect(DAY, NEXT, {"6"})
        self.assertEqual(list(articles), ["2", "3"])
        self.assertFalse(partial)
        self.assertEqual(flags["uids"], ["2", "3"])
        mail.select.assert_called_once_with("INBOX", readonly=True)
        self.assertNotIn("UNSEEN", str(mail.uid.call_args_list))
        self.assertNotIn("STORE", str(mail.uid.call_args_list))

    def test_dst_short_day(self):
        self.IMAP4_SSL.return_value = mailbox(("OK", [b"1 2"]),
            message(1, "09-Mar-2026 03:59:59 +0000"), message(2, "09-Mar-2026 04:00:00 +0000"))
        articles, _, _ = inbox.collect(date(2026, 3, 8), date(2026, 3, 9), set())
        self.assertEqual(list(articles), ["1"])

    def test_eof_reconnect_and_dedup(self):
        first = mailbox(("OK", [b"10 10 20 30"]), message(1), message(2), EOF)
        first.logout.side_effect = EOFError()
        second = mailbox(message(3))
        self.IMAP4_SSL.side_effect = [first, second]
        articles, flags, partial = inbox.collect(DAY, NEXT, set())
        self.assertEqual(list(articles), ["1", "2", "3"])
        self.assertIn("the Wall Street Journal", articles["1"])
        self.assertFalse(partial)
        self.assertEqual(flags["uids"], ["10", "20", "30"])
        self.assertEqual(second.uid.call_args.args[1], b"30")
        first.shutdown.assert_called_once()

    def test_partial_exhaustion(self):
        partial = ("OK", [(b"2 (BODY[] {500}", b"truncated")])
        self.IMAP4_SSL.side_effect = [mailbox(("OK", [b"1 2"]), message(1), partial),
                                      mailbox(EOF), mailbox(EOF)]
        articles, flags, incomplete = inbox.collect(DAY, NEXT, set())
        self.assertEqual(list(articles), ["1"])
        self.assertEqual(flags["uids"], ["1"])
        self.assertTrue(incomplete)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])

    def test_changed_mailbox_stops_uid_reuse(self):
        second = mailbox(validity=b"456")
        self.IMAP4_SSL.side_effect = [mailbox(("OK", [b"1 2"]), message(1), EOF), second]
        with self.assertRaises(RuntimeError):
            inbox.collect(DAY, NEXT, set())
        second.uid.assert_not_called()

    def test_truncated_or_empty_is_not_an_empty_day(self):
        raw = (b"From: editor@npr.org\r\nList-ID: newsletter\r\n"
               b"Content-Type: multipart/alternative; boundary=part\r\n\r\n"
               b"--part\r\nContent-Type: text/html\r\n\r\n<p>Partial story")
        with self.assertRaises(ValueError):
            inbox._parse_newsletter(raw)
        self.IMAP4_SSL.return_value = mailbox(("OK", [b"1"]), message(1, body=""))
        with self.assertRaises(RuntimeError):
            inbox.collect(DAY, NEXT, set())

    def test_authentication_failure(self):
        mail = mailbox()
        mail.login.side_effect = imaplib.IMAP4.error("authentication failed")
        self.IMAP4_SSL.return_value = mail
        with self.assertRaises(imaplib.IMAP4.error):
            inbox.collect(DAY, NEXT, set())
        self.sleep.assert_not_called()
        mail.logout.assert_called_once()

    def test_store_checks_mailbox(self):
        changed = mailbox(validity=b"456")
        current = mailbox(("OK", [None]))
        self.IMAP4_SSL.side_effect = [changed, current]
        batch = {"uids": ["12", "13"], "validity": "123"}
        with self.assertRaises(RuntimeError):
            inbox.mark_read(batch)
        changed.uid.assert_not_called()
        inbox.mark_read(batch)
        current.uid.assert_called_once_with("STORE", "12,13", "+FLAGS.SILENT", r"(\Seen)")


class RunTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=podcast.ROOT)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        library = root / "Daily podcasts"
        library.mkdir()
        for key, path in (("STATE", root), ("LIBRARY", library)):
            change = patch.object(podcast, key, path)
            change.start()
            self.addCleanup(change.stop)
        for name in ("OpenAI", "fetch_sports_news", "current_leader", "draft_episode",
                     "render_episode", "collect", "render_audio", "playable", "mark_read", "notify"):
            change = patch.object(podcast, name)
            self.addCleanup(change.stop)
            setattr(self, name, change.start())
        self.collect.return_value = ({"a": "A", "b": "B", "c": "C"}, {"uids": ["1", "2", "3"]}, False)
        self.render_episode.return_value = "[Story]\nALEX: Lead."
        self.playable.side_effect = lambda path: path.is_file() and path.read_bytes() == b"valid"
        self.render_audio.side_effect = lambda turns, path, *, recover: path.write_bytes(b"valid")

    def test_transition_and_successful_repeat(self):
        podcast.run(DAY, True)
        podcast.run(DAY)
        self.render_audio.assert_called_once()
        self.mark_read.assert_called_once()
        self.collect.return_value = ({"d": "Later"}, {"uids": ["4"]}, False)
        podcast.run(NEXT)
        self.collect.assert_called_with(DAY, NEXT, {"a", "b", "c"})
        self.assertEqual(self.render_episode.call_args.kwargs["period"], "yesterday, Sunday, December 20")

    @patch("os.umask")
    @patch("time.sleep")
    def test_hosted_build_reuses_draft_and_skips_local_publication(self, sleep, umask):
        render = self.render_audio.side_effect
        self.render_audio.side_effect = [TimeoutError(), None]
        with patch.object(podcast, "publish") as publish:
            def recover(delay):
                self.render_audio.side_effect = render
            sleep.side_effect = recover
            script, audio = hosted.build_with_retries(NEXT)
            self.assertTrue(script.exists())
            self.assertTrue(audio.exists())
            self.assertEqual(hosted.build(NEXT, DAY), (script, audio))
            self.draft_episode.assert_called_once()
            self.assertEqual(self.render_audio.call_count, 2)
            self.collect.assert_called_once_with(DAY, NEXT, set())
            self.mark_read.assert_not_called()
            publish.assert_not_called()

    @patch.object(podcast, "now", return_value=datetime(2026, 12, 21, 7, 31, tzinfo=inbox.EASTERN))
    @patch("subprocess.run")
    def test_hosted_schedule_skips_published_episode_and_recovers_missed_days(self, run, now):
        output = podcast.STATE / "output"
        release = {"draft": False, "tag_name": "episode-2026-12-21",
                   "assets": [{"name": "podcast_2026_12_21.mp3", "size": 8000000, "state": "uploaded"}]}
        with patch.dict(os.environ, GITHUB_OUTPUT=str(output)):
            run.return_value.stdout = json.dumps([release]).encode()
            hosted.release_plan()
            self.assertIn("needed=false", output.read_text())
            release["tag_name"] = "episode-2026-12-18"
            release["assets"][0]["name"] = "podcast_2026_12_18.mp3"
            run.return_value.stdout = json.dumps([release]).encode()
            hosted.release_plan()
            self.assertIn("start=2026-12-18\nneeded=true", output.read_text())

    def test_failed_audio_resumes_saved_script_before_marking(self):
        self.render_audio.side_effect = lambda turns, path, *, recover: path.write_bytes(b"bad")
        with self.assertRaises(RuntimeError):
            podcast.run(NEXT)
        self.mark_read.assert_not_called()
        self.render_audio.side_effect = lambda turns, path, *, recover: path.write_bytes(b"valid")
        podcast.run(NEXT)
        self.draft_episode.assert_called_once()
        self.mark_read.assert_called_once()

    def test_store_retry_never_renders_twice(self):
        self.mark_read.side_effect = [EOF, None]
        with self.assertRaises(imaplib.IMAP4.abort):
            podcast.run(NEXT)
        podcast.run(NEXT)
        self.assertEqual(self.mark_read.call_count, 2)
        self.render_audio.assert_called_once()

    def test_failed_days_are_recovered(self):
        self.collect.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            podcast.run(NEXT)
        self.collect.side_effect = None
        podcast.run(NEXT + timedelta(days=2))
        self.collect.assert_called_with(DAY, NEXT + timedelta(days=2), set())

    def test_empty_day_generates_fallback(self):
        self.collect.return_value = ({}, {"uids": []}, False)
        podcast.run(NEXT)
        self.assertEqual(self.render_episode.call_args.args[1], 0)
        self.render_audio.assert_called_once()
        self.mark_read.assert_not_called()

    @patch.object(podcast, "now", return_value=datetime(2026, 12, 21, 8, tzinfo=inbox.EASTERN))
    def test_partial_recovery_keeps_cursor(self, now):
        self.collect.return_value = ({"1": "first"}, {"uids": ["1"]}, True)
        podcast.run(NEXT)
        state = json.loads((podcast.STATE / "history.json").read_text())
        self.assertEqual(state["start"], DAY.isoformat())
        self.assertEqual(state["processed"], ["1"])

    @patch.object(podcast, "keep_awake")
    @patch.object(podcast, "wait_for_retry")
    @patch.object(podcast, "now")
    def test_retries_continue_past_eight_with_one_alert(self, now, wait, awake):
        now.return_value = datetime(2026, 12, 20, 5, 55, tzinfo=inbox.EASTERN)
        def advance(day, target):
            now.return_value = target
            return target.hour < 9
        wait.side_effect = advance
        self.collect.side_effect = TimeoutError()
        self.assertEqual(podcast.scheduled(DAY), 1)
        self.assertEqual(self.collect.call_count, 7)
        self.assertEqual(awake.call_count, 7)
        self.notify.assert_called_once()
        self.render_audio.assert_not_called()

    @patch.object(podcast, "keep_awake")
    @patch("time.sleep")
    @patch.object(podcast, "now")
    def test_resume_on_late_wake(self, now, sleep, awake):
        now.return_value = datetime(2026, 12, 20, 8, 1, tzinfo=inbox.EASTERN)
        def wake(seconds):
            now.return_value += timedelta(minutes=10)
        sleep.side_effect = wake
        self.collect.side_effect = [TimeoutError(), self.collect.return_value]
        self.assertEqual(podcast.scheduled(DAY), 0)
        sleep.assert_called_once_with(15)
        self.assertTrue(self.render_audio.call_args.kwargs["recover"])
        self.assertEqual(self.collect.call_count, 2)

    @patch("time.sleep")
    @patch.object(podcast, "now")
    def test_no_stale_retry_next_day(self, now, sleep):
        start = datetime(2026, 12, 20, 23, 55, tzinfo=inbox.EASTERN)
        now.side_effect = [start, start + timedelta(hours=1)]
        self.assertFalse(podcast.wait_for_retry(DAY, start + timedelta(minutes=30)))

    @patch("sys.argv", ["generate_script.py"])
    @patch("os.umask")
    @patch.object(podcast, "scheduled", side_effect=[1, 0])
    @patch.object(podcast, "now")
    def test_wake_after_next_scheduled_launch(self, now, scheduled, umask):
        start = datetime(2026, 12, 20, 23, 55, tzinfo=inbox.EASTERN)
        now.side_effect = [start, start + timedelta(hours=8)]
        self.assertEqual(podcast.main(), 0)
        self.assertEqual(scheduled.call_args_list, [call(DAY, False), call(NEXT)])

    def test_three_completed_pairs_across_gaps_months_and_repeats(self):
        unrelated = podcast.LIBRARY / "music.mp3"
        unrelated.touch()
        days = []
        for offset in (0, 1, 2, 3, 21, 60, 61):
            day = DAY + timedelta(days=offset)
            days.append(day)
            podcast.run(day)
            podcast.run(day)
            expected = {p for d in days[-3:] for p in podcast.files(d, podcast.LIBRARY)}
            self.assertEqual(set(podcast.LIBRARY.iterdir()), expected | {unrelated})
            self.assertFalse(any(podcast.STATE.glob("podcast_*")))
        self.assertEqual(self.render_audio.call_count, len(days))

    def test_publication_failure_keeps_three_pairs_and_retries_without_rendering(self):
        for offset in range(3):
            podcast.run(DAY + timedelta(days=offset))
        before = set(podcast.LIBRARY.iterdir())
        day = DAY + timedelta(days=3)
        with patch.object(Path, "rename", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                podcast.run(day)
        self.assertEqual(set(podcast.LIBRARY.iterdir()), before)
        self.assertTrue(all(p.exists() for p in podcast.files(day)))
        podcast.run(day)
        self.assertEqual(self.render_audio.call_count, 4)
        self.assertEqual(len(list(podcast.LIBRARY.iterdir())), 6)
        self.assertTrue(all(p.exists() for p in podcast.files(day, podcast.LIBRARY)))

    def test_restore_missing_audio_from_published_script(self):
        podcast.run(DAY)
        audio = podcast.files(DAY, podcast.LIBRARY)[1]
        audio.unlink()
        podcast.run(DAY)
        self.assertTrue(self.playable(audio))
        self.draft_episode.assert_called_once()
        self.assertEqual(self.render_audio.call_count, 2)

    def test_cleanup_resumes_after_partial_deletion(self):
        for offset in range(3):
            podcast.run(DAY + timedelta(days=offset))
        script, audio = podcast.files(DAY, podcast.LIBRARY)
        day = DAY + timedelta(days=3)
        unlink = Path.unlink

        def interrupt(path, **kwargs):
            if path == audio:
                raise PermissionError()
            unlink(path, **kwargs)

        with patch.object(Path, "unlink", interrupt), self.assertRaises(PermissionError):
            podcast.run(day)
        self.assertFalse(script.exists())
        self.assertTrue(audio.exists())
        podcast.run(day)
        self.assertFalse(audio.exists())
        self.assertEqual(self.render_audio.call_count, 4)
        self.assertEqual(len(list(podcast.LIBRARY.iterdir())), 6)
