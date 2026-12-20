"""Keep area evidence and named features in the text that ranks a turn."""

from types import SimpleNamespace
from unittest.mock import patch

from search.api.conversation.catalog_answers import _with_subject
from search.api.retrieval.engine import RetrievalEngine
from search.api.retrieval.schemas import RetrievalText
from search.api.shared import catalog
from search.reranker.contract import rank_scores
from search.tests.conversation_test_support import CLOCK, ConversationHTTPCase
from search.tests.fixtures import KEY, include, report, result

YUNLIN = "10009"
CHIAYI = "10010"
CHIAYI_TOWN = "10010010"
YUNLIN_TOWN = "10009010"

# An invented catalog. A names the preferred county only in its title. B
# and the fillers F match the subject in another county. C lies in the
# preferred county and does not match the subject. D, E and G lie in it
# and match the subject: D names the county, E does not and G shortens it.
CATALOG = {
    "zh": {
        "place": "雲林縣",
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
        "place": "yunlin county",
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


def _rows(language):
    for index, (label, title, town) in enumerate(CATALOG[language]["rows"], 1):
        row = result(index, 1.0)
        row.update(title=title, notes=title, tags=[])
        yield label, row, town


def _extent(town):
    if town is None:
        return {"extent": {"provenance": "unknown"}}
    return {"extent": {"provenance": "geometry", "codes": [town]}}


def _contains(text, passage, term):
    return term in text.casefold() and term in passage.casefold()


class FixtureCatalog:
    """Serve lexical retrieval and reranking over the invented catalog.

    Both count a subject or place term that the query and the passage
    share. The reranker weighs the subject above the place, as a
    cross-encoder weighs the need above a qualifier. ``scores`` fixes the
    score of some cards by label.
    """

    def __init__(self, language, weights=(4.0, 1.0), scores=None):
        self.terms = CATALOG[language]
        self.weights, self.scores = weights, scores or {}
        self.titles = {title: label for label, title, _ in self.terms["rows"]}
        rows = list(_rows(language))
        self.rows = [row for _, row, _ in rows]
        self.labels = {row["dataset_id"]: label for label, row, _ in rows}

    def shared(self, text, passage):
        return tuple(
            _contains(text, passage, self.terms[name])
            for name in ("subject", "place")
        )

    def retrieve(self, payload):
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

    def rerank(self, payload):
        scores = []
        for passage in payload["passages"]:
            subject, place = self.shared(payload["query"], passage)
            score = self.weights[0] * subject + self.weights[1] * place - 2
            title = max(filter(passage.__contains__, self.titles), key=len)
            scores.append(self.scores.get(self.titles[title], score))
        return rank_scores(scores)


def place_decision(operation, text, role="area"):
    return {
        "operation": operation,
        "source": "turn",
        "text": text,
        "reference": "named",
        "role": role,
    }


PREFERENCES = (
    (
        "zh",
        "找雲林縣的魚類調查",
        "雲林縣的魚類調查",
        place_decision("keep", "雲林縣"),
    ),
    (
        "en",
        "Find Yunlin County fish surveys",
        "Yunlin County fish surveys",
        place_decision("set", "Yunlin County", "preference"),
    ),
)


class AreaPreferenceRankingTests(ConversationHTTPCase):
    def setUp(self):
        # Both languages share the identifiers and the coverage.
        metadata = {
            row["dataset_id"]: _extent(town) for _, row, town in _rows("zh")
        }
        self.enterContext(
            patch.object(catalog, "read_facet_metadata", return_value=metadata)
        )
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def ranked(self, language, query, topic, decision, **scoring):
        index = FixtureCatalog(language, **scoring)
        self.use_model_output(
            action="new_search", topic=topic, decisions={"place": decision}
        )
        backend_call = self.backend.call

        async def call(operation, payload, timeout):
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
        for language, query, topic, decision in PREFERENCES:
            with self.subTest(query=query):
                order, strong = self.ranked(language, query, topic, decision)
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
                self.assertEqual(["D", "E", "G"], order[:3])
                self.assertEqual(len(SUBJECT_MATCHES), order.index("C"))

    def test_generic_words_are_no_subject_evidence(self):
        for query, title, moves in (
            ("Yunlin County rainfall data", "Yunlin County traffic data", 0),
            ("Yunlin County rainfall data", "Yunlin rainfall records", 1),
            ("list of schools in Yunlin County", "List of Yunlin bridges", 0),
            ("雲林縣雨量資料", "雲林縣交通資料", 0),
            ("雲林縣雨量資料", "雲林縣雨量統計", 1),
            ("雲林縣的資料清單", "雲林縣交通資料", 0),
        ):
            with self.subTest(query=query, title=title):
                card = SimpleNamespace(dataset_id="x", title=title, snippet="")
                found = _with_subject(
                    [card],
                    {"x"},
                    f"prefer:{YUNLIN}",
                    RetrievalText(query=query),
                )
                self.assertEqual({"x"} if moves else set(), found)


class FeatureRankTextTests(ConversationHTTPCase):
    """Keep a named feature in every ranking form across two turns."""

    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def first_and_refined(self, query, topic, decision, forms):
        self.backend.english = {"topic_en": forms["query_en"]}
        self.backend.translation = {"topic_zh": forms["query_zh"]}
        self.use_model_output(
            action="new_search", topic=topic, decisions={"place": decision}
        )
        first = self.send(query=query).json()
        self.assertEqual("ok", first["status"], first)
        previous = {"source": "previous", "text": "previous"}
        self.use_model_output(
            action="refine",
            topic=None,
            formats=include("CSV"),
            decisions={
                "subject": {"operation": "keep", **previous},
                "time": {"operation": "keep", "source": "turn", "text": "-"},
                "format": {
                    "operation": "set",
                    "source": "turn",
                    "text": "CSV",
                },
                "place": {"operation": "keep", **previous},
            },
        )
        refined = self.send(
            query="CSV only" if query.isascii() else "只要 CSV",
            state=first["state"],
            previous_search=first["retrieval_text"],
        ).json()
        self.assertEqual("ok", refined["status"], refined)
        return first, refined

    def test_river_basin_keeps_its_name_in_every_form(self):
        cases = (
            (
                "找雲林溪流域魚類調查",
                "雲林溪流域魚類調查",
                "雲林",
                {"query_zh": None, "query_en": ["Yunlin River basin fish"]},
            ),
            (
                "Find Yunlin River basin fish surveys",
                "Yunlin River basin fish surveys",
                "Yunlin",
                {"query_zh": "雲林溪流域魚類調查", "query_en": []},
            ),
        )
        decisions = (
            ("keep", "area", f"prefer:{YUNLIN}"),
            ("set", "preference", f"prefer:{YUNLIN}"),
        )
        for query, topic, place, forms in cases:
            for operation, role, key in decisions:
                with self.subTest(query=query, operation=operation, key=key):
                    decision = place_decision(operation, place, role)
                    for turn in self.first_and_refined(
                        query, topic, decision, forms
                    ):
                        self.assertEqual(key, turn["state"]["place"])
                        self.assertEqual(topic, turn["state"]["topic"])
                        self.assertEqual(
                            {"query": topic, **forms}, turn["retrieval_text"]
                        )


class PreferenceReplayTests(ConversationHTTPCase):
    """Replay a saved search against a kept, replaced or removed area."""

    def test_replay_keeps_the_current_preference_only(self):
        state = {"topic": "雲林縣的魚類調查", "place": f"prefer:{YUNLIN}"}
        saved = {
            "query": "雲林縣的魚類調查",
            "query_zh": None,
            "query_en": ["fish surveys in Yunlin County"],
        }
        stripped = {
            "query": "魚類調查",
            "query_zh": None,
            "query_en": ["fish surveys"],
        }
        replace = {"group": "place", "area": f"county:{CHIAYI}"}
        for edit, area, expected in (
            ({"op": "repeat"}, f"prefer:{YUNLIN}", saved),
            ({"op": "update", "value": replace}, f"county:{CHIAYI}", stripped),
            ({"op": "remove", "group": "place"}, None, stripped),
        ):
            with (
                self.subTest(edit=edit),
                patch.object(RetrievalEngine, "supports_place", True),
            ):
                reply = self.client.post(
                    "/v1/turn",
                    headers={"Authorization": "Bearer " + KEY},
                    json={
                        "context": CLOCK,
                        "edit": edit,
                        "state": state,
                        "retrieval_text": saved,
                    },
                )
                self.assertEqual(200, reply.status_code, reply.text)
                body = reply.json()
                self.assertEqual(area, body["state"].get("place"))
                self.assertEqual(expected, body["retrieval_text"])
