"""Check when an uncertain count becomes a search or a refusal."""

from unittest.mock import patch

from depositarai.api.conversation import planning
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.api.shared.model_calls import ModelCalls
from depositarai.api.shared.model_slots import model_caller
from tests.support.dataset_fixtures import browse_bundle

from .fixtures import PlanningCase, planner_requests


class PlanningBoundaryTests(PlanningCase):
    def test_retry_removes_counts_and_keeps_the_park_and_year(self):
        query = "How many people visited Taijiang National Park last year?"
        topic = "Taijiang National Park"
        first = {"kind": "count", "topic": "people visited " + topic}
        second = {"kind": "new_search", "topic": topic}
        calls = ModelCalls()
        with model_caller(None, calls):
            result = self.scripted_turn(
                query, first, second, first_search=True
            )
        before, after = planner_requests(self.backend)
        self.assertEqual("unusable count", calls.retry_reason)
        self.assertTrue(before["counts"])
        self.assertFalse(after["counts"])
        self.assertEqual(
            ["clarify", "new_search", "unsafe"],
            after["reply_schema"]["properties"]["kind"]["enum"],
        )
        self.assertEqual("unusable", after["second_try"])
        self.assertEqual(before["message"], after["message"])
        self.assertEqual("ok", result.status)
        self.assertEqual(topic, result.state.topic)
        self.assertEqual("2025", result.state.time.start)
        self.assertEqual("2025", result.state.time.end)

    def test_retry_uses_own_words_or_a_filter(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, topic, subject in (
            (
                "How many herons did the survey find in Tainan in 2020?",
                "herons",
                "herons survey",
            ),
            (
                "How many herons did the survey find in Tainan in 2020?",
                "herons",
                "heron",
            ),
            (
                "How many bird species live in Tainan wetlands in 2020?",
                "bird species",
                "bird species live in wetlands",
            ),
            ("台南在2020年有幾隻白鷺鷥？", "白鷺鷥", "白鷺鷥"),
        ):
            with self.subTest(subject=subject):
                first = {"kind": "count", "topic": topic}
                second = {
                    "kind": "new_search",
                    "topic": subject,
                    "roles": {"1": "include", "2": "include"},
                }
                result = self.scripted_turn(
                    query, first, second, first_search=True
                )
                self.assertEqual("ok", result.status)
                self.assertEqual(subject, result.state.topic)
                self.assertEqual("prefer:67000", result.state.place)
                self.assertEqual("2020", result.state.time.start)
                self.assertEqual("2020", result.state.time.end)
                self.assertFalse(result.state.browse)

    def test_bad_retry_searches_the_message_once(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many herons did the survey find in Tainan in 2020?"
        first = {"kind": "count", "topic": "herons"}
        for second in (
            {**first, "outside_schema": True},
            {"kind": "clarify"},
            {"kind": "unsafe"},
            {"kind": "record_question", "outside_schema": True},
            {"kind": "new_search", "topic": "how many"},
            {"kind": "new_search", "topic": "herons owls"},
            {
                "kind": "new_search",
                "roles": {"3": "include"},
                "outside_schema": True,
            },
            {"kind": "new_search", "topic": "unrelated"},
            {"kind": "new_search", "roles": {"1": "unsure", "2": "unsure"}},
            {"error": "planner_incomplete"},
            BackendTimeout(),
            BackendFailure(),
            Busy(),
        ):
            with self.subTest(second=second):
                result = self.scripted_turn(
                    query, first, second, first_search=True
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)
                self.assertEqual(
                    "This is a search for datasets, without a count.",
                    result.message,
                )
                self.assertEqual(2, len(planner_requests(self.backend)))
                self.assertEqual(
                    1, sum(op == "retrieve" for op, *_ in self.backend.calls)
                )

    def test_tainan_maps_use_a_search(self):
        self.engine.search.facets.bundle = browse_bundle()
        for place in ("臺南", "台南"):
            with self.subTest(place=place):
                result = self.scripted_turn(
                    f"有幾張{place}的圖",
                    {"kind": "count", "topic": "圖"},
                    {"kind": "new_search", "topic": "圖"},
                    first_search=True,
                )
                self.assertEqual("圖", result.state.topic)
                self.assertEqual("prefer:67000", result.state.place)

    def test_an_unusable_count_has_the_retry_budget(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many herons did the survey find in Tainan in 2020?"
        first = {"kind": "count", "topic": "herons"}
        with patch.object(planning, "_seconds_left", return_value=4.99):
            result = self.scripted_turn(query, first, first_search=True)
        self.assertEqual("degraded", result.status)
        self.assertEqual(SearchState(topic=query), result.state)
        self.assertEqual(1, len(planner_requests(self.backend)))

    def test_lost_subject_searches_the_message(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many people live in Tainan?"
        for topic in (None, "Tainan"):
            for role in ("include", "near", "unsure", "exclude"):
                with self.subTest(topic=topic, role=role):
                    result = self.scripted_turn(
                        query,
                        {"kind": "count", "topic": "people"},
                        {
                            "kind": "new_search",
                            "topic": topic,
                            "roles": {"1": role},
                        },
                        first_search=True,
                    )
                    self.assertEqual("degraded", result.status)
                    self.assertEqual(SearchState(topic=query), result.state)

    def test_empty_subject_needs_a_usable_filter(self):
        self.engine.search.facets.bundle = browse_bundle()
        first = {"kind": "count", "topic": "herons"}
        for query, topic, role in (
            ("How many herons in 2020?", "2020", "unsure"),
            ("How many herons in 2020?", None, "include"),
            ("2020", None, "unsure"),
        ):
            with self.subTest(query=query, topic=topic, role=role):
                result = self.scripted_turn(
                    query,
                    first,
                    {
                        "kind": "new_search",
                        "topic": topic,
                        "roles": {"1": role},
                    },
                    first_search=True,
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)
        for topic in (None, "2020"):
            with self.subTest(topic=topic):
                result = self.scripted_turn(
                    "2020",
                    first,
                    {"kind": "new_search", "topic": topic},
                    first_search=True,
                )
                self.assertEqual("ok", result.status)
                self.assertTrue(result.state.browse)
                self.assertEqual("2020", result.state.time.start)

    def test_clarify_then_count_searches_the_message(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, topic in (
            ("How many herons were found in Tainan in 2020?", "herons"),
            ("臺南2020年有多少人？", "人"),
        ):
            with self.subTest(query=query):
                result = self.scripted_turn(
                    query,
                    {"kind": "clarify"},
                    {"kind": "count", "topic": topic},
                    first_search=True,
                )
                self.assertEqual(
                    "possible_search",
                    planner_requests(self.backend)[1]["second_try"],
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)
                self.assertTrue(result.search.cards)

    def test_retry_needs_whole_words_and_ordered_han(self):
        for query, topic, subject in (
            ("How many people visited the park in 2020?", "people", "parking"),
            ("How many people visited the park in 2020?", "people", "parrot"),
            ("How many people visited the parking in 2020?", "people", "park"),
            ("水鳥在2020年有幾隻？", "水鳥", "鳥水"),
            ("水鳥在2020年有幾隻？", "水鳥", "水水鳥"),
            ("水鳥在2020年有幾隻？", "水鳥", "水鳥水鳥"),
            ("2020年有幾隻水鳥在台江國家公園？", "水鳥", "台江水鳥"),
        ):
            with self.subTest(subject=subject):
                result = self.scripted_turn(
                    query,
                    {"kind": "count", "topic": topic},
                    {"kind": "new_search", "topic": subject},
                    first_search=True,
                )
                self.assertEqual("degraded", result.status)
                self.assertEqual(SearchState(topic=query), result.state)

    def test_retry_keeps_a_real_subject(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, topic, subject in (
            ("How many people have DID in 2020?", "people", "DID"),
            ("How many birds did the park have in 2020?", "birds", "did"),
            ("How many birds did the park have in 2020?", "birds", "did?"),
            ("How many birds did the park have in 2020?", "birds", "did the"),
            (
                "How many birds did the park have in 2020?",
                "birds",
                "how many did",
            ),
            ("How many maps in Tainan?", "maps", "maps"),
            ("How many studies in 2020?", "studies", "study"),
            (
                "How many temples in Tainan still hold a boat "
                "burning festival?",
                "temples",
                "temples",
            ),
            ("How many datasets about rice in Tainan?", "eels", "rice"),
            ("有幾張臺南的地圖？", "地圖", "地圖"),
            ("林邊溪在2020年有幾隻吳郭魚？", "吳郭魚", "林邊溪吳郭魚"),
            ("水鳥在2020年有幾隻白鷺？", "白鷺", "水鳥白鷺"),
        ):
            with self.subTest(query=query, subject=subject):
                result = self.scripted_turn(
                    query,
                    {"kind": "count", "topic": topic},
                    {"kind": "new_search", "topic": subject},
                    first_search=True,
                )
                self.assertEqual("ok", result.status)
                self.assertEqual(subject, result.state.topic)

    def test_refused_quantity_gets_one_chance_to_search(self):
        query = "去年有多少人去台江國家公園？"
        first = {"kind": "count", "roles": {"1": "include"}}
        second = {"kind": "new_search", "topic": "台江國家公園"}
        result = self.scripted_turn(
            query, first, second, first_search=True, context=None
        )
        self.assertEqual("ok", result.status)
        self.assertEqual("台江國家公園", result.state.topic)
        for bad in (
            {**first, "outside_schema": True},
            {"kind": "unsafe"},
            BackendTimeout(),
        ):
            with self.subTest(bad=bad):
                refused = self.scripted_turn(
                    query, first, bad, first_search=True, context=None
                )
                self.assertEqual("clarification_required", refused.status)
                self.assertEqual("catalog_count", refused.reason)
        result = self.scripted_turn(
            "去年有幾隻水鳥？",
            first,
            {"kind": "new_search", "topic": "水鳥"},
            context=None,
            first_search=True,
        )
        self.assertEqual("水鳥", result.state.topic)

    def test_refusals_that_must_stand(self):
        self.engine.search.facets.bundle = browse_bundle()
        for query, first_search, fields in (
            ("How many surveys in Tainan and Taipei?", True, {}),
            ("How many datasets in Tainan and Taipei?", True, {}),
            ("How many datasets last year?", True, {"context": None}),
            (
                "How many people in 2020?",
                True,
                {"record_question": "Which one?"},
            ),
            (
                "How many people in 2020?",
                False,
                {"record_question": "Which one?"},
            ),
            ("去年有多少人去台江國家公園？", True, {"context": None}),
            ("Birds last year", True, {"context": None}),
            ("How many birds last year?", False, {"context": None}),
            ("How many people live in Tainan and Taipei?", True, {}),
        ):
            with self.subTest(query=query, fields=fields):
                first = {"kind": "count"}
                if query.startswith("去年"):
                    first["kind"] = "years"
                result = self.scripted_turn(
                    query, first, first_search=first_search, **fields
                )
                self.assertEqual("clarification_required", result.status)
                self.assertEqual("catalog_count", result.reason)

    def test_unreadable_then_count_never_asks_a_third_time(self):
        self.engine.search.facets.bundle = browse_bundle()
        query = "How many herons did the survey find in Tainan in 2020?"
        result = self.scripted_turn(
            query,
            {"error": "planner_incomplete"},
            {"kind": "count", "topic": "herons"},
            first_search=True,
        )
        self.assertEqual("degraded", result.status)
        self.assertEqual(SearchState(topic=query), result.state)
        self.assertEqual(2, len(planner_requests(self.backend)))
