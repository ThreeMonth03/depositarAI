"""Check the website planner fixture and its independent imports."""

import subprocess
import sys
import unittest

from depositarai.api.conversation.turn.ask import planner_request
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import read_reply
from depositarai.api.conversation.wire.types import SearchState
from depositarai.operations.shared.paths import repository_root
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream


class WebsiteFixtureTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixture_planner_names_the_subject_of_a_first_message(self):
        from tests.support.web_fixture import Backend

        backend = Backend()
        for query, topic, expected in (
            ("找 2025 年的氣候資料", "", "氣候"),
            ("農曆新年資料集", "", "農曆新年"),
            ("澎湖的古蹟", "", "澎湖古蹟"),
            ("找 2018 年的潮位觀測", "", "潮位觀測"),
            ("雪" * 512, "", "雪" * 256),
            ("x" * 512, "", "x" * 256),
            ("只要 CSV", "氣候", None),
        ):
            with self.subTest(query=query, topic=topic):
                state = SearchState(topic=topic)
                mentions = read_mentions(query)
                request = planner_request(query, state, mentions, {})
                raw = await backend.call(
                    "conversation_plan", request.model_dump(), 1
                )
                reply = read_reply(raw["reply"], query, state, mentions, {})
                self.assertEqual(expected, reply.topic)
                self.assertEqual(
                    "refine" if topic else "new_search", reply.kind
                )
        self.assertEqual(
            await backend.call(
                "scope", {"query": "Python", "literal_query": "Python"}, 1
            ),
            {"decision": "out_of_scope"},
        )
        self.assertEqual(
            await backend.call(
                "scope", {"query": "氣候", "literal_query": "氣候"}, 1
            ),
            {"decision": "search"},
        )
        self.assertEqual(
            await backend.call("ready", {}, 1),
            {"ready": True, "documents": 5, "reranker_ready": True},
        )
        self.assertEqual(backend.calls, [("ready", {}, 1)])

    async def test_a_prepared_answer_also_fits_a_topic_with_other_words(self):
        from tests.support import web_fixture

        backend = web_fixture.Backend()

        async def found(query):
            payload = {"query": query, "conditions": {}, "top_k": 20}
            return (await backend.call("retrieve", payload, 1))["results"]

        async def ranked(query):
            payload = {"query": query, "passages": ["1", "2", "3"]}
            return await backend.call("rerank", payload, 1)

        for ask, topics in (
            (
                found,
                (
                    web_fixture.SHOW_MORE_TOPIC,
                    web_fixture.CATALOG_TOPIC,
                    web_fixture.MAP_TOPIC,
                ),
            ),
            (ranked, web_fixture.RELEVANCE_TOPICS),
        ):
            for topic in topics:
                with self.subTest(topic=topic):
                    prepared = await ask(topic)
                    self.assertNotEqual(prepared, await ask("潮位觀測"))
                    more = f"臺北 {topic} 想找{topic}的紀錄"
                    self.assertEqual(prepared, await ask(more))


class FixtureImportTests(unittest.TestCase):
    def test_http_fixture_imports_do_not_load_test_suites_or_test_clients(
        self,
    ):
        from tests.support import web_support

        self.assertIs(FakeUpstream, web_support.FakeUpstream)
        self.assertIs(SETTINGS, web_support.SETTINGS)
        self.assertEqual(ORIGIN, web_support.ORIGIN)
        root = repository_root()
        probe = root / "tests/support/fixture_data/import_web_fixtures.py"
        completed = subprocess.run(
            [sys.executable, "-I", "-B", str(probe), str(root)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        self.assertEqual(
            "HTTP fixtures import independently\n", completed.stdout
        )
