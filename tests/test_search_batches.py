import asyncio
import time
import unittest
from unittest.mock import Mock, patch

from farmfinder.agent import stream_regional_discovery, stream_investigation
from farmfinder.config import Settings
from farmfinder.models import DiscoveryInput, ClueInput
from farmfinder.server import _stream_events
from farmfinder.tools import google_search

CFG = Settings(gemini_api_key="test")
ARTICLE = {"title": "테스트 기사", "url": "https://example.org/article"}


class SearchBatchTests(unittest.TestCase):
    def test_both_flows_continue_after_first_grounding_timeout(self):
        calls = {"parts": [{"functionCall": {"name": "search_google", "id": "batch",
                 "args": {"query": "가", "additional_queries": ["가", "나"]}}}], "role": "model"}
        final = {"parts": [{"text": '{"leaders":[],"best_match":{"farm_name":"모의 농가"}}'}]}
        for flow, request, completion in (
            (stream_regional_discovery, DiscoveryInput(region="테스트", crop_item="토마토"), "discovery_complete"),
            (stream_investigation, ClueInput(region="테스트"), "complete"),
        ):
            with self.subTest(flow=flow.__name__), patch.object(
                google_search, "_search_google_news_rss", return_value=[ARTICLE]
            ), patch.object(google_search, "_search_via_gemini_grounding", side_effect=[
                TimeoutError(), {"ok": True, "summary": "확인", "sources": [], "executed_queries": ["나"]}
            ]) as grounding, patch("farmfinder.agent.http_post_json", side_effect=[
                (200, {"candidates": [{"content": calls}]}, ""),
                (200, {"candidates": [{"content": final}]}, "")
            ]) as model, patch("farmfinder.agent.save_investigation", return_value=1):
                stream = flow(request, CFG)
                for event in stream:
                    if event["event"] == "partial_leaders":
                        self.assertEqual(event["items"][0]["source_url"], ARTICLE["url"])
                        break
                else:
                    self.fail("missing early results")
                grounding.assert_not_called()
                self.assertEqual(list(stream)[-1]["event"], completion)
                self.assertEqual([c.args[0] for c in grounding.call_args_list], ["가", "나"])
                contents = model.call_args.args[1]["contents"]
                parts = next(turn["parts"] for turn in contents if "functionResponse" in turn["parts"][0])
                searches = parts[0]["functionResponse"]["response"]["result"]["searches"]
                self.assertEqual(searches[0]["google_news_articles"], [ARTICLE])
                self.assertIn("grounding_notice", searches[0])
                self.assertEqual(searches[1]["grounded_summary"], "확인")

    def test_busy_or_rate_limited_does_not_retry_or_drop_news(self):
        for busy in (True, False):
            slots = Mock()
            slots.acquire.return_value = not busy
            with self.subTest(busy=busy), patch.object(google_search, "_GROUNDING_SLOTS", slots), patch.object(
                google_search, "_search_google_news_rss", return_value=[ARTICLE]
            ), patch.object(google_search, "_search_via_gemini_grounding",
                           return_value={"ok": False, "status": 429}) as grounding:
                result = google_search.search_google("토마토", settings=CFG)
                self.assertEqual(result["google_news_articles"], [ARTICLE])
                self.assertIn("grounding_notice", result)
                self.assertEqual(grounding.call_count, int(not busy))
                self.assertEqual(slots.release.call_count, int(not busy))

    def test_slow_source_emits_keepalive_before_result(self):
        def slow():
            time.sleep(0.06)
            yield {"event": "complete"}

        async def collect():
            return [chunk async for chunk in _stream_events(slow(), "test", heartbeat=0.005)]

        chunks = asyncio.run(collect())
        self.assertIn(": keep-alive\n\n", chunks[:-1])
        self.assertIn('"complete"', chunks[-1])
