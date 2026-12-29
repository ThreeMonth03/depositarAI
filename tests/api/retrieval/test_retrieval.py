"""Protect retrieval, filters and reranking without HTTP or models."""

import asyncio
import contextlib
import copy
import dataclasses
import json
import time
import unicodedata
import unittest
from collections.abc import Mapping, Sequence
from math import ceil
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from depositarai.api import backend_operations
from depositarai.api.retrieval import candidates
from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.cards import (
    ColumnQuery,
    _distinct_first,
    _keep_map_candidates,
    render_cards,
)
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.pins import catalog_time
from depositarai.api.retrieval.ranking import ordered_rows, ranking_calls
from depositarai.api.retrieval.relevance import relevance_cutoff
from depositarai.api.retrieval.rerank import rank_when_free
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.retrieval.schemas import (
    Conditions,
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.api.retrieval.search_run import SearchRun
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    LocalBackend,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.session_cache import SIZES
from depositarai.catalog.search_terms import column_words
from depositarai.reranker.contract import (
    DEADLINE_HEADER,
    LOCK_WAIT_S,
    MODEL_REVISION,
    REQUEST_DEADLINE_S,
    rank_scores,
)
from depositarai.reranker.model import INFERENCE_BATCH_SIZE
from depositarai.transport.http import HTTPRequest
from depositarai.website_backend.public_models import PublicCard
from tests.support.dataset_fixtures import (
    CONDITIONS,
    IDS,
    RetrievalFixture,
    browse_bundle,
    condition_parts,
    csv_context,
    formats,
    ranked_with_digests,
    report,
    result,
)
from tests.support.web_support import plain_search

CSV = {"formats": {"include": ["CSV"]}}
# All tests share this session, so it must outlast a slow run of the suite.
SESSION = ScoreCacheSessionKey(
    "d" * 64, int(time.time() * 1000) + 24 * 3_600_000
)


@contextlib.contextmanager
def _clock(seconds: Sequence[float]):
    """One clock for the whole request and for the ranking inside it."""
    clock = SimpleNamespace(monotonic=lambda: seconds[0])
    with (
        patch("depositarai.api.retrieval.search_run.time", clock),
        patch("depositarai.api.retrieval.rerank.time", clock),
    ):
        yield


def _page(
    scores: Sequence[float],
    *,
    size: int = 10,
    exact: Sequence[str] = (),
    states: Sequence[str] = (),
    place: str | None = None,
    copies: int = 0,
    rerank: bool = True,
):
    request = RetrievalRequest(
        query="shoreline", top_k=size, conditions=Conditions(place=place)
    )
    settings = Settings(
        "a" * 40, "b" * 64, Path("/catalog"), Path("/key"), True
    )
    run = SearchRun(None, settings, request, "test", 0, False)
    rows = [result(i, 1.0) for i in range(1, len(scores) + 1)]
    keys = [row["dataset_id"] for row in rows]
    for row in rows[:copies]:
        row["presentation"] = {"duplicate_key": "a" * 64}
    if rerank:
        floor = relevance_cutoff(max(scores))
        run.result.update(
            rerank_status="applied",
            _scores=dict(zip(keys, scores, strict=True)),
            _relevant={
                k for k, s in zip(keys, scores, strict=True) if s >= floor
            },
            rerank_relevance_cutoff=floor,
        )
    if states:
        run.result["_condition_states"] = dict(zip(keys, states, strict=True))
        run.result["_condition_parts"] = {
            k: {"place" if place else "time": s}
            for k, s in zip(keys, states, strict=True)
        }
    render_cards(
        run,
        ValidatedSearch(tuple(rows), ""),
        20,
        SearchHints("shoreline", exact),
        FacetLabels(settings),
    )
    return run.result, [card["dataset_id"] for card in run.result["cards"]]


class ConditionTieTests(unittest.TestCase):
    def test_verified_ids_lead_or_reserve_places_without_reranking(self):
        ids = [result(i, 1.0)["dataset_id"] for i in (3, 4)]
        for count in (1, 2):
            with self.subTest(count=count):
                _, shown = _page(
                    [1.0] * 4, size=2, exact=ids[:count], rerank=False
                )
                self.assertEqual(shown[:count], ids[:count])

    def test_two_verified_ids_keep_their_weak_scores(self):
        exact = [result(i, 1.0)["dataset_id"] for i in (21, 22)]
        page, ids = _page([2.0] * 20 + [-15, -16], size=20, exact=exact)
        self.assertEqual(exact, ids[-2:])
        self.assertEqual(18, page["relevant_count"])
        self.assertEqual([-15, -16], page["rerank_scores"][-2:])
        states = ["match"] * 20 + ["unknown", "match"]
        _, ids = _page([2.0] * 20 + [-15, -16], exact=exact, states=states)
        self.assertNotIn(exact[0], ids)
        self.assertIn(exact[1], ids)

    def test_three_verified_ids_keep_their_places_on_a_small_page(self):
        exact = [result(i, 1.0)["dataset_id"] for i in (20, 21, 22)]
        page, ids = _page([2.0] * 19 + [-12, -15, -16], exact=exact)
        self.assertEqual(exact, ids[-3:])
        self.assertEqual(7, page["relevant_count"])

    def test_confirmed_tie_at_21(self):
        states = ["match"] * 8 + ["unknown"] * 12 + ["match"]
        page, ids = _page([2.0] * 8 + [0.0] * 13, states=states)
        self.assertEqual(result(21, 1.0)["dataset_id"], ids[8])
        self.assertEqual(9, page["condition_counts"]["match"])

    def test_ten_copies_leave_room_for_nine_other_cards(self):
        page, ids = _page([2.0] * 20, copies=10)
        expected = [result(i, 1.0)["dataset_id"] for i in (1, *range(11, 20))]
        self.assertEqual(expected, ids)
        self.assertEqual(10, page["relevant_count"])

    def test_copies_stay_with_their_relevance_and_condition_group(self):
        _, ids = _page([2.0] * 3 + [-12] * 4, size=4, copies=4)
        expected = [result(i, 1.0)["dataset_id"] for i in (1, 2, 3, 4)]
        self.assertEqual(expected, ids)
        _, ids = _page(
            [2.0] * 5,
            size=3,
            copies=3,
            states=["match", "match", "unknown", "match", "unknown"],
        )
        expected = [result(i, 1.0)["dataset_id"] for i in (1, 4, 2)]
        self.assertEqual(expected, ids)

    def test_copies_in_different_map_groups_each_get_a_representative(self):
        rows = [
            {"dataset_id": key, "presentation": {"duplicate_key": copy_key}}
            for key, copy_key in zip("abc", "xxy", strict=True)
        ]
        parts = {
            "a": {"place": "match"},
            "b": {"place": "unknown"},
            "c": {"place": "unknown"},
        }
        result = {"_condition_parts": parts}
        self.assertEqual(rows, _distinct_first(rows, result))

    def test_map_exchange_leaves_a_strong_card_for_load_more(self):
        states = ["match"] * 19 + ["unknown"]
        scores = [2 - 0.4 * i for i in range(10)] + [-12] * 10
        page, ids = _page(scores, states=states, place="county:63000")
        self.assertEqual(9, page["relevant_count"])
        self.assertTrue(page["more_relevant"])
        self.assertEqual(result(20, 1.0)["dataset_id"], ids[-1])
        full, expanded = _page(
            scores, size=20, states=states, place="county:63000"
        )
        self.assertEqual(ids[:9], expanded[:9])
        self.assertEqual(result(10, 1.0)["dataset_id"], expanded[9])
        self.assertEqual(10, full["relevant_count"])
        self.assertNotIn("more_relevant", full)
        weak, _ = _page(
            [2.0] * 9 + [-12] * 11, states=states, place="county:63000"
        )
        self.assertFalse(weak["more_relevant"])

    def test_map_can_still_represent_a_place_after_rank_twenty(self):
        states = ["match"] * 20 + ["unknown"]
        _, ids = _page([2.0] * 20 + [-12], states=states, place="county:63000")
        self.assertEqual(result(21, 1.0)["dataset_id"], ids[-1])

    def test_map_exchange_keeps_relevant_cards_before_reserved_weak_ids(self):
        exact = [result(i, 1.0)["dataset_id"] for i in (4, 5)]
        page, ids = _page(
            [2.0, 1.8, 1.6, -12, -15],
            states=["match", "match", "unknown", "match", "match"],
            size=4,
            place="county:63000",
            exact=exact,
        )
        self.assertEqual(2, page["relevant_count"])
        self.assertEqual(result(3, 1.0)["dataset_id"], ids[1])
        self.assertEqual(exact, ids[2:])

    def test_reserved_map_match_already_represents_the_other_group(self):
        exact = [result(i, 1.0)["dataset_id"] for i in (3, 4)]
        page, ids = _page(
            [4.0, 2.0, -15.0],
            size=2,
            states=["unknown", "match", "match"],
            place="county:63000",
            exact=exact,
        )
        self.assertEqual([result(1, 1.0)["dataset_id"], exact[0]], ids)
        self.assertEqual(1, page["condition_counts"]["unknown"])

    def test_a_map_keeps_both_groups_when_the_page_has_room(self):
        rows = [{"dataset_id": key} for key in "abc"]
        parts = {
            "a": {"place": "match"},
            "b": {"place": "match"},
            "c": {"place": "unknown"},
        }
        for count, expected in ((1, "a"), (2, "ac"), (3, "abc")):
            page = _keep_map_candidates(rows, parts, count)
            self.assertEqual(list(expected), [r["dataset_id"] for r in page])
        self.assertEqual(rows[:2], _keep_map_candidates(rows[:2], parts, 2))
        self.assertFalse(_keep_map_candidates([], {}, 2))

    def test_a_match_wins_a_tie_at_the_band_boundary(self):
        rows = [{"dataset_id": "a"}, {"dataset_id": "b"}]
        result = {
            "_scores": {"a": 0.30, "b": 0.0},
            "_condition_states": {"a": "unknown", "b": "match"},
        }
        self.assertEqual(ordered_rows(rows, result), rows[::-1])

    def test_verified_conditions_break_only_close_ties(self):
        for topic in ("Tidal gauges", "潮位測站"):
            with self.subTest(topic=topic):
                rows = [
                    {"dataset_id": key, "title": f"{topic} {key}"}
                    for key in "abcd"
                ]
                match = dict.fromkeys(("place", "time", "formats"), "match")
                result = {
                    "_scores": {"a": 2.5, "b": 2.3, "c": 2.1, "d": -1.5},
                    "_relevant": set("abcd"),
                    "_condition_states": dict.fromkeys("bcd", "match")
                    | {"a": "unknown"},
                    "_condition_parts": dict.fromkeys("bcd", match)
                    | {"a": dict.fromkeys(match, "unknown")},
                }
                # c is close to b only. It cannot chain past a via b.
                self.assertEqual(
                    list("bacd"),
                    [row["dataset_id"] for row in ordered_rows(rows, result)],
                )


class ConditionSchemaTests(unittest.IsolatedAsyncioTestCase):
    def test_malformed_format_groups_are_validation_errors(self):
        for value in (
            {"mode": "all", "include": None, "exclude": []},
            {"mode": "all", "include": 3, "exclude": []},
            {"mode": "all", "include": True, "exclude": []},
            {"mode": "bogus", "include": ["CSV"], "exclude": []},
            {"mode": "any", "include": [], "exclude": []},
            {"mode": "any", "include": ["CSV"], "exclude": ["CSV"]},
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                Conditions.model_validate({"formats": value})
        single = Conditions.model_validate(
            {"formats": {"mode": "all", "include": ["CSV"], "exclude": []}}
        )
        self.assertEqual(single.formats.mode, "any")

    def test_zero_count_facets_and_alternatives_use_both_sides(self):
        group = {"include": ["bay"], "exclude": ["hill"]}
        reply = plain_search().model_dump()
        reply["applied_conditions"] = {"publisher": group}
        reply["facets"] = {"publisher": [{"selected": 1, "count": 0}]}
        reply["alternatives"] = {"publisher": ["city"]}
        parsed = RetrievalResponse.model_validate(reply)
        self.assertEqual(parsed.facets["publisher"][0].value, "hill")

        for label in ("bay", "hill"):
            with self.subTest(label=label):
                reply["facets"] = {"publisher": [{"value": label, "count": 0}]}
                RetrievalResponse.model_validate(reply)
                reply["facets"] = {}
                reply["alternatives"] = {"publisher": [label]}
                with self.assertRaisesRegex(
                    ValidationError, "invalid catalog alternatives"
                ):
                    RetrievalResponse.model_validate(reply)
                reply["alternatives"] = {"publisher": ["city"]}

    async def test_cards_name_exactly_the_applied_conditions(self):
        engine = RetrievalEngine(
            RetrievalFixture(),
            Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"), True),
        )
        result = await engine.search(
            RetrievalRequest(query="氣候", conditions=CSV), "test"
        )
        RetrievalResponse.model_validate(result)
        plain = await engine.search(RetrievalRequest(query="氣候"), "test")
        RetrievalResponse.model_validate(plain)
        for source, change in (
            (result, {"condition_parts": {}}),
            (result, {"condition_parts": {"time": "match"}}),
            (
                result,
                {"condition_parts": {"time": "match", "formats": "match"}},
            ),
            (
                result,
                {"condition_status": "not_checked", "condition_parts": {}},
            ),
            (
                plain,
                {"condition_status": "match", "condition_parts": {}},
            ),
            (
                plain,
                {
                    "condition_status": "match",
                    "condition_parts": {"formats": "match"},
                },
            ),
        ):
            with self.subTest(change=change):
                tampered = copy.deepcopy(source)
                tampered["cards"][0].update(change)
                with self.assertRaises(ValidationError):
                    RetrievalResponse.model_validate(tampered)


class RetrievalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = RetrievalFixture()
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/key"), True
        )
        self.engine = RetrievalEngine(self.backend, self.settings)

    async def search(self, **request: Any):
        result = await self.engine.search(
            RetrievalRequest(query="氣候", **request), "test", SESSION
        )
        RetrievalResponse.model_validate(result)
        return result

    async def test_search_without_a_backend_reports_unavailable(self):
        self.engine = RetrievalEngine(None, self.settings)
        result = await self.search()
        self.assertEqual("unavailable", result["status"])
        self.assertEqual(["retrieval_unavailable"], result["warnings"])

    async def test_withdrawals_at_each_stage_of_a_search(self):
        def listed(*ids):
            return SimpleNamespace(ids=frozenset(ids))

        self.backend.rerank = rank_scores([1, 2, 3, 4, 5])
        await self.search(conditions=CSV)
        self.backend.calls.clear()
        with patch.object(
            candidates,
            "withdrawals",
            side_effect=[
                listed(IDS[0]),
                listed(IDS[0]),
                listed(*IDS[:2]),
                listed(*IDS[:2]),
            ],
        ):
            self.backend.states.pop(IDS[0])
            self.backend.rerank = rank_scores([1, 2, 3])
            result = await self.search(conditions=CSV)
        recall, checked, ranked = self.backend.calls
        self.assertEqual([IDS[0]], recall[1]["withdrawn"])
        self.assertEqual(IDS[1:5], checked[1]["ids"])
        self.assertEqual(3, len(ranked[1]["passages"]))
        self.assertEqual(3, result["candidate_count"])

    async def test_a_withdrawal_invalidates_a_failed_ranking(self):
        empty = SimpleNamespace(ids=frozenset())
        changed = SimpleNamespace(ids=frozenset({IDS[0]}))
        self.backend.rerank = BackendFailure("unavailable")
        with patch.object(
            candidates,
            "withdrawals",
            side_effect=[empty, empty, changed, changed],
        ):
            result = await self.search()
        self.assertEqual("unavailable", result["status"])
        self.assertFalse(result["cards"])

    async def test_a_withdrawal_during_ranking_stops_the_reply(self):
        empty = SimpleNamespace(ids=frozenset())
        changed = SimpleNamespace(ids=frozenset({IDS[0]}))
        with patch.object(
            candidates,
            "withdrawals",
            side_effect=[empty, empty, empty, changed],
        ):
            result = await self.search()
        self.assertEqual("unavailable", result["status"])
        self.assertFalse(result["cards"])

    async def test_recall_keeps_exact_ids_and_reports_a_missing_vector_search(
        self,
    ):
        self.backend.retrieval = {**report("氣候"), "vector_fallback": True}
        response = await self.engine.search(
            RetrievalRequest(query="氣候"),
            "test",
            hints=SearchHints(
                exact_ids=IDS[:1], exclude_version=lambda _: False
            ),
        )
        self.assertEqual(IDS[:1], self.backend.calls[0][1]["exact_ids"])
        self.assertIn("vector_recall_unavailable", response["warnings"])
        self.assertEqual(5, response["candidate_count"])

    async def test_a_ranking_programming_error_is_not_a_model_outage(self):
        self.backend.rerank = RuntimeError("broken adapter")
        with self.assertRaises(RuntimeError):
            await self.search()

    async def test_the_map_shows_an_unconfirmed_place_beside_a_match(self):
        self.backend.rerank = rank_scores([2, 1, 0, -1, -2])
        self.backend.states = dict.fromkeys(IDS[:5], "match")
        self.backend.states[IDS[4]] = "unknown"
        result = await self.search(
            top_k=2, conditions={"place": "county:63000"}
        )
        self.assertEqual(
            ["match", "unknown"],
            [card["condition_status"] for card in result["cards"]],
        )

    async def test_filter_before_rerank_top_k_and_no_model_selection(self):
        self.backend.retrieval = report("氣候", count=3, conditions=CONDITIONS)
        self.backend.states = {
            IDS[0]: "unknown",
            IDS[1]: "match",
            IDS[2]: "match",
        }
        self.backend.rerank["order"] = [2, 1, 0]
        result = await self.search(
            top_k=2,
            conditions={"time": {"start": "2025-01-01", "end": "2025-12-31"}},
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["candidate_count"], 3)
        self.assertEqual(
            result["condition_counts"],
            {"match": 2, "unknown": 1, "outside": 0, "not_checked": 0},
        )
        self.assertEqual(
            [c["dataset_id"] for c in result["cards"]], [IDS[2], IDS[1]]
        )
        self.assertEqual(
            [c["condition_status"] for c in result["cards"]],
            ["match", "match"],
        )
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            ["retrieve", "condition_states", "rerank"],
        )
        self.assertEqual(self.backend.calls[0][1]["top_k"], 20)
        self.assertEqual(self.backend.calls[0][1]["conditions"], CONDITIONS)
        self.assertEqual(result["filter_scope"], "index_prefilter")
        self.assertEqual(len(self.backend.calls[2][1]["passages"]), 3)
        self.assertNotIn("_condition_states", result)

    async def test_response_omits_retired_answer_and_planning_fields(self):
        for retrieval in (
            None,
            report("氣候", count=0),
            BackendFailure("PRIVATE"),
        ):
            with self.subTest(retrieval=type(retrieval).__name__):
                self.backend.retrieval = retrieval
                result = await self.search()
                self.assertEqual(result["api_version"], "1")
                old = {**result, "api_version": "1-draft"}
                self.assertEqual(
                    RetrievalResponse.model_validate(old).api_version, "1"
                )
                self.assertTrue(
                    {"answer", "planning_status", "clarification"}.isdisjoint(
                        result
                    )
                )

    async def test_server_owned_candidate_count_and_top_k(self):
        result = await self.search(top_k=2)
        self.assertEqual(self.backend.calls[0][1]["top_k"], 20)
        self.assertEqual(self.backend.calls[0][1]["conditions"], {})
        self.assertEqual(result["filter_scope"], "none")
        self.assertEqual(
            [c["dataset_id"] for c in result["cards"]], [IDS[4], IDS[3]]
        )
        self.assertEqual([c["rank"] for c in result["cards"]], [1, 2])
        self.assertEqual(
            result["cards"][0]["url"], report("氣候")["results"][4]["url"]
        )
        payload = self.backend.calls[1][1]
        self.assertEqual(set(payload), {"query", "passages"})
        self.assertNotIn(IDS[0], str(payload))
        self.assertNotIn("https://", str(payload))
        self.backend.calls.clear()
        await self.search(top_k=20)
        self.assertEqual(self.backend.calls[0][1]["top_k"], 40)

    async def test_card_coverage_is_required_and_preserved_after_reranking(
        self,
    ):
        self.backend.retrieval = report("氣候", count=5)
        coverage = {"start": "2024-2", "end": None, "status": "partial"}
        self.backend.retrieval["results"][4]["temporal_coverage"] = coverage
        result = await self.search(top_k=1)
        self.assertEqual(result["cards"][0]["dataset_id"], IDS[4])
        self.assertEqual(result["cards"][0]["temporal_coverage"], coverage)
        for mutation in (None, "missing", {**coverage, "status": "complete"}):
            malformed = copy.deepcopy(result)
            if mutation == "missing":
                del malformed["cards"][0]["temporal_coverage"]
            else:
                malformed["cards"][0]["temporal_coverage"] = mutation
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(ValueError),
            ):
                RetrievalResponse.model_validate(malformed)

    async def test_period_verdict_describes_only_verified_overlap(self):
        conditions = {"time": {"start": "2015", "end": "2020"}}
        self.backend.retrieval = report("氣候", count=5, conditions=conditions)
        rows = self.backend.retrieval["results"]
        for row, (start, end) in zip(
            rows,
            [
                ("2015", "2020"),
                ("2018-03-01", "2018-03-01"),
                ("1990", "2024"),
                ("2020-12-31", "2024"),
                ("2018", None),
            ],
            strict=True,
        ):
            row["temporal_coverage"] = {
                "start": start,
                "end": end,
                "status": "complete" if end else "partial",
            }
        result = await self.search(conditions=conditions)
        self.assertEqual(
            [None, "partial", "covers", "inside", None],
            [card.get("time_relation") for card in result["cards"]],
        )
        for card in result["cards"]:
            public = PublicCard.model_validate(card).model_dump(
                exclude_unset=True
            )
            self.assertEqual(
                card.get("time_relation"), public.get("time_relation")
            )
        rows[2]["temporal_coverage"]["source"] = "title"
        rows[3]["temporal_coverage"] = {
            "start": None,
            "end": "2018",
            "status": "partial",
        }
        result = await self.search(conditions=conditions)
        self.assertEqual(
            [None, None, None, "inside", None],
            [card.get("time_relation") for card in result["cards"]],
        )

    def test_column_matches_keep_letters_and_marks(self):
        columns = ["cafè", "cafe\u0301", "हिन्दी", "हिंदी", "Ελληνικά"]
        self.assertEqual(column_words("हिन्दी"), ("हिन्दी",))
        self.assertEqual(column_words("水溫PM2.5"), ("水溫", "PM2.5"))
        for query, index in (("café", 1), ("हिन्दी", 2), ("ΕΛΛΗΝΙΚΆ", 4)):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            self.assertEqual(match.matches(columns), [index])

    def test_column_words_preserve_codes_and_original_headers(self):
        columns = ["waterTempC", "pH", "PM2.5", "PM10", "水溫"]
        for query, expected in (
            ("water temperature", [0]),
            ("water temperature 水溫", [4]),
            ("pH PM2.5", [1, 2]),
            ("p h pm 2 5", []),
        ):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            self.assertEqual(expected, match.matches(columns))

    def test_current_words_reserve_places_before_the_topic(self):
        topic = RetrievalRequest(query="water temperature", query_zh="水溫")
        columns = ["水溫", "waterTempC", "station", "station [id]", "depth"]
        for literal, expected in (
            ("station", [1, 2, 3]),
            ("station depth", [2, 3, 4]),
            ("depth", [0, 1, 4]),
            ("CSV only", [0, 1]),
        ):
            with self.subTest(literal=literal):
                self.assertEqual(
                    expected,
                    ColumnQuery(literal, topic, saved=topic).matches(columns),
                )

    async def test_column_phrases_use_the_search_translation(self):
        for request, literal, headers, expected in (
            (
                RetrievalRequest(
                    query="溶氧", query_en=["dissolved oxygen", "DO"]
                ),
                "找溶氧資料",
                ["oxygen", "DO", "溶氧 (mg/L)", "Dissolved oxygen [mg/L]"],
                [2, 3],
            ),
            (
                RetrievalRequest(query="water level", query_zh="水位"),
                "Which files have water level?",
                ["level", "水位(公尺)", "Water_Level [m]"],
                [1, 2],
            ),
            (
                RetrievalRequest(query="細懸浮微粒", query_en=["PM2.5"]),
                "找細懸浮微粒",
                ["PM2", "PM2.5_flag", "PM2.5 [μg/m3]"],
                [2],
            ),
            (
                RetrievalRequest(query="PM2 5"),
                "找ＰＭ２．５測量值",
                ["PM2", "PM2.5_flag", "PM2.5 [μg/m3]"],
                [2],
            ),
        ):
            with self.subTest(literal=literal):
                self.backend.calls.clear()
                self.backend.retrieval = report(request.query)
                row = self.backend.retrieval["results"][4]
                row["resource_context"] = [
                    csv_context(row["url"], IDS[6], "sample.csv", headers)
                ]
                result = await self.engine.search(
                    request, "test", hints=SearchHints(literal_query=literal)
                )
                self.assertEqual("ok", result["status"], result["warnings"])
                card = PublicCard.model_validate(result["cards"][0])
                (file,) = card.resource_context
                self.assertEqual(expected, file.matching_columns)
                self.assertEqual(headers, file.columns)

    def test_longer_chinese_header_beats_its_parts(self):
        for query, headers in (
            ("各縣市人口密度資料", ["縣市", "人口", "密度", "人口密度"]),
            ("找地下水位資料", ["地下", "水位", "下水", "地下水位"]),
        ):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            self.assertEqual([3], match.matches(headers))

    def test_units_belong_to_their_written_codes(self):
        for query in ("DO in mg/L", "找DO（mg/L）資料", "DO [mg/L]"):
            match = ColumnQuery(query, RetrievalRequest(query=query))
            headers = ["DO (mg)", "DO (mg/L)", "DO (L)"]
            self.assertEqual([1], match.matches(headers))
            self.assertEqual([], match.matches([headers[0], headers[2]]))

        query = "DO in mg/L and TP in mg"
        match = ColumnQuery(query, RetrievalRequest(query=query))
        self.assertEqual(
            [1, 2],
            match.matches(["DO (mg)", "DO (mg/L)", "TP (mg)", "TP (mg/L)"]),
        )
        self.assertEqual([], match.matches(["DO (mg)", "TP (mg/L)"]))
        self.assertEqual([], match.matches(["DO (mg/L/s)", "TP (mg/m)"]))

    def test_column_evidence_excludes_units_and_weak_words(self):
        for query, headers, expected in (
            ("Do you have a file?", ["DO", "chlorophyll-a", "file"], None),
            ("a and the", ["A", "and", "the"], None),
            ("if there will be", ["if", "there", "will", "be"], None),
            ("Do you have DO?", ["DO (%)", "DO (mg/L)"], None),
            ("TP [mg/L]", ["TP (mg/L)", "TP [%]"], [0]),
            ("WS [cm]", ["WS (m)", "WS (cm)"], [1]),
            ("DO (mg/L)", ["DO (mg/l)", "DO (mg/L)"], [1]),
            ("chlorophyll b", ["chlorophyll-a"], None),
            (
                "When was water level recorded?",
                ["recorded", "water level"],
                [1],
            ),
            ("Where is it?", ["SST [s]", "it", "is"], None),
            (
                "leaf area index",
                [
                    "index",
                    "leaf area",
                    "Leaf Area Index",
                    "leaf_area_index [m2]",
                ],
                [2, 3],
            ),
            (
                "water temperature",
                ["temperature", "water_temperature", "Water Temperature [°C]"],
                [1, 2],
            ),
            ("pH", ["pH", "pH (1)", "pH [1]", "pH [2]"], [0, 1, 2]),
            ("mg/L", ["oxygen [mg/L]", "depth (mg/L)"], None),
            ("DO in mg/L", ["DO (%)", "DO [mg/L]"], [1]),
            ("chlorophyll a", ["chlorophyll-b", "chlorophyll-a"], [1]),
            (
                "peak wind speed",
                ["speed", "wind", "wind speed", "Peak_wind_speed (km/h)"],
                [3],
            ),
            ("water quality", ["water", "water_depth", "water quality"], [2]),
        ):
            with self.subTest(query=query):
                match = ColumnQuery(query, RetrievalRequest(query=query))
                self.assertEqual(expected or [], match.matches(headers))

    async def test_matching_columns_stay_with_their_csv(self):
        query = "河川水質 Station Temperature depth"
        self.backend.retrieval = report(query, count=5)
        row = self.backend.retrieval["results"][4]
        columns = [
            ["Station_ID", "depth (m)", "Temperature", "Water", "水質指標"],
            ["河川編號", "station", "stationary"],
            ["日期", "stationary"],
        ]
        row["resource_context"] = [
            csv_context(row["url"], identifier, name, headers)
            for identifier, name, headers in zip(
                IDS[4:7],
                ["a.csv", "b.csv", "c.csv"],
                columns,
                strict=True,
            )
        ]
        row["resource_context"][0].update(
            csv_layout={
                "encoding": "utf-8-sig",
                "separator": ",",
                "column_count": 22,
                "header_line": 4,
                "positions": [1, 2, 20, 21, 22],
                "certain": True,
            },
            one_row="Each row represents a sample.",
        )
        result = await self.engine.search(
            RetrievalRequest(query=query, top_k=1), "test"
        )
        card = RetrievalResponse.model_validate(result).cards[0]
        self.assertEqual(
            [[1, 2], [1], None],
            [entry.matching_columns for entry in card.resource_context],
        )
        self.assertEqual(
            columns, [entry.columns for entry in card.resource_context]
        )
        public = PublicCard.model_validate(card.model_dump()).model_dump(
            exclude_unset=True
        )
        self.assertEqual(
            result["cards"][0]["resource_context"], public["resource_context"]
        )
        self.assertNotIn("matching_columns", row["resource_context"][0])
        for bad in ([], [0, 1, 2, 3], [0, 0], [1, 0], [-1], [5]):
            item = copy.deepcopy(result)
            item["cards"][0]["resource_context"][0]["matching_columns"] = bad
            with self.assertRaises(ValidationError):
                RetrievalResponse.model_validate(item)

    async def test_files_of_the_year_survive_reranking_and_fallback(self):
        conditions = {"time": {"start": "2023", "end": "2023"}}
        self.backend.retrieval = report("氣候", count=5, conditions=conditions)
        row = self.backend.retrieval["results"][4]
        names = ["氣候_2021.csv", "氣候_2023.csv", "氣候_2022-2024.csv"]
        row["resource_context"] = [
            csv_context(row["url"], key, name, ["時間", "氣候"])
            for key, name in zip(IDS[4:7], names, strict=True)
        ]
        for ranking in (self.backend.rerank, BackendFailure("unavailable")):
            self.backend.rerank = ranking
            search = await self.search(conditions=conditions)
            card = next(
                item
                for item in search["cards"]
                if item["dataset_id"] == IDS[4]
            )
            public = PublicCard.model_validate(card)
            # An open page of the last version refuses previews out of order.
            self.assertEqual(
                names, [file.name for file in public.resource_context]
            )
            self.assertEqual([1], public.resource_context[1].matching_columns)
            self.assertEqual(
                names[1:], [file.name for file in public.matched_resources]
            )

    async def test_resource_context_survives_rerank_and_fallback(self):
        self.backend.retrieval = report("氣候", count=5)
        row = self.backend.retrieval["results"][4]
        context = {
            "resource_id": IDS[6],
            "name": "Climate report",
            "format": "PDF",
            "url": row["url"] + "/resource/" + IDS[6],
            "columns": [],
            "excerpt": "Measured temperature and precipitation.",
        }
        row["resource_context"] = [context]
        result = await self.search(top_k=1)
        self.assertEqual(result["cards"][0]["dataset_id"], IDS[4])
        self.assertEqual(result["cards"][0]["resource_context"], [context])
        self.assertIn(
            "PDF excerpt: " + context["excerpt"],
            self.backend.calls[1][1]["passages"][4],
        )
        for mutation in (
            None,
            "missing",
            [{**context, "columns": ["invented"]}],
        ):
            malformed = copy.deepcopy(result)
            if mutation == "missing":
                del malformed["cards"][0]["resource_context"]
            else:
                malformed["cards"][0]["resource_context"] = mutation
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(ValueError),
            ):
                RetrievalResponse.model_validate(malformed)
        self.backend.rerank = BackendTimeout("PRIVATE")
        fallback = await self.search(top_k=5)
        self.assertEqual(fallback["rerank_status"], "fallback")
        self.assertEqual(fallback["cards"][4]["resource_context"], [context])
        self.assertEqual(fallback["cards"][0]["resource_context"], [])

    async def test_disabled_reranking_uses_requested_bound_and_no_llm(self):
        self.engine = RetrievalEngine(
            self.backend,
            dataclasses.replace(self.settings, rerank_enabled=False),
        )
        self.backend.retrieval = report("氣候", count=1)
        result = await self.search(top_k=1)
        self.assertEqual([c[0] for c in self.backend.calls], ["retrieve"])
        self.assertEqual(self.backend.calls[0][1]["top_k"], 1)
        self.assertEqual(result["rerank_status"], "disabled")
        self.assertEqual(result["cards"][0]["condition_status"], "not_checked")

    async def test_rerank_failure_preserves_exact_original_cards(self):
        self.backend.rerank = BackendTimeout("PRIVATE")
        original = (await self.search())["cards"]
        for value, warning in (
            (BackendTimeout("PRIVATE"), "rerank_timeout"),
            (BackendFailure("PRIVATE"), "rerank_unavailable"),
            (None, "rerank_unavailable"),
            ({"error": "unavailable", "order": []}, "rerank_unavailable"),
            (
                {"order": [0, 1], "model_revision": MODEL_REVISION},
                "rerank_unavailable",
            ),
            (
                {"order": [0, 1, 2, 3, 4], "model_revision": "wrong"},
                "rerank_unavailable",
            ),
            (
                {
                    "order": [0, 1, 2, 3, 4],
                    "model_revision": MODEL_REVISION,
                    "url": "https://evil.invalid",
                },
                "rerank_unavailable",
            ),
        ):
            self.backend.rerank = value
            with self.assertLogs("depositarai.api.retrieval") as logs:
                result = await self.search()
            (line,) = (json.loads(row.getMessage()) for row in logs.records)
            self.assertEqual(
                ("retrieval_degraded", "rerank", "test"),
                (line["event"], line["stage"], line["request_id"]),
            )
            self.assertEqual(
                warning == "rerank_timeout", line["kind"] == "BackendTimeout"
            )
            self.assertNotIn("PRIVATE", str(line))
            self.assertEqual(result["cards"], original)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["ranking"], "opensearch-haystack-rrf")
            self.assertEqual(result["rerank_status"], "fallback")
            self.assertEqual(result["warnings"], [warning])
            self.assertNotIn("PRIVATE", str(result))

    async def test_a_broken_ranking_after_embedding_failure_keeps_keyword_hits(
        self,
    ):
        self.backend.retrieval = {**report("氣候"), "vector_fallback": True}
        for reply in (["broken"], {"error": "busy", "order": []}):
            self.backend.rerank = reply
            result = await self.search()
            self.assertEqual("ok", result["status"])
            self.assertEqual("fallback", result["rerank_status"])
            self.assertEqual(
                ["vector_recall_unavailable", "rerank_unavailable"],
                result["warnings"],
            )
            self.assertEqual(
                IDS[:5], [card["dataset_id"] for card in result["cards"]]
            )

    async def test_rerank_uses_normalized_query_and_all_candidates(self):
        query = "ＣＳＶ 氣候"
        self.backend.retrieval = report(query, count=3)
        self.backend.rerank["order"] = [2, 0, 1]
        result = await self.engine.search(
            RetrievalRequest(query=query, top_k=1), "test"
        )
        RetrievalResponse.model_validate(result)
        operation, payload, timeout = self.backend.calls[-1]
        self.assertEqual(operation, "rerank")
        self.assertEqual(payload["query"], "CSV 氣候")
        self.assertEqual(len(payload["passages"]), 3)
        self.assertIn("第 1 個氣候資料集", payload["passages"][0])
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, REQUEST_DEADLINE_S)
        self.assertEqual(result["candidate_count"], 3)
        self.assertEqual(result["cards"][0]["dataset_id"], IDS[2])
        self.assertEqual(len(result["cards"]), 1)

    async def test_calibrated_band_checks_the_floor_and_the_top_score(self):
        self.backend.retrieval = report("氣候", count=3)
        for scores, expected in (
            ([9.0, 1.0, 0.99], 2),
            ([-9.0, -10.0, -10.01], 2),
            ([-10.01, -11.0, -12.0], 0),
        ):
            with self.subTest(scores=scores):
                self.backend.rerank = rank_scores(scores)
                result = await self.engine.search(
                    RetrievalRequest(query="氣候", top_k=3), "test"
                )
                response = RetrievalResponse.model_validate(result)
                self.assertEqual(expected, response.relevant_count)
                self.assertEqual(scores, response.rerank_scores)
                self.assertNotIn(
                    "rerank_relevance_cutoff", response.model_dump()
                )

        self.backend.rerank = rank_scores([9.0, 1.0, 0.99])
        result = await self.engine.search(
            RetrievalRequest(query="氣候", top_k=3), "test"
        )
        for update in (
            {"relevant_count": 1},
            {"rerank_scores": [9.0, 0.99, 1.0]},
        ):
            with (
                self.subTest(update=update),
                self.assertRaisesRegex(
                    ValidationError, "rerank scores disagree with ranking"
                ),
            ):
                RetrievalResponse.model_validate({**result, **update})

    async def test_unique_exact_lookup_survives_a_low_reranker_score(self):
        for query, duplicate, expected in (
            ("Can you locate dataset-3?", False, IDS[2]),
            ("Show me «Coastal atlas».", False, IDS[2]),
            ("Can you locate dataset-30?", False, IDS[0]),
            ("Can you locate x-dataset-3?", False, IDS[0]),
            ("Compare dataset-1 with dataset-3", False, IDS[0]),
            ("Compare dataset-2 with dataset-3", False, IDS[0]),
            ("Show me «Coastal atlas».", True, IDS[0]),
        ):
            with self.subTest(query=query, duplicate=duplicate):
                self.backend.retrieval = report(query, count=3)
                rows = self.backend.retrieval["results"]
                rows[2]["title"] = "Coastal atlas"
                if duplicate:
                    rows[1]["title"] = rows[2]["title"]
                self.backend.rerank = rank_scores([2.0, -7.0, -18.0])
                result = await self.engine.search(
                    RetrievalRequest(query=query, top_k=2), "test"
                )
                search = RetrievalResponse.model_validate(result)
                self.assertEqual(expected, search.cards[0].dataset_id)
                self.assertEqual(
                    2 if expected == IDS[2] else 1, search.relevant_count
                )
                if expected == IDS[2]:
                    self.assertEqual([-18.0, 2.0], search.rerank_scores)

    async def test_title_coverage_controls_below_cutoff_promotion(self):
        title = "Coastal Habitat Survey Atlas"
        for query, pinned in (
            (f"{title} maps", True),
            (f"{title} winter maps", False),
        ):
            with self.subTest(query=query):
                self.backend.retrieval = report(query, count=2)
                self.backend.retrieval["results"][1]["title"] = title
                self.backend.rerank = rank_scores([3.0, -16.0])
                reply = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(
                    IDS[int(pinned)], reply["cards"][0]["dataset_id"]
                )
        for title, long_query in (
            ("Coastal Atlas", "Coastal Atlas winter habitat migration"),
            ("沿岸生態圖冊", "沿岸生態圖冊冬季候鳥遷徙"),
        ):
            for query, score, pinned in (
                (long_query, -16.0, False),
                (long_query, 1.0, False),
                (title, -16.0, True),
            ):
                with self.subTest(query=query, score=score):
                    self.backend.retrieval = report(query, count=2)
                    self.backend.retrieval["results"][1]["title"] = title
                    self.backend.rerank = rank_scores([3.0, score])
                    request = RetrievalRequest(query=query, top_k=2)
                    reply = await self.engine.search(request, "test")
                    self.assertEqual(
                        IDS[int(pinned)], reply["cards"][0]["dataset_id"]
                    )
                    self.assertEqual(
                        2 if pinned or score > 0 else 1,
                        reply["relevant_count"],
                    )

    async def test_longer_title_and_oldest_identical_record_keep_the_pin(self):
        for title, short, query in (
            (
                "Coastal Habitat Atlas",
                "Coastal Habitat",
                "Show me Coastal Habitat Atlas.",
            ),
            ("沿岸潮間帶生態圖冊", "潮間帶生態", "請找沿岸潮間帶生態圖冊"),
            ("潮間帶魚", "潮間帶", "請找潮間帶魚"),
        ):
            for other in (short, title):
                with self.subTest(query=query, other=other):
                    self.backend.retrieval = report(query, count=2)
                    first, second = self.backend.retrieval["results"]
                    first.update(
                        title=other, metadata_created="2026-05-10T00:00:00"
                    )
                    second.update(
                        title=title, metadata_created="2020-01-01T00:00:00Z"
                    )
                    self.backend.rerank = rank_scores([4.0, -15.0])
                    request = RetrievalRequest(query=query, top_k=2)
                    reply = await self.engine.search(request, "test")
                    self.assertEqual(IDS[1], reply["cards"][0]["dataset_id"])

    async def test_literal_title_beats_a_copy_with_the_search_wrapper(self):
        for title, query in (
            ("Coastal Habitat Atlas", "Find Coastal Habitat Atlas"),
            ("沿岸潮間帶生態圖冊", "請找沿岸潮間帶生態圖冊"),
            ("臺灣空氣品質", "請找台灣空氣品質"),
        ):
            with self.subTest(query=query):
                self.backend.retrieval = report(query, count=2)
                copy, original = self.backend.retrieval["results"]
                copy["title"], original["title"] = query, title
                self.backend.rerank = rank_scores([4.0, -15.0])
                result = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(IDS[1], result["cards"][0]["dataset_id"])

    async def test_title_ending_in_dataset_beats_the_shorter_title(self):
        for title, short, query in (
            (
                "Coastal Habitat Dataset",
                "Coastal Habitat",
                "Find Coastal Habitat Dataset",
            ),
            ("沿岸生態資料集", "沿岸生態", "沿岸生態資料集"),
        ):
            with self.subTest(query=query):
                self.backend.retrieval = report(query, count=2)
                first, second = self.backend.retrieval["results"]
                first["title"], second["title"] = short, title
                self.backend.rerank = rank_scores([4.0, -15.0])
                result = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(IDS[1], result["cards"][0]["dataset_id"])

    async def test_count_matching_a_slug_does_not_pin_an_ordinary_result(self):
        for slug, expected in (("r-12", IDS[0]), ("r-123", IDS[1])):
            with self.subTest(slug=slug):
                query = f"Find {slug} rainfall measurements"
                self.backend.retrieval = report(query, count=2)
                row = self.backend.retrieval["results"][1]
                row["url"] = row["url"].replace(row["name"], slug)
                row["name"] = slug
                self.backend.rerank = rank_scores([2.0, -15.0])
                value = await self.engine.search(
                    RetrievalRequest(query=query), "test"
                )
                self.assertEqual(value["cards"][0]["dataset_id"], expected)
        query = "Find 76576 rainfall measurements"
        self.backend.retrieval = report(query, count=2)
        self.backend.retrieval["results"][1].update(
            name="76576", url="https://data.depositar.io/dataset/76576"
        )
        self.backend.rerank = rank_scores([2.0, -15.0])
        value = await self.engine.search(
            RetrievalRequest(query=query, top_k=2),
            "test",
            hints=SearchHints(exact_ids=()),
        )
        search = RetrievalResponse.model_validate(value)
        self.assertEqual(search.cards[0].dataset_id, IDS[0])
        self.assertEqual(search.relevant_count, 1)

    async def test_first_band_uses_verified_subject_and_coverage(self):
        subject = "台灣海龜目擊紀錄"
        title = "海洋生物調查 - 台灣海龜目擊紀錄"
        cases = (
            (title, "海蛙目擊紀錄", "match", True),
            ("海洋生物調查 - 日本海龜目擊紀錄", title, "match", False),
            ("海洋生物調查 - 台灣海豚目擊紀錄", title, "match", False),
            (title, "台灣海龜目擊紀錄摘要", "match", False),
            (title, "海蛙目擊紀錄", "unknown", False),
        )
        for first_title, second_title, state, qualifies in cases:
            with self.subTest(
                first=first_title, second=second_title, state=state
            ):
                conditions = {
                    "time": {"start": "2018", "end": "2018"},
                    "formats": formats(["CSV"]),
                }
                self.backend.retrieval = report(
                    subject, count=2, conditions=conditions
                )
                first, second = self.backend.retrieval["results"]
                first.update(
                    title=first_title,
                    temporal_coverage={
                        "start": "2010-03-23",
                        "end": "2021-12-29",
                        "status": "complete",
                        "source": "metadata",
                    },
                    resource_formats=["CSV"] if state == "match" else [],
                )
                second.update(title=second_title, resource_formats=["CSV"])
                self.backend.states = {IDS[0]: state, IDS[1]: "match"}
                self.backend.parts = {
                    IDS[0]: {"time": "match", "formats": state},
                    IDS[1]: {"time": "match", "formats": "match"},
                }
                self.backend.rerank = rank_scores([-14.0, -17.0])
                value = await self.engine.search(
                    RetrievalRequest(
                        query=subject, top_k=2, conditions=conditions
                    ),
                    "test",
                    hints=SearchHints(
                        literal_query="請找 2018 年台灣海龜目擊紀錄的 CSV"
                    ),
                )
                value.pop("_pinned_first", None)
                search = RetrievalResponse.model_validate(value)
                self.assertEqual(int(qualifies), search.relevant_count)
                self.assertEqual({-14.0, -17.0}, set(search.rerank_scores))

    async def test_resource_evidence_requires_positive_verified_subject(self):
        for query, spoken, conditions, count in (
            (
                "Cuc Phuong National Park",
                "Only WAV recordings from Cuc Phuong National Park.",
                {"formats": formats(["WAV"])},
                1,
            ),
            (
                "Cuc Phuong National Park",
                "Find WAV recordings from Ba Be National Park.",
                {"formats": formats(["WAV"])},
                0,
            ),
            (
                "Cuc Phuong National Park",
                "Cuc Phuong National Park 聲景",
                {},
                0,
            ),
            (
                "Cuc Phuong National Park",
                "Cuc Phuong National Park 聲景，不要 WAV",
                {"formats": formats(exclude=["WAV"])},
                0,
            ),
        ):
            with self.subTest(spoken=spoken):
                self.backend.retrieval = report(
                    query, count=2, conditions=conditions
                )
                first, second = self.backend.retrieval["results"]
                first["title"] = "Soundscape of Cuc Phuong National Park"
                second["title"] = "Soundscape of Ba Be National Park"
                self.backend.states = dict.fromkeys(IDS[:2], "match")
                self.backend.rerank = rank_scores([-15.0, -18.0])
                value = await self.engine.search(
                    RetrievalRequest(
                        query=query, top_k=2, conditions=conditions
                    ),
                    "test",
                    hints=SearchHints(literal_query=spoken),
                )
                value.pop("_pinned_first", None)
                search = RetrievalResponse.model_validate(value)
                self.assertEqual(count, search.relevant_count)
                self.assertEqual(IDS[:2], [c.dataset_id for c in search.cards])
                self.assertEqual([-15.0, -18.0], search.rerank_scores)

    async def test_exact_title_with_unknown_hard_condition_stays_weak(self):
        query = "Soundscape of Cuc Phuong National Park"
        conditions = {"formats": formats(["HEIC"])}
        self.backend.retrieval = report(query, count=2, conditions=conditions)
        self.backend.retrieval["results"][0]["title"] = query
        self.backend.states = {IDS[0]: "unknown", IDS[1]: "match"}
        self.backend.rerank = rank_scores([-15.0, 1.0])
        result = await self.engine.search(
            RetrievalRequest(query=query, top_k=2, conditions=conditions),
            "test",
        )
        search = RetrievalResponse.model_validate(result)
        self.assertEqual(1, search.relevant_count)
        self.assertEqual(IDS[1::-1], [c.dataset_id for c in search.cards])
        self.assertEqual([1.0, -15.0], search.rerank_scores)

    def fused_pool(self, scores: Mapping[int, float]):
        """Return the requested prefix of 45 rows in fused order.

        :param scores: the reranker score of each row, by its 1-based rank
            in fused order; other rows score -9.
        """
        rows = []
        for index in range(1, 46):
            row = result(1, 1.0 / index)
            row.update(
                dataset_id=f"00000000-0000-4000-8000-{index:012d}",
                name=f"pool-{index}",
                url=f"https://data.depositar.io/dataset/pool-{index}",
                title=f"Fused rank {index}",
            )
            rows.append(row)
        original = type(self.backend).call.__get__(self.backend)

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "retrieve":
                self.backend.calls.append((operation, payload, timeout))
                retrieval = report(
                    payload["query"], conditions=payload["conditions"]
                )
                retrieval["results"] = rows[: payload["top_k"]]
                return copy.deepcopy(retrieval)
            value = await original(operation, payload, timeout)
            if operation != "rerank":
                return value
            return rank_scores(
                [
                    scores.get(int(text.split("\n")[0].split()[-1]), -9.0)
                    for text in payload["passages"]
                ]
            )

        self.backend.call = call
        return [row["dataset_id"] for row in rows]

    async def test_a_hit_past_the_fused_cut_still_reaches_the_reranker(self):
        # Fusion keeps about the best half of each index branch in its
        # first 20, so a dataset only the keyword branch finds, ranked
        # 31st, used to be cut before the reranker could see it.
        self.engine = RetrievalEngine(
            self.backend,
            dataclasses.replace(self.settings, rerank_candidates=20),
        )
        ids = self.fused_pool({31: 4.0})
        self.backend.states = {
            key: "unknown" if index < 5 else "match"
            for index, key in enumerate(ids[:40])
        }
        result = await self.search(top_k=5, conditions=CSV)
        self.assertEqual("ok", result["status"], result["warnings"])
        retrieve, states = self.backend.calls[0], self.backend.calls[1]
        self.assertEqual(40, retrieve[1]["top_k"])
        self.assertEqual(ids[:40], states[1]["ids"])
        self.assertEqual(
            [20, 20],
            [len(c[1]["passages"]) for c in self.backend.calls[2:]],
        )
        # The relevant one first, then confirmed matches before unknowns.
        self.assertEqual(
            [ids[30], *ids[5:9]],
            [card["dataset_id"] for card in result["cards"]],
        )
        self.assertEqual(1, result["relevant_count"])
        # Confirmed matches win the tied band before the pool is counted.
        self.assertEqual(20, result["candidate_count"])
        self.assertEqual(
            {"match": 20, "unknown": 0, "outside": 0, "not_checked": 0},
            result["condition_counts"],
        )
        self.assertEqual([], result["warnings"])

    async def test_all_calls_of_a_ranking_share_one_deadline(self):
        # 40 rows take two calls; a slow first call leaves the second less
        # time, and none when the deadline has passed.
        for durations, timeouts, status in (
            ((5.0, 1.0), [REQUEST_DEADLINE_S, 3.0], "applied"),
            ((5.0, 3.0), [REQUEST_DEADLINE_S, 3.0], "fallback"),
            ((REQUEST_DEADLINE_S,), [REQUEST_DEADLINE_S], "fallback"),
        ):
            with self.subTest(durations=durations):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(
                    self.backend,
                    dataclasses.replace(self.settings, rerank_candidates=20),
                )
                ids = self.fused_pool({})
                pooled = self.backend.call
                clock, delays = [0.0], iter(durations)

                async def call(
                    operation: str, payload: dict[str, Any], timeout: float
                ):
                    value = await pooled(operation, payload, timeout)
                    if operation == "rerank":
                        clock[0] += next(delays)
                    return value

                self.backend.call = call
                with _clock(clock):
                    result = await self.engine.search(
                        RetrievalRequest(query="氣候", top_k=5), "test"
                    )
                self.assertEqual(
                    timeouts,
                    [c[2] for c in self.backend.calls if c[0] == "rerank"],
                )
                self.assertEqual(status, result["rerank_status"])
                if status == "fallback":
                    self.assertEqual(["rerank_timeout"], result["warnings"])
                    self.assertEqual(
                        ids[:5], [c["dataset_id"] for c in result["cards"]]
                    )

    async def test_without_ranking_the_fused_order_keeps_its_bound(self):
        ids = self.fused_pool({31: 4.0})
        self.backend.rerank = BackendFailure("private")
        result = await self.search(top_k=5)
        self.assertEqual(20, self.backend.calls[0][1]["top_k"])
        self.assertEqual("fallback", result["rerank_status"])
        self.assertEqual(10, result["candidate_count"])
        self.assertEqual(
            ids[:5], [card["dataset_id"] for card in result["cards"]]
        )
        self.assertEqual(10, result["condition_counts"]["not_checked"])
        for settings in (
            dataclasses.replace(self.settings, rerank_enabled=False),
            self.settings,
        ):
            with self.subTest(rerank=settings.rerank_enabled):
                self.backend.calls.clear()
                engine = RetrievalEngine(self.backend, settings)
                search = (
                    engine.search
                    if not settings.rerank_enabled
                    else engine.plain_search
                )
                result = await search(
                    RetrievalRequest(query="氣候", top_k=5), "test"
                )
                self.assertEqual(
                    5 if not settings.rerank_enabled else 10,
                    self.backend.calls[0][1]["top_k"],
                )
                self.assertEqual(
                    ["retrieve"], [c[0] for c in self.backend.calls]
                )
                self.assertEqual(
                    ids[:5], [card["dataset_id"] for card in result["cards"]]
                )

    def test_reranker_calls_have_one_text_and_at_most_its_bound(self):
        texts = ["氣候"] * 25 + ["climate"] * 15
        self.assertEqual(
            [
                ("氣候", list(range(20))),
                ("氣候", list(range(20, 25))),
                ("climate", list(range(25, 40))),
            ],
            ranking_calls(texts),
        )
        self.assertEqual(
            [("b", [0, 2]), ("a", [1])], ranking_calls(["b", "a", "b"])
        )
        self.assertEqual([], ranking_calls([]))

    def mixed_scripts(
        self,
        scores: Mapping[str, Sequence[float]] | None = None,
        query: str = "coral reef",
    ):
        """Retrieve two English rows, then two Chinese rows.

        :param scores: the reranker scores for each query text's rows;
            without them, the reranker reports only a reversed order.
        """
        retrieval = report(query, count=4)
        for row in retrieval["results"][:2]:
            row.update(
                title="Coral reef fish survey",
                notes="Monthly fish counts on two reef transects.",
                tags=["coral reef", "fish"],
            )
        self.backend.retrieval = retrieval
        self.backend.calls.clear()
        original = type(self.backend).call.__get__(self.backend)

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation != "rerank":
                return value
            if scores is not None:
                return rank_scores(scores[payload["query"]])
            count = len(payload["passages"])
            return {**value, "order": list(range(count))[::-1]}

        self.backend.call = call

    def rerank_calls(self):
        return [
            (c[1]["query"], len(c[1]["passages"]))
            for c in self.backend.calls
            if c[0] == "rerank"
        ]

    async def test_acronym_and_one_han_choose_the_ranking_text(self):
        for query, chinese in (
            ("GIS圖", True),
            ("ＧＩＳ圖", True),
            ("GIS地圖", True),
            ("GIS map", False),
            ("Taiwan 河", False),
            ("gis圖", False),
            ("A河", False),
            ("カ河", False),
        ):
            with self.subTest(query=query):
                self.mixed_scripts(query=query)
                request = RetrievalRequest(
                    query=query, query_zh="地圖", query_en=["map"]
                )
                await self.engine.search(request, "test")
                original = unicodedata.normalize("NFKC", query)
                expected = (
                    [("map", 2), (original, 2)]
                    if chinese
                    else [(original, 2), ("地圖", 2)]
                )
                self.assertEqual(expected, self.rerank_calls())
                self.assertEqual(
                    ["map" if chinese else "地圖"],
                    self.backend.calls[0][1]["alternates"],
                )

    async def test_chinese_rows_of_another_language_rank_in_chinese(self):
        # Each text scores its own rows: English rows under the query,
        # Chinese rows under its Chinese text, which they match better.
        for query in ("coral reef", "サンゴ礁", "coral reef 調查"):
            with self.subTest(query=query):
                self.engine = RetrievalEngine(self.backend, self.settings)
                self.mixed_scripts(
                    {query: [-1.0, -7.0], "珊瑚礁": [2.0, -8.0]}, query
                )
                self.backend.retrieval["results"][3]["title"] = "Reef"
                result = await self.engine.search(
                    RetrievalRequest(query=query, query_zh="珊瑚礁"), "test"
                )
                RetrievalResponse.model_validate(result)
                self.assertEqual(
                    [(query, 2), ("珊瑚礁", 2)], self.rerank_calls()
                )
                passages = [c[1]["passages"] for c in self.backend.calls[-2:]]
                self.assertIn("Coral reef fish survey", passages[0][0])
                self.assertIn("第 3 個氣候資料集", passages[1][0])
                self.assertEqual(
                    [IDS[2], IDS[0], IDS[1], IDS[3]],
                    [card["dataset_id"] for card in result["cards"]],
                )
                self.assertEqual(
                    [2.0, -1.0, -7.0, -8.0], result["rerank_scores"]
                )
                self.assertEqual(2, result["relevant_count"])
                self.assertEqual("applied", result["rerank_status"])
                self.assertIn("rerank", result["timing_ms"])

    async def test_mixed_language_passages_rank_by_score_across_calls(self):
        self.mixed_scripts({"coral reef": [-1.0, 1.0], "珊瑚礁": [3.0, 1.0]})
        order, scores = await self.engine.reranker.rank_passages(
            ["coral reef", "珊瑚礁", "coral reef", "珊瑚礁"],
            ["one", "two", "three", "four"],
            self.backend.call,
            time.monotonic() + 30,
        )
        self.assertEqual(scores, [-1.0, 3.0, 1.0, 1.0])
        self.assertEqual(order, [1, 2, 3, 0])

    async def test_english_rows_of_a_chinese_query_rank_in_english(self):
        # The first English form ranks English rows; the others never rank.
        self.mixed_scripts(
            {"coral reef": [2.0, -7.0], "珊瑚礁": [-1.0, -8.0]}, "珊瑚礁"
        )
        result = await self.engine.search(
            RetrievalRequest(
                query="珊瑚礁", query_en=["coral reef", "reef", "coral"]
            ),
            "test",
        )
        RetrievalResponse.model_validate(result)
        self.assertEqual(
            [("coral reef", 2), ("珊瑚礁", 2)], self.rerank_calls()
        )
        self.assertEqual(
            [IDS[0], IDS[2], IDS[1], IDS[3]],
            [card["dataset_id"] for card in result["cards"]],
        )
        self.assertEqual([2.0, -1.0, -7.0, -8.0], result["rerank_scores"])
        self.assertEqual(2, result["relevant_count"])

    async def test_a_query_also_retrieves_with_its_other_language_forms(
        self,
    ):
        for query, query_zh, query_en, alternates in (
            ("coral reef", "珊瑚礁 調查", [], ["珊瑚礁 調查"]),
            ("サンゴ礁", "珊瑚礁", [], ["珊瑚礁"]),
            ("珊瑚礁", None, ["coral reef", "reef"], ["coral reef", "reef"]),
            # Forms are normalized; case variants and the query add nothing.
            (
                "珊瑚礁",
                None,
                ["Coral  Reef", "coral reef", "珊瑚礁"],
                ["Coral Reef"],
            ),
            # Only forms in the other language: a Chinese query's Chinese
            # form and an English query's English forms are unused.
            ("珊瑚礁", "珊瑚礁調查", [], None),
            ("coral reef", None, ["reef"], None),
            ("coral reef", None, [], None),
            ("coral reef", "coral reef", [], None),
        ):
            with self.subTest(query=query, query_zh=query_zh, en=query_en):
                self.backend.calls.clear()
                self.backend.retrieval = report(query)
                await self.engine.search(
                    RetrievalRequest(
                        query=query, query_zh=query_zh, query_en=query_en
                    ),
                    "test",
                )
                payload = self.backend.calls[0][1]
                self.assertEqual(alternates, payload.get("alternates"))
                self.assertEqual(
                    {"query", "top_k", "conditions", "withdrawn"}
                    | ({"alternates"} if alternates else set()),
                    set(payload),
                )

    async def test_one_ranking_text_when_scripts_agree_or_none_is_given(self):
        for query, query_zh, query_en in (
            ("coral reef", None, []),
            ("coral reef", None, ["reef"]),
            ("珊瑚礁", "珊瑚礁調查", []),
            ("珊瑚礁調查 coral", "珊瑚礁", []),
        ):
            with self.subTest(query=query, query_en=query_en):
                self.mixed_scripts(query=query)
                result = await self.engine.search(
                    RetrievalRequest(
                        query=query, query_zh=query_zh, query_en=query_en
                    ),
                    "test",
                )
                self.assertEqual([(query, 4)], self.rerank_calls())
                self.assertEqual(
                    IDS[:4][::-1], [c["dataset_id"] for c in result["cards"]]
                )

    async def test_separate_rankings_without_scores_keep_retrieval_order(
        self,
    ):
        # Orders from separate calls cannot be compared without scores.
        self.mixed_scripts()
        result = await self.engine.search(
            RetrievalRequest(query="coral reef", query_zh="珊瑚礁"), "test"
        )
        self.assertEqual(2, len(self.rerank_calls()))
        self.assertEqual(IDS[:4], [c["dataset_id"] for c in result["cards"]])
        self.assertEqual("fallback", result["rerank_status"])
        self.assertEqual(["rerank_unavailable"], result["warnings"])
        self.assertIsNone(result["relevant_count"])

    async def test_cached_rank_depends_on_exact_input_and_identity(self):
        self.backend.rerank = rank_scores([2.0])

        async def ranked(query: str = "氣候"):
            self.backend.calls.clear()
            result = await self.engine.search(
                RetrievalRequest(query=query), "test", SESSION
            )
            self.assertEqual("applied", result["rerank_status"])
            self.assertEqual(1, result["relevant_count"])
            return self.rerank_calls()

        self.backend.retrieval = report("氣候", count=1)
        self.assertEqual([("氣候", 1)], await ranked())
        self.assertEqual([], await ranked())
        self.backend.retrieval = report("海洋", count=1)
        self.assertEqual([("海洋", 1)], await ranked("海洋"))

        self.backend.retrieval = report("氣候", count=1)
        self.backend.retrieval["results"][0]["notes"] += " 新說明。"
        self.assertEqual([("氣候", 1)], await ranked())
        for name in ("MODEL_ID", "MODEL_REVISION"):
            with patch(f"depositarai.api.retrieval.rerank.{name}", "other"):
                self.assertEqual([("氣候", 1)], await ranked())

        self.engine.settings = dataclasses.replace(
            self.settings, manifest_sha256="c" * 64
        )
        self.backend.retrieval["manifest_sha256"] = "c" * 64
        self.assertEqual([("氣候", 1)], await ranked())
        self.assertEqual([], await ranked())

    async def test_changed_model_falls_back_once_for_this_session(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = ranked_with_digests([1])
        await self.search()

        self.backend.retrieval = report("氣候", count=2)
        self.backend.rerank = ranked_with_digests([3])
        self.backend.rerank["_reranker_digests"][0] = "e" * 64
        result = await self.search()
        self.assertEqual("fallback", result["rerank_status"])
        self.assertEqual(["rerank_unavailable"], result["warnings"])
        self.assertEqual(IDS[:2], [c["dataset_id"] for c in result["cards"]])
        self.assertIsNone(result["rerank_scores"])
        self.assertFalse(self.engine.session_cache.kinds["score"])
        self.backend.rerank = ranked_with_digests([1, 3])
        self.backend.rerank["_reranker_digests"][0] = "e" * 64
        for _ in range(4):
            result = await self.search()
            self.assertEqual("applied", result["rerank_status"])
            self.assertEqual(IDS[1], result["cards"][0]["dataset_id"])
        self.assertEqual(
            [("氣候", 1), ("氣候", 1), ("氣候", 2)], self.rerank_calls()
        )

    async def test_disagreement_only_clears_the_sessions_ranking(self):
        cache = self.engine.session_cache
        other = dataclasses.replace(SESSION, key="e" * 64)
        key = (other.key, "catalog", "model", "version", b"key")
        cache.put("score", other, {key: (1, None)})
        cache.put("translation", SESSION, {(SESSION.key, "water"): "水"})

        async def call(operation, payload, timeout):
            return ranked_with_digests([1], payload["query"] * 64)

        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        await rank(["a"], ["river"], call, float("inf"), scope)
        await rank(["b"], ["lake"], call, float("inf"), scope)
        with self.assertRaisesRegex(ValueError, "versions disagree"):
            await rank(["a", "c"], ["river", "sea"], call, float("inf"), scope)
        self.assertEqual([key], list(cache.kinds["score"]))
        self.assertEqual(
            "水", cache.get("translation", (SESSION.key, "water"))
        )

    async def test_separate_calls_must_agree_even_without_replay(self):
        async def call(operation, payload, timeout):
            if payload["query"] == "water":
                return ranked_with_digests([1])
            return ranked_with_digests([2], "e" * 64)

        for scope in (None, (SESSION, "catalog")):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                await self.engine.reranker.rank_passages(
                    ["water", "水"], ["river", "河"], call, float("inf"), scope
                )
        self.assertFalse(self.engine.session_cache.kinds["score"])

    async def test_a_partial_order_cannot_replace_scores_from_another_turn(
        self,
    ):
        async def call(operation, payload, timeout):
            self.backend.calls.append((operation, payload, timeout))
            if len(self.backend.calls) == 1:
                return rank_scores([2])
            return {"order": [0], "model_revision": MODEL_REVISION}

        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        await rank(["water"], ["river"], call, float("inf"), scope)
        with self.assertRaises(ValueError):
            await rank(
                ["water", "water"],
                ["river", "lake"],
                call,
                float("inf"),
                scope,
            )
        self.assertEqual([("water", 1), ("water", 1)], self.rerank_calls())

    async def test_splitting_the_same_text_differently_needs_a_new_score(self):
        async def call(operation, payload, timeout):
            self.backend.calls.append((operation, payload, timeout))
            return rank_scores([1])

        for query, passage in (("river", "bankwater"), ("riverbank", "water")):
            await self.engine.reranker.rank_passages(
                [query], [passage], call, float("inf"), (SESSION, "catalog")
            )
        self.assertEqual(2, len(self.rerank_calls()))

    async def test_a_late_score_cannot_enter_the_cache(self):
        clock = [0.0]
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2])
        original = self.backend.call

        async def late(operation, payload, timeout):
            if operation == "rerank":
                clock[0] += REQUEST_DEADLINE_S
            return await original(operation, payload, timeout)

        self.backend.call = late
        with _clock(clock):
            result = await self.search()
        self.assertEqual("fallback", result["rerank_status"])
        self.assertFalse(self.engine.session_cache.kinds["score"])

    async def test_late_scores_do_not_become_replay_evidence(self):
        clock = [0.0]
        recorded = []

        async def call(operation, payload, timeout):
            clock[0] += REQUEST_DEADLINE_S
            return rank_scores([1])

        with _clock(clock), self.assertRaises(BackendTimeout):
            await self.engine.reranker.rank_passages(
                ["water"],
                ["river"],
                call,
                float("inf"),
                record=lambda *args: recorded.append(args),
            )
        self.assertFalse(recorded)

    async def test_an_expired_ranking_cannot_reuse_cached_passages(self):
        clock = [0.0]
        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        self.backend.rerank = rank_scores([1])
        await rank(
            ["water"], ["river"], self.backend.call, float("inf"), scope
        )
        recorded = []

        def record(*args):
            recorded.append(args)
            clock[0] += REQUEST_DEADLINE_S

        for texts in (["fish"], ["fish", "water"]):
            clock[0] = 0
            recorded.clear()
            with _clock(clock), self.assertRaises(BackendTimeout):
                await rank(
                    texts,
                    ["lake", "river"][: len(texts)],
                    self.backend.call,
                    float("inf"),
                    scope,
                    record,
                )
            self.assertEqual(1, len(recorded))

    async def test_cache_reuse_cannot_start_halfway_through_a_ranking(self):
        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        calls = []

        async def call(operation, payload, timeout):
            calls.append(payload["passages"])
            if len(calls) != 2:
                return rank_scores([1])
            return {
                "order": list(range(len(payload["passages"]))),
                "model_revision": MODEL_REVISION,
            }

        await rank(["water"], ["river"], call, float("inf"), scope)
        await rank(["water"], ["lake"], call, float("inf"), scope)
        await rank(
            ["fish", "water"], ["lake", "river"], call, float("inf"), scope
        )
        self.assertEqual([["lake"], ["river"]], calls[-2:])

    async def test_a_new_engine_never_reuses_scores_from_an_earlier_one(self):
        # A release replaces the API process and its engine. The new one must
        # rank again, even for the same session, catalog and model.
        async def ranked(query: str, score: float):
            self.backend.retrieval = report(query, count=1)
            self.backend.rerank = rank_scores([score])
            self.backend.calls.clear()
            result = await self.engine.search(
                RetrievalRequest(query=query), "test", SESSION
            )
            return result["rerank_scores"], self.rerank_calls()

        self.assertEqual(([2.0], [("氣候", 1)]), await ranked("氣候", 2.0))
        self.assertEqual(([2.0], []), await ranked("氣候", 3.0))
        self.engine = RetrievalEngine(self.backend, self.settings)
        # An engine reads its cache only after a first scored reply.
        self.assertEqual(([1.0], [("海洋", 1)]), await ranked("海洋", 1.0))
        self.assertEqual(([3.0], [("氣候", 1)]), await ranked("氣候", 3.0))

    async def test_cached_scores_evict_the_least_recently_used(self):
        self.backend.rerank = rank_scores([0.0])
        with patch.dict(SIZES, score=2):
            for query, session, expected in (
                ("氣候", SESSION, [("氣候", 1)]),
                (
                    "海洋",
                    dataclasses.replace(SESSION, key="e" * 64),
                    [("海洋", 1)],
                ),
                ("氣候", SESSION, []),
                (
                    "環境",
                    dataclasses.replace(SESSION, key="f" * 64),
                    [("環境", 1)],
                ),
                ("氣候", SESSION, []),
                (
                    "海洋",
                    dataclasses.replace(SESSION, key="e" * 64),
                    [("海洋", 1)],
                ),
            ):
                self.backend.retrieval = report(query, count=1)
                self.backend.calls.clear()
                result = await self.engine.search(
                    RetrievalRequest(query=query), "test", session
                )
                self.assertEqual(1, result["relevant_count"])
                self.assertEqual(expected, self.rerank_calls())

    async def test_expiry_removes_only_the_expired_sessions_scores(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2.0])
        await self.search()
        expires = ScoreCacheSessionKey("a" * 64, SESSION.expires_at_ms - 1000)
        request = RetrievalRequest(query="氣候")
        loop = asyncio.get_running_loop()
        now = loop.time()
        cache = self.engine.session_cache.kinds["score"]
        with (
            patch("depositarai.api.shared.admission.time") as wall,
            patch.object(loop, "time", return_value=now) as clock,
        ):
            wall.time.return_value = expires.expires_at_ms / 1000 - 0.5
            await self.engine.search(request, "test", expires)
            self.assertEqual(
                {SESSION.key, expires.key}, {key[0] for key in cache}
            )
            clock.return_value = now + 0.5
            wall.time.return_value += 0.5
            # The loop queues the due timer behind the first continuation.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual({SESSION.key}, {key[0] for key in cache})
            # A late worker must not put the expired score back.
            self.engine.session_cache.put(
                "score", expires, {(expires.key, 1): 2}
            )
            self.assertEqual({SESSION.key}, {key[0] for key in cache})

    async def test_session_expires_between_two_ranking_groups(self):
        rank = self.engine.reranker.rank_passages
        scope = (SESSION, "catalog")
        calls = []
        with patch("depositarai.api.shared.admission.time") as wall:
            expires = SESSION.expires_at_ms / 1000
            wall.time.return_value = expires - 1

            async def call(operation, payload, timeout):
                calls.append(payload["query"])
                if payload["query"] == "fish":
                    wall.time.return_value = expires
                return rank_scores([1])

            await rank(["water"], ["river"], call, float("inf"), scope)
            await rank(
                ["fish", "water"], ["lake", "river"], call, float("inf"), scope
            )
        self.assertEqual(["water", "fish", "water"], calls)

    async def test_an_ended_session_reuses_no_score(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2.0])
        await self.search()
        self.backend.calls.clear()
        with patch("depositarai.api.shared.admission.time") as clock:
            clock.time.return_value = SESSION.expires_at_ms / 1000
            await self.search()
        self.assertEqual([("氣候", 1)], self.rerank_calls())

    async def test_uncached_complete_ranking_has_the_full_eight_seconds(self):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = rank_scores([2.0])
        await self.search()
        self.backend.retrieval = report("氣候", count=2)
        self.backend.retrieval["results"][0]["notes"] += " New description."
        self.backend.rerank = rank_scores([1.0, 2.0])
        self.backend.calls.clear()
        clock, original = [0.0], self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank_capabilities":
                clock[0] += 0.2
            if operation == "rerank":
                clock[0] += min(7.9, timeout)
                if timeout < 7.9:
                    raise BackendTimeout("fake reranker stalled")
            return await original(operation, payload, timeout)

        self.backend.call = call
        with _clock(clock):
            result = await self.search()
        self.assertEqual("applied", result["rerank_status"])
        self.assertEqual([], result["warnings"])
        self.assertEqual([("氣候", 2)], self.rerank_calls())
        self.assertEqual(7900, result["timing_ms"]["rerank"])
        self.assertEqual(
            IDS[:2][::-1], [c["dataset_id"] for c in result["cards"]]
        )

    async def test_order_only_sorter_uses_one_full_call_under_the_deadline(
        self,
    ):
        self.backend.retrieval = report("氣候", count=1)
        self.backend.rerank = {"order": [0], "model_revision": MODEL_REVISION}
        await self.search()
        self.backend.retrieval = report("氣候", count=2)
        self.backend.calls.clear()
        clock, original = [0.0], self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                clock[0] += min(4.25, timeout)
                if timeout < 4.25:
                    raise BackendTimeout("fake reranker stalled")
                self.backend.rerank = {
                    "model_revision": MODEL_REVISION,
                    "order": list(reversed(range(len(payload["passages"])))),
                }
            return await original(operation, payload, timeout)

        self.backend.call = call
        with _clock(clock):
            result = await self.search()
        self.assertEqual([("氣候", 2)], self.rerank_calls())
        self.assertEqual(
            [8.0],
            [
                timeout
                for op, _, timeout in self.backend.calls
                if op == "rerank"
            ],
        )
        self.assertEqual("applied", result["rerank_status"])
        self.assertEqual(
            IDS[:2][::-1], [c["dataset_id"] for c in result["cards"]]
        )
        self.assertIsNone(result["relevant_count"])

    async def test_failed_turn_does_not_keep_scores_from_earlier_groups(self):
        request = RetrievalRequest(query="coral reef", query_zh="珊瑚礁")
        self.mixed_scripts({"coral reef": [2, 1], "珊瑚礁": [0]})
        result = await self.engine.search(request, "test", SESSION)
        self.assertEqual(["rerank_unavailable"], result["warnings"])

        self.mixed_scripts({"coral reef": [2, 1], "珊瑚礁": [0, -7]})
        result = await self.engine.search(request, "test", SESSION)
        self.assertEqual(
            [("coral reef", 2), ("珊瑚礁", 2)], self.rerank_calls()
        )
        self.assertEqual("applied", result["rerank_status"])
        self.assertEqual(3, result["relevant_count"])

        self.backend.calls.clear()
        repeated = await self.engine.search(request, "test", SESSION)
        self.assertEqual([], self.rerank_calls())
        self.assertEqual(result["cards"], repeated["cards"])
        self.assertEqual(result["relevant_count"], repeated["relevant_count"])

    async def test_empty_results_do_not_call_reranker_or_pad_cards(self):
        self.backend.retrieval = report("氣候", count=0)
        result = await self.search()
        self.assertEqual(result["cards"], [])
        self.assertEqual(result["rerank_status"], "not_run")
        self.assertEqual([c[0] for c in self.backend.calls], ["retrieve"])

    async def test_retrieval_identity_or_url_drift_discards_results(self):
        original = report("氣候")
        for field, value in (
            ("query_sha256", "c" * 64),
            ("manifest_sha256", "c" * 64),
            ("conditions", {"formats": formats(["CSV"])}),
            ("url", "https://evil.invalid"),
        ):
            self.backend.retrieval = copy.deepcopy(original)
            if field == "url":
                self.backend.retrieval["results"][0][field] = value
            else:
                self.backend.retrieval[field] = value
            result = await self.search()
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["cards"], [])
            self.assertIn("retrieval_unavailable", result["warnings"])

    async def test_filter_failure_never_returns_unfiltered_cards(self):
        self.backend.state_error = BackendTimeout("PRIVATE")
        result = await self.search(conditions=CSV)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cards"], [])
        self.assertIsNone(result["applied_conditions"])
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            ["retrieve", "condition_states"],
        )
        self.assertNotIn("PRIVATE", str(result))

    async def test_condition_identity_and_labels_are_exact(self):
        original = copy.deepcopy(self.backend.states)
        for states in (
            {IDS[0]: "match"},
            {**original, "unknown-id": "match"},
            {**original, IDS[0]: True},
        ):
            self.backend.states = states
            result = await self.search(conditions=CSV)
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["cards"], [])
        self.backend.states = original
        good = condition_parts(original, {"formats": None})
        for parts in (
            {**good, IDS[0]: {"formats": "match"}},
            {**good, IDS[0]: {}},
            {**good, IDS[0]: {"formats": "unknown", "time": "match"}},
            {k: v for k, v in good.items() if k != IDS[0]},
        ):
            self.backend.parts = parts
            result = await self.search(conditions=CSV)
            self.assertEqual(result["status"], "unavailable")
            self.assertEqual(result["cards"], [])
        self.backend.parts = None
        self.backend.state_digest = "c" * 64
        result = await self.search(conditions=CSV)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cards"], [])

    async def test_unknowns_and_prefilter_disagreement_fail_closed(self):
        self.backend.rerank = rank_scores([1.0] * 5)
        self.backend.states = dict.fromkeys(self.backend.states, "unknown")
        result = await self.search(conditions=CSV)
        self.assertEqual(len(result["cards"]), 5)
        self.assertTrue(
            all(c["condition_status"] == "unknown" for c in result["cards"])
        )
        self.assertEqual(
            [c["condition_parts"] for c in result["cards"]],
            [{"formats": "unknown"}] * 5,
        )
        self.assertIn("unknown_condition_results_retained", result["warnings"])
        self.backend.calls.clear()
        self.backend.states = dict.fromkeys(self.backend.states, "outside")
        result = await self.search(top_k=20, conditions=CSV)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["cards"], [])
        self.assertIn("condition_filter_unavailable", result["warnings"])
        self.assertEqual(
            [c[0] for c in self.backend.calls],
            ["retrieve", "condition_states"],
        )

    async def test_worker_deadlines_shrink_with_remaining_request_budget(self):
        elapsed, original = [0], self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            self.assertLessEqual(timeout, 120 - elapsed[0])
            result = await original(operation, payload, timeout)
            elapsed[0] += 115 if operation == "retrieve" else 1
            return result

        self.backend.call = call
        with _clock(elapsed):
            result = await self.search(conditions=CSV)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.backend.calls[1][2], 5)
        self.assertEqual(self.backend.calls[2][2], 4)

    async def test_busy_reranker_keeps_original_cards_without_queuing(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                entered.set()
                await release.wait()
            return await original(operation, payload, timeout)

        self.backend.call = call
        first = asyncio.create_task(self.search())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            second = await asyncio.wait_for(self.search(), 1)
            self.assertEqual(second["rerank_status"], "fallback")
            self.assertEqual(second["warnings"], ["rerank_busy"])
            self.assertEqual(second["cards"][0]["dataset_id"], IDS[0])
        finally:
            release.set()
            result = await first
        self.assertEqual(result["rerank_status"], "applied")
        self.assertEqual(self.engine.reranker.slots.used, 0)

    def reranker_answers(
        self,
        answers: Sequence[Exception | Mapping[str, Any] | None],
        *,
        wait: float = LOCK_WAIT_S,
        pause_delay: float = 0,
        batch_seconds: float = 0,
    ):
        """Answer each rerank attempt in turn on a simulated clock.

        ``None`` lets the fixture rank, an exception is raised and anything
        else is returned. A busy answer first takes the reranker's ``wait``
        for its lock. Each successful micro-batch takes ``batch_seconds``.

        :return: the clock, each attempt's timeout and each pause.
        """
        clock, timeouts, pauses = [0.0], [], []
        answers, original = iter(answers), self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation != "rerank":
                return await original(operation, payload, timeout)
            timeouts.append(timeout)
            answer = next(answers)
            if isinstance(answer, BackendBusy):
                clock[0] += wait
            if isinstance(answer, Exception):
                raise answer
            if answer is None:
                batches = ceil(len(payload["passages"]) / INFERENCE_BATCH_SIZE)
                clock[0] += batches * batch_seconds
                return await original(operation, payload, timeout)
            return answer

        async def sleep(seconds: float):
            pauses.append(seconds)
            clock[0] += seconds + pause_delay

        self.backend.call = call
        for target, value in (
            ("time", SimpleNamespace(monotonic=lambda: clock[0])),
            (
                "asyncio",
                SimpleNamespace(
                    sleep=sleep,
                    timeout=asyncio.timeout,
                    get_running_loop=asyncio.get_running_loop,
                ),
            ),
        ):
            patcher = patch(
                "depositarai.api.retrieval.rerank." + target, value
            )
            if target == "time":
                timer = patch(
                    "depositarai.api.retrieval.search_run.time", value
                )
                timer.start()
                self.addCleanup(timer.stop)
            patcher.start()
            self.addCleanup(patcher.stop)
        return clock, timeouts, pauses

    async def test_busy_reranker_is_asked_again_within_its_deadline(self):
        clock, timeouts, pauses = self.reranker_answers(
            [BackendBusy("busy"), BackendBusy("busy"), None], batch_seconds=0.1
        )
        result = await self.search()
        self.assertEqual(result["rerank_status"], "applied")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(
            [c["dataset_id"] for c in result["cards"]], IDS[:5][::-1]
        )
        # Each attempt gets what is left of one request deadline.
        self.assertEqual(timeouts, [REQUEST_DEADLINE_S, 5.75, 3.25])
        self.assertEqual(pauses, [0.25, 0.5])
        self.assertAlmostEqual(clock[0], 4.95)

    async def test_busy_retries_send_the_original_absolute_deadline(self):
        clock, sent = [100.0], []
        original_deadline = 108.125
        backend = LocalBackend()
        payload = {"query": "climate", "passages": ["fixture"]}

        def dispatch(operation: str, payload: dict[str, Any]):
            return backend_operations.run(
                operation, payload, SimpleNamespace(rerank_enabled=True)
            )

        def send(request: HTTPRequest, **_bounds: Any):
            sent.append(int(dict(request.headers)[DEADLINE_HEADER]))
            clock[0] += LOCK_WAIT_S
            busy = len(sent) < 3
            return SimpleNamespace(
                url=request.url,
                headers=(),
                status=503 if busy else 200,
                body=b'{"error":"busy"}' if busy else success,
            )

        async def attempt(left: float):
            # Delay crossing the API/adapter boundary on every attempt.
            clock[0] += 0.125
            return await backend.call("rerank", payload, left)

        async def pause(seconds: float):
            clock[0] += seconds

        success = json.dumps(rank_scores([1])).encode()
        fake = SimpleNamespace(monotonic=lambda: clock[0])
        with (
            patch("depositarai.api.retrieval.rerank.time", fake),
            patch("depositarai.api.shared.backend_contract.time", fake),
            patch(
                "depositarai.api.retrieval.rerank.asyncio",
                SimpleNamespace(sleep=pause, timeout=asyncio.timeout),
            ),
            patch.object(backend, "dispatch", dispatch),
            patch(
                "depositarai.api.backend_operations.UrllibTransport"
            ) as transport,
            patch(
                "depositarai.api.backend_operations.service_address",
                return_value="http://x",
            ),
        ):
            transport.return_value.send.side_effect = send
            self.assertEqual(
                rank_scores([1]),
                await rank_when_free(attempt, original_deadline),
            )
        self.assertEqual([108125] * 3, sent)

    async def test_busy_retry_stops_when_the_pause_exhausts_the_budget(self):
        _, timeouts, pauses = self.reranker_answers(
            [BackendBusy("busy"), None], pause_delay=REQUEST_DEADLINE_S
        )
        result = await self.search()
        self.assertEqual(result["warnings"], ["rerank_timeout"])
        self.assertEqual(timeouts, [REQUEST_DEADLINE_S])
        self.assertEqual(pauses, [0.25])

    async def test_busy_retry_stays_busy_when_the_slot_wait_no_longer_fits(
        self,
    ):
        for wait, pause_delay, expected_pauses in (
            (5.75, 0, []),
            (LOCK_WAIT_S, 3.75, [0.25]),
        ):
            with self.subTest(wait=wait, pause_delay=pause_delay):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(self.backend, self.settings)
                _, timeouts, pauses = self.reranker_answers(
                    [BackendBusy("busy")], wait=wait, pause_delay=pause_delay
                )
                result = await self.search()
                self.assertEqual(result["rerank_status"], "fallback")
                self.assertEqual(result["warnings"], ["rerank_busy"])
                self.assertEqual(
                    [c["dataset_id"] for c in result["cards"]], IDS[:5]
                )
                self.assertEqual(timeouts, [REQUEST_DEADLINE_S])
                self.assertEqual(pauses, expected_pauses)

    async def test_still_busy_reranker_falls_back_within_its_deadline(self):
        # A reranker that waited for its lock each time leaves room for
        # three attempts; one that refuses at once is paused between four.
        for wait, attempts in ((LOCK_WAIT_S, 3), (0, 4)):
            with self.subTest(wait=wait):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(self.backend, self.settings)
                clock, timeouts, pauses = self.reranker_answers(
                    [BackendBusy("PRIVATE")] * 4, wait=wait
                )
                result = await self.search()
                self.assertEqual(result["rerank_status"], "fallback")
                self.assertEqual(result["warnings"], ["rerank_busy"])
                self.assertEqual(
                    [c["dataset_id"] for c in result["cards"]], IDS[:5]
                )
                self.assertEqual(len(timeouts), attempts)
                self.assertEqual(len(pauses), attempts - 1)
                self.assertLessEqual(clock[0], REQUEST_DEADLINE_S)
                # No attempt starts unable to wait out the lock.
                self.assertTrue(all(t > LOCK_WAIT_S for t in timeouts))
                self.assertNotIn("PRIVATE", str(result))

    async def test_other_rerank_failures_are_not_asked_again(self):
        invalid = {"order": [0], "model_revision": MODEL_REVISION}
        for answers, warning in (
            ([BackendFailure("PRIVATE")], "rerank_unavailable"),
            ([BackendTimeout("PRIVATE")], "rerank_timeout"),
            ([invalid], "rerank_unavailable"),
            # A failure after a busy answer is still a failure.
            (
                [BackendBusy("busy"), BackendFailure("PRIVATE")],
                "rerank_unavailable",
            ),
        ):
            with self.subTest(answers=answers):
                self.backend = RetrievalFixture()
                self.engine = RetrievalEngine(self.backend, self.settings)
                _, timeouts, pauses = self.reranker_answers(answers)
                result = await self.search()
                self.assertEqual(result["rerank_status"], "fallback")
                self.assertEqual(result["warnings"], [warning])
                self.assertEqual(len(timeouts), len(answers))
                self.assertEqual(len(pauses), len(answers) - 1)

    async def test_cancellation_releases_retrieval_capacity(self):
        entered = asyncio.Event()

        async def slow(*_args: Any):
            entered.set()
            await asyncio.Event().wait()

        self.backend.call = slow
        task = asyncio.create_task(self.search())
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.engine.retrieval_slots.used, 0)

    async def test_cancellation_releases_reranking_capacity(self):
        entered = asyncio.Event()
        original = self.backend.call

        async def slow_rerank(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                entered.set()
                await asyncio.Event().wait()
            return await original(operation, payload, timeout)

        self.backend.call = slow_rerank
        task = asyncio.create_task(self.search())
        await asyncio.wait_for(entered.wait(), 1)
        self.assertEqual(self.engine.reranker.slots.used, 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.engine.reranker.slots.used, 0)

    async def test_deadline_releases_reranking_capacity(self):
        original = self.backend.call

        async def slow_rerank(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                await asyncio.Event().wait()
            return await original(operation, payload, timeout)

        with (
            patch.object(self.backend, "call", slow_rerank),
            patch("depositarai.api.retrieval.rerank.REQUEST_DEADLINE_S", 0.05),
        ):
            expired = await asyncio.wait_for(self.search(), 1)
        self.assertEqual(expired["warnings"], ["rerank_timeout"])
        self.assertEqual(self.engine.reranker.slots.used, 0)
        self.assertEqual((await self.search())["rerank_status"], "applied")


class RetrievalBoundaryTests(unittest.TestCase):
    def test_settings_reject_invalid_reranker_configuration(self):
        settings = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"))
        for changes in (
            {"rerank_enabled": "1"},
            {"rerank_candidates": 21},
            {"rerank_candidates": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                dataclasses.replace(settings, **changes)

    def test_internal_request_has_no_model_mode_or_spatial_override(self):
        for extra in (
            {"mode": "semantic"},
            {"model": "arbitrary"},
            {"top_k": True},
            {"conditions": {"place": "七股"}},
            {"conditions": {"bbox": [1, 1, 2, 2]}},
            {"conditions": {"time": {"start": "2025", "end": "2024"}}},
            {"query_zh": ""},
            {"query_zh": "珊瑚\u200b礁"},
            {"query_zh": "x" * 513},
            {"query_en": "climate"},
            {"query_en": [""]},
            {"query_en": ["climate\u200b"]},
            {"query_en": ["x" * 513]},
            {"query_en": ["a", "b", "c", "d"]},
            {"query_en": [None]},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                RetrievalRequest(query="氣候", **extra)

    def test_worker_allowlist_contains_only_current_operations(self):
        self.assertEqual(
            LocalBackend.operations,
            {"scope", "retrieve", "rerank", "ready"},
        )
        self.assertEqual(
            RetrievalBackend.operations,
            LocalBackend.operations
            | {"condition_states", "filter_suggestions"},
        )
        settings = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"))
        worker = RetrievalBackend(settings=settings)
        for operation, payload in (
            ("plan", {}),
            ("answer", {}),
            ("shell", {}),
            ("retrieve_filtered", {}),
            ("condition_states", {"ids": [], "conditions": {}}),
            (
                "condition_states",
                {"ids": [f"x{i}" for i in range(41)], "conditions": {}},
            ),
            ("condition_states", {"ids": ["x", "x"], "conditions": {}}),
            (
                "condition_states",
                {"ids": ["x"], "conditions": {"bbox": [1, 1, 2, 2]}},
            ),
        ):
            with (
                self.subTest(operation=operation),
                self.assertRaises(ValueError),
            ):
                worker.dispatch(operation, payload)


def test_the_worker_checks_an_area_by_its_members():
    module = "depositarai.api.retrieval.retrieval_backend."
    with (
        patch(module + "sealed_bundle", return_value=browse_bundle()),
        patch(module + "index.area_members", return_value={IDS[1]}),
    ):
        settings = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/key"))
        reply = RetrievalBackend(settings=settings).dispatch(
            "condition_states",
            {"ids": IDS[:3], "conditions": {"place": "region:北部"}},
        )
    assert reply["states"] == dict(
        zip(IDS[:3], ("outside", "match", "outside"))
    )


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("2020-01-02T03:04:05", "2020-01-02T03:04:05+00:00"),
        ("2020-01-02T03:04:05Z", "2020-01-02T03:04:05+00:00"),
        ("2020-01-02T03:04:05+08:00", "2020-01-02T03:04:05+08:00"),
        ("2020-01-02", "2020-01-02T00:00:00+00:00"),
        ("2020-13-02", None),
        ("", None),
    ],
)
def test_a_catalog_time_without_a_zone_is_utc(written: str, read: str):
    stamp = catalog_time(written)
    assert (stamp and stamp.isoformat()) == read
