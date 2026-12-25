import base64
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from src import realtime_audio as audio
from src.audio_turns import parse_turns
from websockets.exceptions import ConnectionClosedError


SCRIPT = """[News]
[Story]
**ALEX:** The headline.
TAYLOR: The context.
[Country]
ALEX: Next.
"""


def recording(status="completed"):
    yield json.dumps({"type": "session.updated"})
    for sample in (b"\x01\x00", b"\x02\x00"):
        yield json.dumps({"type": "response.output_audio.delta",
                          "delta": base64.b64encode(sample).decode()})
    yield json.dumps({"type": "response.done", "response": {
        "status": status, "output": [], "usage": {
            "input_tokens": 85, "input_token_details": {"cached_tokens": 0},
            "output_tokens": 130, "output_token_details": {"audio_tokens": 82},
        }}})


@patch.dict(os.environ, OPENAI_API_KEY="offline")
class AudioTest(unittest.TestCase):
    @patch.object(audio.sys, "platform", "linux")
    @patch.object(audio.subprocess, "run")
    def test_linux_backup_converts_both_voices(self, run):
        run.return_value.stdout = b"\x01\x00" * 100
        for voice in ("ash", "shimmer"):
            self.assertEqual(audio.local_audio(voice, "Private text", 1.0, None),
                             run.return_value.stdout)
        self.assertNotEqual(run.call_args_list[0].args, run.call_args_list[2].args)
        self.assertNotIn("Private text", str(run.call_args_list[0].args))
        run.return_value.stdout = b"\x00\x00"
        with self.assertRaises(RuntimeError):
            audio.local_audio("ash", "Test", 1.0, None)

    @patch.object(audio, "connect")
    def test_per_voice_sessions_speed_pause_and_cost(self, connect):
        alex, taylor = MagicMock(), MagicMock()
        connect.side_effect = [alex, taylor]
        a, t = alex.__enter__.return_value, taylor.__enter__.return_value
        a.recv.side_effect = [*recording(), *recording()]
        t.recv.side_effect = recording()
        with TemporaryDirectory() as folder, patch.object(audio.lameenc, "Encoder") as enc:
            enc.return_value.encode.side_effect = bytes
            enc.return_value.flush.return_value = b"end"
            path = Path(folder) / "test.mp3"
            cost = audio.render(parse_turns(SCRIPT), path)
            self.assertAlmostEqual(cost, 3 * 0.0018062)
            pcm = b"\x01\x00\x02\x00"
            self.assertEqual(path.read_bytes(), pcm + bytes(34560) + pcm * 2 + b"end")
        self.assertEqual(connect.call_count, 2)
        self.assertTrue(connect.call_args.args[0].endswith("model=gpt-realtime-2.1-mini"))
        first, headline, update, last = [json.loads(c.args[0]) for c in a.send.call_args_list]
        self.assertEqual(first["session"]["audio"]["output"]["voice"], "ash")
        self.assertIn("natural low male baritone register", first["session"]["instructions"])
        self.assertNotIn("instructions", update["session"])
        self.assertEqual(first["session"]["audio"]["output"]["speed"], 0.96)
        self.assertEqual(update["session"]["audio"]["output"], {"speed": 0.9})
        self.assertEqual(headline["response"]["input"][0]["content"][0]["text"], "The headline.")
        self.assertEqual(last["response"]["conversation"], "none")
        settings = json.loads(t.send.call_args_list[0].args[0])
        self.assertEqual(settings["session"]["audio"]["output"]["voice"], "shimmer")
        self.assertEqual(settings["session"]["instructions"], audio.INSTRUCTIONS)
        self.assertNotIn("baritone", settings["session"]["instructions"])

    @patch.object(audio, "connect")
    def test_incomplete_second_turn_preserves_existing_episode(self, connect):
        ws = connect.return_value.__enter__.return_value
        ws.recv.side_effect = [*recording(), *recording("incomplete")]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.mp3"
            path.write_bytes(b"original")
            with self.assertRaisesRegex(RuntimeError, "Incomplete"):
                audio.render(parse_turns(SCRIPT), path)
            self.assertEqual(path.read_bytes(), b"original")
            self.assertEqual(list(path.parent.iterdir()), [path])

    @patch.object(audio.time, "sleep")
    @patch.object(audio, "connect")
    def test_reconnect_drops_partial_audio_and_reconfigures(self, connect, sleep):
        first, second = MagicMock(), MagicMock()
        connect.side_effect = [first, second]
        first.__enter__.return_value.recv.side_effect = [
            *list(recording())[:2], ConnectionClosedError(None, None)]
        second.__enter__.return_value.recv.side_effect = recording()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.mp3"
            audio.render(parse_turns("ALEX: Hello."), path, recover=True)
            part, = Path(str(path) + ".parts").glob("*.pcm")
            self.assertEqual(audio.read_part(part), b"\x01\x00\x02\x00")
            self.assertEqual(connect.call_count, 2)
            self.assertEqual(second.__enter__.return_value.send.call_count, 2)
            sleep.assert_called_once_with(2)

    @patch.object(audio.time, "sleep")
    @patch.object(audio, "local_audio")
    @patch.object(audio, "connect")
    def test_interrupt_resume_corruption_and_changed_script(self, connect, local, sleep):
        first = MagicMock()
        first.__enter__.return_value.recv.side_effect = recording()
        connect.side_effect = [first, TimeoutError(), TimeoutError(), TimeoutError()]
        local.side_effect = OSError()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.mp3"
            with self.assertRaises(OSError):
                audio.render(parse_turns(SCRIPT), path, recover=True)
            self.assertFalse(path.exists())
            self.assertEqual(connect.call_count, 4)
            self.assertEqual(local.call_args.args[0], "shimmer")
            connect.side_effect = TimeoutError()
            local.side_effect = None
            local.return_value = b"\x01\x00" * 2400
            local.reset_mock()
            audio.render(parse_turns(SCRIPT), path, recover=True)
            self.assertEqual([c.args[0] for c in local.call_args_list], ["shimmer", "ash"])
            self.assertEqual(connect.call_count, 7)
            local.reset_mock()
            audio.render(parse_turns(SCRIPT), path, recover=True)
            local.assert_not_called()
            self.assertEqual(connect.call_count, 7)
            part = next(Path(str(path) + ".parts").glob("0001-*.pcm"))
            part.write_bytes(b"corrupt")
            audio.render(parse_turns(SCRIPT.replace("Next.", "Changed.")), path, recover=True)
            self.assertEqual([c.args[1] for c in local.call_args_list], ["The headline.", "Changed."])
            audio.clear_parts(path)
            self.assertEqual(list(path.parent.iterdir()), [path])
