"""Check translated recall and the columns that survive refinement."""

import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval import index
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.api.shared.config import Settings
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    condition_document,
    csv_context,
    formats,
    in_memory,
    report,
)
from tests.support.recall_fixture import RecordingIndex


class ConversationTranslatedRecallTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_new_subject_cannot_shorten_a_column_name(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        backend = ConversationFixture()
        engine = ConversationEngine(backend.retrieval_settings, backend)
        backend.plan = {**PLAN, "topic": "PM2"}
        backend.retrieval = report("PM2", count=1)
        row = backend.retrieval["results"][0]
        row["resource_context"] = [
            csv_context(row["url"], IDS[0], "air.csv", ["PM2", "PM2.5"])
        ]
        reply = await engine.turn(TurnRequest(query="PM2.5"), "test")
        [file] = reply.search.cards[0].resource_context
        self.assertEqual([1], file.matching_columns)

    async def test_csv_only_keeps_the_columns_of_the_current_topic(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        backend = ConversationFixture()
        engine = ConversationEngine(backend.retrieval_settings, backend)
        session = ScoreCacheSessionKey(
            "a" * 64, int(time.time() * 1000) + 60_000
        )
        topic = "water temperature"
        backend.plan = {**PLAN, "topic": topic}
        backend.translation = {"topic_zh": "水溫"}
        backend.retrieval = report(topic, count=1)
        row = backend.retrieval["results"][0]
        row["resource_context"] = [
            csv_context(
                row["url"],
                IDS[0],
                "readings.csv",
                ["station", "waterTempC", "水溫", "Flow (m3/s)"],
            )
        ]
        first = await engine.turn(
            TurnRequest(query=topic), "first", session=session
        )
        self.assertEqual("ok", first.status)
        file = first.search.cards[0].resource_context[0]
        self.assertEqual([1, 2], file.matching_columns)
        backend.plan.update(
            kind="refine", topic=None, roles={"CSV": "include"}
        )
        backend.retrieval["conditions"] = {"formats": formats(["CSV"])}
        backend.calls.clear()
        filtered = await engine.turn(
            TurnRequest(query="CSV only", state=first.state),
            "filtered",
            session=session,
        )
        self.assertEqual("ok", filtered.status)
        self.assertEqual(topic, filtered.state.topic)
        self.assertIsNotNone(filtered.state.formats)
        operations = [c[0] for c in backend.calls]
        self.assertNotIn("conversation_translate", operations)
        file = filtered.search.cards[0].resource_context[0]
        self.assertEqual([1, 2], file.matching_columns)

        backend.plan = {**PLAN, "kind": "replace", "topic": "Flow"}
        backend.translation = {"topic_zh": "流量"}
        backend.retrieval = report("Flow", count=1)
        backend.retrieval["results"][0]["resource_context"] = row[
            "resource_context"
        ]
        changed = await engine.turn(
            TurnRequest(query="Switch to Flow", state=filtered.state),
            "changed",
            session=session,
        )
        self.assertEqual("ok", changed.status)
        self.assertEqual("Flow", changed.state.topic)
        file = changed.search.cards[0].resource_context[0]
        self.assertEqual([3], file.matching_columns)

    async def first_turn(self, *, error: BackendFailure | None = None):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        backend = ConversationFixture()
        backend.english = {"topic_en": ["climate", "climatology"]}
        original = backend.call
        rows = report("氣候", count=4)["results"]
        for row in rows:
            row["resource_context"] = []
        rows[-1].update(title="Climate data", notes="Climate observations")
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={
                row["dataset_id"]: condition_document() for row in rows
            },
        )
        settings = Settings(
            "a" * 40, "b" * 64, Path("catalog"), Path("key"), True
        )
        # Only the translation finds the final dataset.
        ids = [row["dataset_id"] for row in rows]
        client = RecordingIndex(
            rows, lambda query, branch: ids if query == "climate" else ids[:-1]
        )

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "retrieve":
                return index.retrieve_from_index(payload, settings)
            if operation == "rerank":
                return rank_scores([1.0] * len(payload["passages"]))
            if operation == "conversation_translate" and error is not None:
                raise error
            return value

        backend.call = call
        engine = ConversationEngine(settings, backend)
        with (
            patch.object(index, "sealed_bundle", return_value=bundle),
            patch.object(index, "catalog_display_metadata", return_value={}),
            patch.object(index, "IndexClient", return_value=client),
        ):
            turn = await engine.turn(
                TurnRequest(query="找氣候資料", top_k=4), "first"
            )
        calls = [
            (op, p, round(seconds, 6)) for op, p, seconds in backend.calls
        ]
        return turn, calls, client.calls

    async def test_recall_uses_the_rewritten_topic_in_both_branches(self):
        turn, calls, recall = await self.first_turn()
        self.assertEqual("ok", turn.status)
        self.assertEqual(4, turn.search.relevant_count)
        self.assertEqual(
            [{"topic": "氣候"}],
            [p for op, p, _ in calls if op == "conversation_translate"],
        )
        payload = next(p for op, p, _ in calls if op == "retrieve")
        queries = ["氣候", *payload["alternates"]]
        self.assertIn("climate", queries)
        self.assertIn(("embed", tuple(queries)), recall)
        for i, query in enumerate(queries):
            self.assertIn(("lexical", query, {}), recall)
            self.assertIn(("vector", query, {}, float(i)), recall)

    async def test_translation_failure_and_timeout_keep_original_recall(self):
        for error in (BackendFailure("failed"), BackendTimeout("late")):
            with self.subTest(error=type(error).__name__):
                turn, calls, recall = await self.first_turn(error=error)
                self.assertEqual("ok", turn.status)
                self.assertEqual(3, turn.search.relevant_count)
                self.assertNotIn(
                    "alternates",
                    next(p for op, p, _ in calls if op == "retrieve"),
                )
                self.assertCountEqual(
                    [
                        ("embed", ("氣候",)),
                        ("lexical", "氣候", {}),
                        ("vector", "氣候", {}, 0.0),
                    ],
                    recall,
                )
