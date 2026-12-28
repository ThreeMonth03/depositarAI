"""Keep area evidence and named features in the text that ranks a turn."""

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.execute.card_order import _with_subject
from depositarai.api.conversation.execute.ranking_text import (
    subject_text,
    with_preferred_area,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.api.shared import catalog
from depositarai.catalog.query import normalize_query
from depositarai.reranker.contract import rank_scores
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import facet_bundle, report, result

YUNLIN = "10009"
TAINAN = "67000"
CHIAYI_TOWN = "10010010"
YUNLIN_TOWN = "10009010"

# An invented catalog. A names the preferred county only in its title. B
# and the fillers F match the subject in another county. C lies in the
# preferred county and does not match the subject. D, E and G lie in it
# and match the subject. D and G name the county, and E does not.
CATALOG = {
    "zh": {
        "place": "雲林",
        "subject": "魚類調查",
        "rows": (
            ("B", "嘉義縣魚類調查", CHIAYI_TOWN),
            *(
                (f"F{i}", f"第 {i} 河段魚類調查", CHIAYI_TOWN)
                for i in range(11)
            ),
            ("A", "雲林縣魚類調查", None),
            ("C", "雲林縣道路養護紀錄", YUNLIN_TOWN),
            ("D", "雲林縣下游河段魚類調查", YUNLIN_TOWN),
            ("E", "上游河段魚類調查", YUNLIN_TOWN),
            ("G", "雲林中游河段魚類調查", YUNLIN_TOWN),
        ),
    },
    "en": {
        "place": "yunlin",
        "subject": "fish survey",
        "rows": (
            ("B", "Chiayi County fish survey", CHIAYI_TOWN),
            *(
                (f"F{i}", f"Reach {i} fish survey", CHIAYI_TOWN)
                for i in range(11)
            ),
            ("A", "Yunlin County fish survey", None),
            ("C", "Yunlin County road maintenance", YUNLIN_TOWN),
            ("D", "Yunlin County lower reach fish survey", YUNLIN_TOWN),
            ("E", "Upper reach fish survey", YUNLIN_TOWN),
            ("G", "Yunlin middle reach fish survey", YUNLIN_TOWN),
        ),
    },
}
SUBJECT_MATCHES = ("A", "B", "D", "E", "G", *(f"F{i}" for i in range(11)))


def _rows(language: str):
    for index, (label, title, town) in enumerate(CATALOG[language]["rows"], 1):
        row = result(index, 1.0)
        row.update(title=title, notes=title, tags=[])
        yield label, row, town


def _extent(town: str | None):
    if town is None:
        return {"extent": {"provenance": "unknown"}}
    return {"extent": {"provenance": "geometry", "codes": [town]}}


def _contains(text: str, passage: str, term: str):
    return term in text.casefold() and term in passage.casefold()


class FixtureCatalog:
    """Serve lexical retrieval and reranking over the invented catalog.

    Both count a subject or place term that the query and the passage
    share. The reranker weighs the subject above the place, as a
    cross-encoder weighs the need above a qualifier. ``scores`` fixes the
    score of some cards by label.
    """

    def __init__(
        self,
        language: str,
        weights: tuple[float, float] = (4.0, 1.0),
        scores: Mapping[str, float] | None = None,
    ):
        self.terms = CATALOG[language]
        self.weights, self.scores = weights, scores or {}
        self.titles = {title: label for label, title, _ in self.terms["rows"]}
        rows = list(_rows(language))
        self.rows = [row for _, row, _ in rows]
        self.labels = {row["dataset_id"]: label for label, row, _ in rows}

    def shared(self, text: str, passage: str):
        return tuple(
            _contains(text, passage, self.terms[name])
            for name in ("subject", "place")
        )

    def retrieve(self, payload: dict[str, Any]):
        text = " ".join((payload["query"], *payload.get("alternates", ())))
        found = report(payload["query"], 0, conditions=payload["conditions"])
        order = sorted(
            self.rows, key=lambda row: -sum(self.shared(text, row["title"]))
        )
        found["results"] = [
            {**row, "rank_fusion_score": 1.0 / rank}
            for rank, row in enumerate(order, 1)
        ]
        return found

    def rerank(self, payload: dict[str, Any]):
        scores = []
        for passage in payload["passages"]:
            subject, place = self.shared(payload["query"], passage)
            score = self.weights[0] * subject + self.weights[1] * place - 2
            title = max(filter(passage.__contains__, self.titles), key=len)
            scores.append(self.scores.get(self.titles[title], score))
        return rank_scores(scores)


PREFERENCES = (
    ("zh", "找雲林縣的魚類調查", "魚類調查"),
    ("en", "Find Yunlin County fish surveys", "fish survey"),
)


class AreaPreferenceRankingTests(ConversationHTTPCase):
    def setUp(self):
        # Both languages share the identifiers and the coverage.
        metadata = {
            row["dataset_id"]: _extent(town) for _, row, town in _rows("zh")
        }
        self.enterContext(
            patch.object(
                catalog,
                "read_facet_bundle",
                return_value=facet_bundle(metadata),
            )
        )
        super().setUp()
        self.enterContext(patch.object(FacetLabels, "supports_place", True))

    def ranked(self, language: str, query: str, topic: str, **scoring: Any):
        index = FixtureCatalog(language, **scoring)
        self.backend.plan = {
            "kind": "new_search",
            "topic": topic,
            "roles": {"1": "include"},
        }
        backend_call = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "retrieve":
                return index.retrieve(payload)
            if operation == "rerank":
                return index.rerank(payload)
            return await backend_call(operation, payload, timeout)

        with patch.object(self.backend, "call", call):
            reply = self.send(query=query, top_k=20).json()
        self.assertEqual("ok", reply["status"], reply)
        self.assertEqual(f"prefer:{YUNLIN}", reply["state"]["place"])
        search = reply["search"]
        order = [index.labels[card["dataset_id"]] for card in search["cards"]]
        return order, search["relevant_count"]

    def test_preference_keeps_in_area_text_evidence(self):
        for language, query, topic in PREFERENCES:
            with self.subTest(query=query):
                order, strong = self.ranked(language, query, topic)
                self.assertIn("A", order[:10])
                self.assertLess(order.index("A"), strong)
                self.assertLess(order.index("A"), order.index("B"))
                self.assertEqual("D", order[0])
                # The verified place-only card stays below every match.
                self.assertEqual(len(SUBJECT_MATCHES), order.index("C"))

    def test_tie_band_promotes_covered_subject_matches_only(self):
        # D, E and G score 0.1 logits below A and the subject matches from
        # another county, and the place-only card C 0.2 or 0.3 below. Of
        # the cards in the preferred county only subject matches move up.
        for case, gap in ((c, g) for c in PREFERENCES for g in (0.2, 0.3)):
            with self.subTest(query=case[1], gap=gap):
                scores = {"A": 0, "C": -gap, "D": -0.1, "E": -0.1, "G": -0.1}
                order, _ = self.ranked(
                    *case, weights=(2.0, 0.5), scores=scores
                )
                self.assertCountEqual(["D", "E", "G"], order[:3])
                self.assertEqual(len(SUBJECT_MATCHES), order.index("C"))

    def test_a_lunar_date_gives_way_to_the_end_of_a_long_topic(self):
        date = "農曆三月"
        for topic, fits in (
            ("水" * 502 + "flood", True),
            ("水" * 503 + "flood", False),
            ("水" * 507 + "flood", False),
            ("水" * 501 + "㍿flood", False),
            ("ox " * 63 + "flood", False),
        ):
            with self.subTest(length=len(topic), fits=fits):
                state = SearchState(
                    topic=topic,
                    unapplied_time={"calendar": "lunar", "text": date},
                )
                text = subject_text(state, None, [])
                suffix = " " + date if fits else ""
                self.assertEqual(state.topic + suffix, text.query)
        alone = SearchState(unapplied_time={"calendar": "lunar", "text": date})
        self.assertEqual(date, subject_text(alone, None, []).query)

    def test_a_place_gives_way_to_the_end_of_a_long_topic(self):
        for topic, last, name in (
            ("ox " * 62 + "eel", "ox eel", "Yunlin"),
            ("ox " * 63 + "eel", "ox eel", None),
            ("ox-" * 63 + "eel", "ox eel", None),
            ("水" * 507 + "鰻魚", "鰻魚", "雲林"),
            ("水" * 510 + "鰻魚", "鰻魚", None),
            # One character that the index reads as four.
            ("水" * 505 + "㍿鰻", "鰻", None),
        ):
            with self.subTest(length=len(topic), name=name):
                text = with_preferred_area(
                    RetrievalText(query=topic), f"prefer:{YUNLIN}"
                )
                self.assertEqual(
                    f"{name} {topic}" if name else topic, text.query
                )
                self.assertTrue(normalize_query(text.query).endswith(last))

    def test_a_place_joins_each_translation_that_has_room(self):
        long = "ox " * 63 + "eel"
        text = RetrievalText(query="鰻魚", query_en=[long, "eel"])
        for code, name in (("10004", "County"), ("10018", "City")):
            found = with_preferred_area(text, f"prefer:{code}")
            self.assertEqual("新竹 鰻魚", found.query)
            self.assertEqual([long, f"Hsinchu {name} eel"], found.query_en)

    def test_a_county_in_its_other_spelling_is_not_added_again(self):
        for query in ("台南市河川水質", "臺南河川水質"):
            with self.subTest(query=query):
                text = with_preferred_area(
                    RetrievalText(query=query), f"prefer:{TAINAN}"
                )
                self.assertEqual(query, text.query)

    def test_generic_words_are_no_subject_evidence(self):
        for query, title, moves in (
            ("rainfall data", "Yunlin County traffic data", 0),
            ("rainfall data", "Yunlin rainfall records", 1),
            ("list of schools", "List of Yunlin bridges", 0),
            ("雨量資料", "雲林縣交通資料", 0),
            ("雨量資料", "雲林縣雨量統計", 1),
            ("資料清單", "雲林縣交通資料", 0),
        ):
            with self.subTest(query=query, title=title):
                card = SimpleNamespace(dataset_id="x", title=title, snippet="")
                found = _with_subject(
                    [card],
                    {"x"},
                    RetrievalText(query=query),
                )
                self.assertEqual({"x"} if moves else set(), found)
