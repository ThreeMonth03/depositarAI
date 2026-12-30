"""Check place preferences within a band of equally relevant cards."""

import threading
from collections.abc import Sequence
from typing import Any
from unittest.mock import Mock, patch

from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.shared import catalog
from depositarai.api.shared.config import Settings
from depositarai.reranker.contract import rank_scores
from tests.api.conversation.fixtures.search import SearchCase
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationHTTPFixture,
    facet_bundle,
    report,
)


class ColleagueSearchTests(SearchCase):
    def test_county_preference_stably_reorders_the_same_cards(self):
        metadata = {
            IDS[0]: {"extent": {"provenance": "geometry", "codes": []}},
            IDS[1]: {"extent": {"provenance": "unknown"}},
            IDS[2]: {
                "extent": {
                    "provenance": "inferred_region",
                    "codes": ["10002040"],
                }
            },
            IDS[3]: {
                "extent": {"provenance": "geometry", "codes": ["10015010"]}
            },
        }

        class SearchWithExtents(RetrievalEngine):
            def __init__(self, *args: Any):
                super().__init__(*args)
                self.facets.bundle = facet_bundle(metadata)

        with patch(
            "depositarai.api.conversation.engine.RetrievalEngine",
            SearchWithExtents,
        ):
            self.fixture = ConversationHTTPFixture(self, self.backend)
        self.backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {"花蓮縣": "include"},
        }
        self.backend.retrieval = report(None, count=4)
        self.score([4, 3, 2, -13])
        reply = self.turn("找花蓮縣的河川水質監測資料", top_k=4)
        self.assertEqual("ok", reply["status"])
        self.assertEqual("prefer:10015", reply["state"]["place"])
        search = reply["search"]
        self.assertEqual("none", search["filter_scope"])
        self.assertEqual(4, search["candidate_count"])
        # Unknown locations do not qualify, and a verified weak card
        # stays below the strong prefix.
        self.assertEqual(
            IDS[:4],
            [card["dataset_id"] for card in search["cards"]],
        )
        self.assertEqual(
            [1, 2, 3, 4], [card["rank"] for card in search["cards"]]
        )
        self.assertEqual(3, search["relevant_count"])
        self.assertEqual([4, 3, 2, -13], search["rerank_scores"])
        retrieval = next(
            p for op, p, _ in self.backend.calls if op == "retrieve"
        )
        self.assertEqual({}, retrieval["conditions"])
        self.assertEqual(
            1, sum(op == "rerank" for op, *_ in self.backend.calls)
        )

    def test_verified_area_promotes_only_within_relevance_band(self):
        for topic in ("Tidal gauges", "潮位測站"):
            with self.subTest(topic=topic):
                reply = self.preferred_area_turn(topic, "10015010")
                self.assert_preference_order(reply, (0, 3, 1, 2, 4))
                self.assertNotIn(
                    MESSAGES["no_preferred_area_match"], reply["notices"]
                )

    def test_the_words_of_a_message_do_not_keep_an_area_down(self):
        reply = self.preferred_area_turn(
            "潮位測站", "10015010", "花蓮縣的潮位測站，颱風時碼頭淹水的高度"
        )
        self.assertIn("碼頭淹水", reply["retrieval_text"]["query"])
        self.assert_preference_order(reply, (0, 3, 1, 2, 4))

    def test_the_place_takes_room_from_the_words_of_a_message(self):
        subject = "花蓮 潮位測站"
        for length in (256, 257):
            words = "的潮位測站".ljust(length - len(subject) - 1, "浪")
            with self.subTest(length=length):
                self.preferred_area_turn(
                    "潮位測站", "10015010", "花蓮縣" + words
                )
                (sent,) = [
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                ]
                looked_for = f"{subject} {words}"
                self.assertEqual(length, len(looked_for))
                fits = length == 256
                self.assertEqual(
                    looked_for if fits else subject, sent["query"]
                )

    def test_no_verified_area_keeps_topic_order_and_emits_notice(self):
        for topic in ("Tidal gauges", "潮位測站"):
            with self.subTest(topic=topic):
                reply = self.preferred_area_turn(topic, "10002040")
                self.assert_preference_order(reply, (0, 1, 2, 3, 4))
                self.assertIn(
                    "no_preferred_area_match",
                    [
                        item.get("code")
                        for item in reply["notice_details"]["notices"]
                    ],
                )

    preference_scores = (4.03, -3.75, -3.85, -3.90, -4.00)

    def preferred_area_turn(self, topic: str, match_code: str, message=""):
        outside = {"provenance": "geometry", "codes": ["10002040"]}
        inside = {"provenance": "geometry", "codes": [match_code]}
        unknown = {"provenance": "unknown"}
        metadata = {
            key: {"extent": extent}
            for key, extent in zip(
                IDS[:5],
                (outside, unknown, outside, inside, inside),
                strict=True,
            )
        }
        with patch.object(
            catalog, "read_facet_bundle", return_value=facet_bundle(metadata)
        ):
            self.fixture = ConversationHTTPFixture(self)
            self.backend = self.fixture.backend
            self.backend.plan = {**PLAN, "kind": "refine", "topic": topic}
            self.backend.retrieval = report(None, count=5)
            for row in self.backend.retrieval["results"]:
                row["title"] = topic
            self.score(self.preference_scores)
            if message:
                self.backend.plan["kind"] = "new_search"
                return self.turn(message, top_k=5)
            return self.turn(
                topic,
                state={"topic": topic, "place": TAIPEI_PREFERENCE},
                top_k=5,
            )

    def assert_preference_order(
        self, reply: dict[str, Any], order: Sequence[int]
    ):
        search = reply["search"]
        self.assertEqual(
            TAIPEI_PREFERENCE, search["applied_conditions"]["place"]
        )
        self.assertEqual(4, search["relevant_count"])
        self.assertEqual(
            [IDS[i] for i in order],
            [card["dataset_id"] for card in search["cards"]],
        )
        self.assertEqual(
            [self.preference_scores[i] for i in order], search["rerank_scores"]
        )

    def test_relevant_unknown_survives_candidate_truncation(self):
        fixture = ConversationHTTPFixture(self, rerank_candidates=2)
        fixture.backend.plan = {
            **PLAN,
            "topic": "雨量",
            "roles": {"北部": "include"},
        }
        fixture.backend.retrieval = report(
            "雨量", 3, conditions={"place": "region:北部"}
        )
        original = fixture.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                return rank_scores([3.0, -13.0, -14.0])
            return await original(operation, payload, timeout)

        with (
            patch.object(fixture.backend, "call", side_effect=call),
            patch.object(FacetLabels, "supports_place", True),
        ):
            response = fixture.turn(query="找雨量，只限北部", top_k=2)
        self.assertEqual(200, response.status_code, response.text)
        search = response.json()["search"]
        self.assertIn(IDS[0], [card["dataset_id"] for card in search["cards"]])
        self.assertEqual(1, search["relevant_count"])

    def test_committed_preference_ranks_areas_before_optional_facet_preload(
        self,
    ):
        metadata = {
            IDS[0]: {
                "extent": {"provenance": "geometry", "codes": ["10002040"]}
            },
            IDS[1]: {"extent": {"provenance": "unknown"}},
            IDS[2]: {
                "extent": {"provenance": "geometry", "codes": ["10015010"]}
            },
        }
        read_attempted = threading.Event()

        def unavailable_facets(settings: Settings):
            read_attempted.set()
            raise OSError("facet fixture unavailable")

        with (
            patch(
                "depositarai.api.shared.catalog.read_facet_bundle",
                side_effect=unavailable_facets,
            ),
            patch(
                "depositarai.api.shared.catalog.sealed_bundle",
                return_value=Mock(condition_metadata=metadata),
            ),
        ):
            fixture = ConversationHTTPFixture(self)
            fixture.backend.plan = {
                **PLAN,
                "kind": "refine",
                "topic": "河川水質",
            }
            fixture.backend.retrieval = report("花蓮 河川水質", 3)
            for row in fixture.backend.retrieval["results"]:
                row["title"] = "河川水質"
            self.backend = fixture.backend
            self.score([4, 3, 2.9])
            self.assertTrue(read_attempted.wait(2))
            response = fixture.turn(
                query="改找河川水質",
                state={"topic": "河川水質", "place": "prefer:10015"},
                top_k=3,
            )
        self.assertEqual(200, response.status_code, response.text)
        reply = response.json()
        self.assertEqual("prefer:10015", reply["state"]["place"])
        # The verified match can pass a close unknown card but stays
        # behind the stronger out-of-area card.
        self.assertEqual(
            [IDS[0], IDS[2], IDS[1]],
            [card["dataset_id"] for card in reply["search"]["cards"]],
        )


# Area keys pair a mode with a county code, so name the code once.
TAIPEI_CITY = "10015"
TAIPEI_PREFERENCE = f"prefer:{TAIPEI_CITY}"
