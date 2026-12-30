"""Check how exact IDs, ties, duplicates and maps share space on a page."""

import unittest
from collections.abc import Sequence
from pathlib import Path

from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.cards import (
    _distinct_first,
    _keep_map_candidates,
    render_cards,
)
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.ranking import ordered_rows
from depositarai.api.retrieval.relevance import relevance_cutoff
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.api.retrieval.schemas import Conditions, RetrievalRequest
from depositarai.api.retrieval.search_run import SearchRun
from depositarai.api.shared.config import Settings
from depositarai.reranker.contract import rank_scores
from tests.api.retrieval.fixtures.ranking import RetrievalCase
from tests.support.dataset_fixtures import IDS, result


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
        ValidatedSearch(tuple(rows)),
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

    def test_full_page_needs_another_relevant_card_for_load_more(self):
        for rest, more in [([], False), ([-15], False), ([2], True)]:
            with self.subTest(rest=rest):
                page, _ = _page([2] * 10 + rest)
                self.assertEqual(10, page["relevant_count"])
                self.assertIs(page.get("more_relevant"), more)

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


class RetrievalTests(RetrievalCase):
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
