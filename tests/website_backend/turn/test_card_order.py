"""Check how questions refer to the cards in the order shown."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    ranked_with_digests,
    record_metadata,
    result,
)

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_catalog_followups_use_session_card_order_and_focus(self):
        backend = ConversationFixture()
        settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
        )
        engine = ConversationEngine(settings, backend)
        calls = []

        async def run(payload: dict[str, Any], *_args: Any, **_kwargs: Any):
            calls.append(payload)
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        first_record = result(1, 1.0)
        second_record = result(2, 0.5)
        bundle = SimpleNamespace(
            documents=[first_record, second_record],
            by_id={IDS[0]: first_record, IDS[1]: second_record},
            condition_metadata={
                row["dataset_id"]: record_metadata(row["title"])
                for row in (first_record, second_record)
            },
        )
        corpus = {
            IDS[1]: (
                {
                    "id": IDS[2],
                    "name": "Shore maps v2025-12",
                    "format": "CSV",
                    "description": "Maps of coastal test stations.",
                    "url": "https://example.test/shore-maps.csv",
                    "size": 590,
                    "created": "2025-12-04",
                    "last_modified": "2025-12-06",
                },
            )
        }
        backend.catalog_answer = {
            "dataset": [],
            "status": "answer",
            "order": "as_selected",
            "citations": [
                {"resource": 1, "fields": ["format", "version_date"]}
            ],
        }
        with (
            patch.object(self.upstream, "turn", side_effect=run),
            patch(
                "depositarai.api.conversation.catalog_records.sealed_bundle",
                return_value=bundle,
            ),
            patch(
                "depositarai.api.conversation.catalog_records.catalog_display_metadata",
                return_value={
                    key: {
                        "resources": value,
                        "process_step": "",
                        "citation": {},
                    }
                    for key, value in corpus.items()
                },
            ),
        ):
            first = self.turn(query="河岸植物清冊")
            self.assertEqual(200, first.status_code)
            self.assertNotIn("previous_dataset_ids", calls[0])
            backend.plan = {"kind": "record_question"}
            self.headers["X-Search-Turn"] = "1:" + "a" * 32
            second = self.turn(query="Is the second record CSV?", version=1)
            reply = second.json()["result"]
            self.assertEqual(200, second.status_code, second.text)
            self.assertEqual(
                list(IDS[:2]), calls[1]["previous_dataset_ids"][:2]
            )
            self.assertIsNone(reply["search"])
            self.assertNotIn("plan", reply)
            self.assertNotIn("catalog_record_id", reply)
            self.assertNotIn("followup_notice", reply)
            self.assertIn("Shore maps v2025-12", reply["message"]["text"])
            self.assertEqual(
                f"{second_record['url']}/resource/{IDS[2]}",
                reply["catalog_sources"][0]["url"],
            )
            with patch.object(
                self.upstream, "eligible", return_value=True
            ) as check:
                recovered = self.client.get(
                    "/api/session", headers=self.headers
                )
            self.assertEqual(second.json(), recovered.json())
            check.assert_awaited_once_with([IDS[1]])
            del self.headers["X-Search-Turn"]
            third = self.turn(query="這份是幾月份的版本？", version=2)
            self.assertEqual(200, third.status_code, third.text)
            self.assertEqual(IDS[1], calls[2]["focused_dataset_id"])
            self.assertIn("2025-12", third.json()["result"]["message"]["text"])

    def test_the_second_one_is_the_second_card_of_the_page(self):
        backend = ConversationFixture()
        call = backend.call

        async def scored(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                scores = [5.0 - i for i in range(len(payload["passages"]))]
                return ranked_with_digests(scores)
            return await call(operation, payload, timeout)

        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )
        replies = []

        async def run(payload: dict[str, Any], *_args: Any, **_kwargs: Any):
            replies.append(
                await engine.turn(TurnRequest.model_validate(payload), "test")
            )
            return replies[-1]

        records = [result(index, 1.0) for index in range(1, 6)]
        bundle = SimpleNamespace(
            documents=records,
            by_id={row["dataset_id"]: row for row in records},
            condition_metadata={
                row["dataset_id"]: record_metadata(row["title"])
                for row in records
            },
        )
        answers = "depositarai.api.conversation.catalog_records"
        with (
            patch.object(backend, "call", side_effect=scored),
            patch.object(self.upstream, "turn", side_effect=run),
            patch(f"{answers}.sealed_bundle", return_value=bundle),
            patch(
                f"{answers}.catalog_display_metadata",
                return_value={
                    row["dataset_id"]: {
                        "resources": (),
                        "process_step": "",
                        "citation": {},
                    }
                    for row in records
                },
            ),
        ):
            backend.plan["roles"] = {"CSV": "include"}
            shown = self.turn(query="找 CSV 的氣候資料").json()["result"]
            backend.plan = {"kind": "record_question"}
            answer = self.turn(query="第二筆是什麼格式？", version=1)
        # The first card of the search doesn't confirm the format.
        self.assertEqual(
            ["unknown", "match"],
            [card.condition_status for card in replies[0].search.cards[:2]],
        )
        cards = shown["search"]["cards"]
        self.assertEqual(
            [IDS[1], IDS[2], IDS[3], IDS[4], IDS[0]],
            [card["dataset_id"] for card in cards],
        )
        self.assertEqual([1, 2, 3, 4, 5], [card["rank"] for card in cards])
        self.assertEqual(IDS[2], replies[1].catalog_record_id)
        text = answer.json()["result"]["message"]["text"]
        self.assertIn(cards[1]["title"], text)

    def test_file_row_reply_keeps_the_last_successful_search_in_session(self):
        backend = ConversationFixture()
        backend.plan = {"kind": "new_search", "topic": "海流觀測"}
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )

        async def run(payload: dict[str, Any], *_keys: Any):
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        file = {
            "id": IDS[2],
            "name": "海流觀測",
            "format": "CSV",
            "description": "",
            "url": "https://example.test/currents.csv",
            "size": 590,
            "created": "2025-12-04",
            "last_modified": "2025-12-06",
        }
        rows = [result(index, 1.0) for index in range(1, 4)]
        titles = SimpleNamespace(
            documents=rows,
            by_id={row["dataset_id"]: row for row in rows},
            condition_metadata={
                row["dataset_id"]: record_metadata(row["title"])
                for row in rows
            },
        )
        with (
            patch.object(self.upstream, "turn", side_effect=run),
            patch(
                "depositarai.api.conversation.catalog_records.sealed_bundle",
                return_value=titles,
            ),
            patch(
                "depositarai.api.conversation.catalog_records.catalog_display_metadata",
                return_value={
                    row["dataset_id"]: {
                        "resources": [file],
                        "process_step": "",
                        "citation": {},
                    }
                    for row in rows
                },
            ),
        ):
            first = self.turn(query="找海流觀測資料").json()["result"]
            previous_search = self.store.get(self.token).retrieval_text
            backend.calls.clear()
            backend.plan = {"kind": "record_question", "record": 1}
            backend.catalog_answer = {
                "dataset": [],
                "status": "needs_file_contents",
                "citations": [],
                "order": "as_selected",
            }
            second = self.turn(query="顯示這份 CSV 的 30 到 40 列", version=1)
        self.assertEqual(200, second.status_code, second.text)
        value = second.json()["result"]
        self.assertEqual(first["state"], value["state"])
        self.assertEqual(
            MESSAGES["file_contents_unavailable"], value["message"]["text"]
        )
        self.assertIsNone(value["search"])
        self.assertEqual(
            ["scope", "conversation_plan", "conversation_catalog_answer"],
            [op for op, *_ in backend.calls],
        )
        session = self.store.get(self.token)
        self.assertTrue(session.has_previous_results)
        self.assertEqual(previous_search, session.retrieval_text)
