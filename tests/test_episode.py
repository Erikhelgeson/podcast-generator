import json
import os
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import httpx
from openai import OpenAI

from src import leaders, realtime_audio, newsletters
from src.episode import Episode, Headline, render_episode, sports_bulletin
from src.philosophy import daily_reading, READINGS

with patch.dict(os.environ, OPENAI_API_KEY="offline"):
    from src import generate_script as podcast


DAY = date(2026, 12, 20)
COUNTRY = podcast.COUNTRIES_POOL[0]


def sample():
    return Episode(
        philosophy=dict(meaning="An idea.", example="An example.", application="A decision."),
        news=[dict(lead="The council approved a rail line.", context="The vote allows construction.",
                   significance="Commuters will have a second route.", detail="Funding is pending.")],
        sports=[dict(feed_number=1, headline="The Reds won five to two.")],
        spotlight=dict(starting_point="A starting point.", change="A shift.",
                       restatement="In other words, a shift.", example="A factory example.",
                       comparison_question="How does that affect exports?",
                       comparison_answer="An answer.", tradeoff="A choice.",
                       consequence="A consequence.", takeaway="A summary."),
    )


class EpisodeTests(unittest.TestCase):
    def test_count_then_daily_quote(self):
        for count, words in [(1, "one newsletter"), (2, "2 newsletters"), (10, "10 newsletters")]:
            script = render_episode(sample(), count, daily_reading(DAY), 1, "Germany", None, period="yesterday")
            self.assertEqual(script.splitlines()[0], f"ALEX: Good morning, Erik. We have {words} from yesterday.")
            self.assertIn(daily_reading(DAY).quote, script.splitlines()[2])

    def test_rotation_survives_new_year_and_reruns(self):
        cycle = [daily_reading(DAY + timedelta(days=i)) for i in range(len(READINGS))]
        self.assertEqual(len({r.quote for r in cycle}), len(READINGS))
        self.assertGreaterEqual(len(READINGS), 40)
        self.assertEqual(cycle[0], daily_reading(DAY))
        self.assertEqual(cycle[0], daily_reading(DAY + timedelta(days=len(READINGS))))

    def test_headline_link_text_retained(self):
        self.assertEqual(newsletters.clean_html('<a href="story">Vote passes</a><script>ad</script>'),
                         'Vote passes')

    def test_questions_are_not_news_leads(self):
        draft = sample()
        draft.news[0].lead = "Did the vote pass?"
        script = render_episode(draft, 1, daily_reading(DAY), 0, "Germany", None, period="yesterday")
        self.assertNotIn("Did the vote pass?", script)
        self.assertIn("ALEX: Now, the news. The vote allows construction.", script)
        self.assertIn("TAYLOR: Commuters", script)
        self.assertNotIn("[Sports]", script)
        self.assertNotIn("None", script)

    def test_sports_is_bounded_and_feed_backed(self):
        items = [Headline(feed_number=i, headline=f"Result {i}.") for i in (9, 1, 1, 2, 3, 4, 5)]
        items.insert(0, Headline(feed_number=1, headline="Another matchup?"))
        items.insert(0, Headline(feed_number=1, headline="Word " * 23))
        self.assertEqual(sports_bulletin(items, 5), [f"Result {i}." for i in range(1, 5)])
        self.assertEqual(sports_bulletin(items, 0), [])

    def test_no_sports_fallback_from_memory(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError()):
            self.assertEqual(podcast.fetch_sports_news(), [])

    def test_leader_selection_and_fallback(self):
        def claim(item, dates=None):
            return dict(rank="preferred", qualifiers=dates or {},
                        mainsnak={"datavalue": {"value": {"id": item}}})

        active = claim("Q1")
        former = claim("Q2", {"P582": [{}]})
        future = claim("Q3", {"P580": [{"datavalue": {"value": {"time": "+2099-01-01T00:00:00Z"}}}]})
        self.assertIsNone(leaders._incumbent([active, claim("Q4")], DAY))
        with patch.object(leaders, "_entity", side_effect=[
            {"claims": {"P6": [former, active, future]}}, {"labels": {"en": {"value": "Example"}}},
            TimeoutError(),
        ]):
            self.assertEqual(leaders.current_leader(COUNTRY, DAY), "Chancellor Example")
            self.assertIsNone(leaders.current_leader(COUNTRY, DAY))

    def test_offline_episode_through_real_sdk(self):
        # Mock script HTTP and Realtime sockets, keeping the real MP3 encoder.
        voices = []
        chats = []

        def fake_service(request):
            body = json.loads(request.content)
            if request.url.path.endswith("/chat/completions"):
                chats.append(body)
                fixture = sample().model_dump()
                if len(chats) < 3:
                    fixture = {"news": fixture["news"] if len(chats) == 1 else []}
                else:
                    del fixture["news"]
                return httpx.Response(200, json={
                    "id": "test", "object": "chat.completion", "model": "gpt-4o-mini", "created": 1,
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": json.dumps(fixture)}}],
                })
            self.fail(f"Unexpected HTTP request to {request.url.path}")

        def fake_connection(url, **kwargs):
            self.assertEqual(url, "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini")
            connection = MagicMock()
            ws = connection.__enter__.return_value
            ws.recv.return_value = '{"type":"session.updated"}'
            ws.settings = {}

            def configure(message):
                ws.settings.update(json.loads(message)["session"]["audio"]["output"])

            ws.send.side_effect = configure
            return connection

        def narrate(ws, text, limit):
            voices.append(dict(ws.settings, input=text))
            usage = {"input_tokens": 10, "input_token_details": {}, "output_tokens": 2,
                     "output_token_details": {"audio_tokens": 1}}
            return bytes(4800), usage, text

        with TemporaryDirectory(dir=podcast.ROOT) as home, patch.dict(os.environ, HOME=home, OPENAI_API_KEY="offline"), \
                patch.object(realtime_audio, "connect", side_effect=fake_connection), \
                patch.object(realtime_audio, "narrate", side_effect=narrate), \
                httpx.Client(transport=httpx.MockTransport(fake_service)) as http, \
                patch.object(podcast, "OpenAI", return_value=OpenAI(api_key="offline", http_client=http)), \
                patch.object(podcast, "STATE", Path(home)), \
                patch.object(podcast, "LIBRARY", Path(home) / "Daily podcasts"), \
                patch.object(podcast, "collect", return_value=(
                    {"1": "METADATA_SOURCE: NPR\nVote", "2": "Second source"}, {"uids":[]}, False)), \
                patch.object(podcast, "fetch_sports_news", return_value=["Reds win"]), \
                patch.object(podcast, "get_country_of_the_day", return_value=COUNTRY), \
                patch.object(podcast, "current_leader", return_value="Chancellor Example"):
            folder = podcast.LIBRARY
            folder.mkdir()
            podcast.run(DAY)
            script = next(folder.glob("*.txt")).read_text()
            audio = next(folder.glob("*.mp3")).read_bytes()
        self.assertEqual(len(chats), 3)
        inputs = [json.loads(chat["messages"][1]["content"]) for chat in chats]
        self.assertEqual([payload["newsletter"] for payload in inputs[:2]],
                         ["Second source", "METADATA_SOURCE: NPR\nVote"])
        self.assertEqual(inputs[1]["excluded_headlines"], ["The council approved a rail line."])
        self.assertNotIn("newsletter", inputs[2])
        self.assertEqual(chats[0]["model"], "gpt-4o-mini")
        self.assertTrue(chats[0]["response_format"]["json_schema"]["strict"])
        self.assertNotIn("NPR", script)
        self.assertEqual(script.count("Chancellor Example"), 2)
        self.assertEqual(voices[0]["input"], "Good morning, Erik. We have 2 newsletters from yesterday, Saturday, December 19.")
        self.assertEqual(voices[0]["voice"], "ash")
        self.assertFalse(any("[" in v["input"] for v in voices))
        self.assertEqual(voices[5]["speed"], 0.96)
        self.assertIn("approved", voices[5]["input"])
        self.assertEqual(voices[6]["voice"], "shimmer")
        self.assertEqual(voices[6]["input"], "The vote allows construction. Commuters will have a second route.")
        self.assertEqual(voices[8]["speed"], 1.0)
        self.assertTrue(voices[8]["input"].startswith("In sports."))
        self.assertTrue(all(v["speed"] == 0.9 for v in voices[9:-1]))
        self.assertEqual(voices[-1]["speed"], 1.0)
        self.assertTrue(audio.startswith(bytes.fromhex("ff f3")))
        # 128 kbps, one 720 ms headline pause, plus MP3 encoder delay/padding.
        self.assertAlmostEqual(len(audio) / 16000, len(voices) * 0.1 + 0.72, delta=0.08)
