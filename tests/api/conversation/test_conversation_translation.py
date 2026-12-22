"""Translate search topics for retrieval, ranking and session reuse."""

import asyncio
import json
import unittest
from time import time as wall_time
from typing import ClassVar
from unittest.mock import AsyncMock, Mock, patch

import pytest

from search.api.conversation import translation
from search.api.conversation.engine import (
    TRANSLATION_DEADLINE_S,
    ConversationEngine,
)
from search.api.conversation.wire_types import SearchState
from search.api.conversation.worker import ConversationBackend
from search.api.shared.admission import (
    SESSION_EXPIRY_HEADER,
    SESSION_HEADER,
    Busy,
)
from search.api.shared.backend import BackendFailure, BackendTimeout
from search.api.shared.stages import capture_stages
from search.reranker.contract import rank_scores
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationHTTPFixture,
    include,
    report,
)

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ConversationHTTPTests(ConversationHTTPCase):
    def test_raw_translation_adapter_failure_keeps_original_query(self):
        original = self.backend.call

        async def call(operation, payload, timeout):
            if operation == "conversation_translate":
                raise self.error
            return await original(operation, payload, timeout)

        self.backend.call = call
        for query, topic in (
            ("Find coral reef surveys", "coral reef surveys"),
            ("找珊瑚礁监测", "珊瑚礁监测"),
        ):
            self.backend.plan = {**PLAN, "topic": topic}
            for self.error in (TimeoutError, RuntimeError, OSError):
                with self.subTest(query=query, error=self.error):
                    response = self.send(query=query)
                    self.assertEqual(200, response.status_code, response.text)
                    self.assertEqual(
                        {"query": topic, "query_zh": None, "query_en": []},
                        response.json()["retrieval_text"],
                    )

    def test_f12_translation_does_not_hide_admission_or_programming_errors(
        self,
    ):
        original = self.backend.call

        async def call(operation, payload, timeout):
            if operation == "conversation_translate":
                raise Busy("fixture admission")
            return await original(operation, payload, timeout)

        for query, topic in (
            ("Find coral reef surveys", "coral reef surveys"),
            ("找珊瑚礁監測", "珊瑚礁監測"),
            ("找珊瑚礁监测", "珊瑚礁监测"),
        ):
            self.backend.plan = {**PLAN, "topic": topic}
            with self.subTest(query=query, error="admission"):
                with patch.object(self.backend, "call", call):
                    self.assertEqual(503, self.send(query=query).status_code)
            with self.subTest(query=query, error="validation"):
                with patch(
                    "search.api.conversation.engine.checked_forms",
                    side_effect=AttributeError("fixture programming error"),
                ):
                    self.assertEqual(500, self.send(query=query).status_code)

    def test_english_topic_ranks_chinese_metadata_with_its_chinese_topic(
        self,
    ):
        topic, chinese = "coral reef survey", "珊瑚礁調查"
        self.backend.plan = {**PLAN, "topic": topic, "topic_zh": chinese}
        self.backend.retrieval = report(topic, count=4)
        for row in self.backend.retrieval["results"][:2]:
            row.update(
                title="Coral reef fish survey",
                notes="Monthly fish counts on two reef transects.",
                tags=["coral reef"],
            )
        original = self.backend.call

        async def scored(operation, payload, timeout):
            value = await original(operation, payload, timeout)
            if operation == "rerank":
                return rank_scores(
                    [2.0, -8.0]
                    if payload["query"] == chinese
                    else [-1.0, -7.0]
                )
            return value

        self.backend.call = scored
        value = self.send(query="coral reef survey data").json()
        self.assertEqual("ok", value["status"], value)
        # Retrieval keeps the user's topic; only ranking uses the Chinese one.
        calls = {c[0]: c[1] for c in self.backend.calls}
        self.assertEqual(topic, calls["retrieve"]["query"])
        self.assertEqual(
            [(topic, 2), (chinese, 2)],
            [
                (c[1]["query"], len(c[1]["passages"]))
                for c in self.backend.calls
                if c[0] == "rerank"
            ],
        )
        search = value["search"]
        self.assertEqual(
            [IDS[2], IDS[0], IDS[1], IDS[3]],
            [card["dataset_id"] for card in search["cards"]],
        )
        self.assertEqual([2.0, -1.0, -7.0, -8.0], search["rerank_scores"])
        self.assertEqual(2, search["relevant_count"])
        # The plan records the Chinese topic; the state does not keep it.
        self.assertEqual(chinese, value["plan"]["topic_zh"])
        self.assertEqual(
            {**SearchState().model_dump(), "topic": topic}, value["state"]
        )


class ChineseTopicTests(unittest.TestCase):
    """A searched topic that is not Chinese gets one checked translation,
    used only to rank Chinese metadata; it never fails or changes the turn.
    """

    def setUp(self):
        self.http = ConversationHTTPFixture(self)
        self.backend = self.http.backend
        self.backend.plan = {**PLAN, "topic": "coral reef survey"}
        self.backend.translation = {"topic_zh": "珊瑚礁調查"}
        self.expires_at_ms = int(wall_time() * 1000) + 60_000
        self.use_session("a")

    def use_session(self, key, *, expiry=None):
        if expiry is None:
            expiry = self.expires_at_ms
        self.http.headers.update(
            {SESSION_HEADER: key * 64, SESSION_EXPIRY_HEADER: str(expiry)}
        )

    def turn(self, **body):
        self.backend.calls.clear()
        value = self.http.turn(**body).json()
        self.assertEqual("ok", value["status"], value)
        return value

    def translated(self):
        return [
            payload["topic"]
            for operation, payload, _ in self.backend.calls
            if operation == "conversation_translate"
        ]

    def ranked(self):
        return [
            payload["query"]
            for operation, payload, _ in self.backend.calls
            if operation == "rerank"
        ]

    def test_a_topic_not_in_chinese_ranks_chinese_metadata_translated(self):
        value = self.turn(query="coral reef survey data")
        self.assertEqual(
            [
                "scope",
                "conversation_plan",
                "conversation_translate",
                "retrieve",
                "rerank",
            ],
            [c[0] for c in self.backend.calls],
        )
        self.assertEqual(
            ({"topic": "coral reef survey"}, TRANSLATION_DEADLINE_S),
            self.backend.calls[2][1:],
        )
        # Retrieval and the state keep the topic, and retrieval also
        # searches with its Chinese form. The fixture's rows are Chinese, so
        # all of them rank with that form.
        self.assertEqual(
            "coral reef survey", self.backend.calls[3][1]["query"]
        )
        self.assertEqual(
            ["珊瑚礁調查"], self.backend.calls[3][1]["alternates"]
        )
        self.assertEqual(["珊瑚礁調查"], self.ranked())
        self.assertEqual("珊瑚礁調查", value["plan"]["topic_zh"])
        self.assertEqual(
            {**SearchState().model_dump(), "topic": "coral reef survey"},
            value["state"],
        )
        self.assertIn("conversation_translate", value["timing_ms"])

    def test_translation_reuse_is_scoped_to_the_current_session(self):
        forms = {"a": "珊瑚礁調查", "b": "珊瑚礁普查"}
        cards = []
        for key, translated_topic in forms.items():
            self.use_session(key)
            self.backend.translation = {"topic_zh": translated_topic}
            result = self.turn(query="coral reef survey data")
            self.assertEqual(["coral reef survey"], self.translated())
            self.assertEqual(translated_topic, result["plan"]["topic_zh"])
            cards.append(result["search"]["cards"])
        self.assertEqual(cards[0], cards[1])

        self.backend.plan.update(
            action="refine", topic=None, formats=include("CSV")
        )
        for key, translated_topic in forms.items():
            self.use_session(key)
            result = self.turn(
                query="CSV only", state={"topic": "coral reef survey"}
            )
            self.assertEqual([], self.translated())
            self.assertEqual(translated_topic, result["plan"]["topic_zh"])
            self.assertEqual([translated_topic], self.ranked())

    def test_reset_discards_only_that_sessions_translation(self):
        for key in ("a", "b"):
            self.use_session(key)
            self.turn(query="coral reef survey data")
        cleared = self.http.client.delete(
            "/v1/session-scores", headers=self.http.headers
        )
        self.assertEqual(204, cleared.status_code)
        self.use_session("a")
        self.turn(query="coral reef survey data")
        self.assertEqual([], self.translated())
        for key in ("b", "c"):
            self.use_session(key)
            self.turn(query="coral reef survey data")
            self.assertEqual(["coral reef survey"], self.translated())

    def test_expired_and_unscoped_turns_do_not_reuse_translations(self):
        now = wall_time()
        expiry = int(now * 1000) + 60_000
        self.use_session("a", expiry=expiry)
        self.turn(query="coral reef survey data")
        with patch("search.api.shared.admission.time") as clock:
            clock.time.return_value = now + 61
            self.turn(query="coral reef survey data")
        self.assertEqual(["coral reef survey"], self.translated())

        del self.http.headers[SESSION_HEADER]
        del self.http.headers[SESSION_EXPIRY_HEADER]
        for _ in range(2):
            self.turn(query="coral reef survey data")
            self.assertEqual(["coral reef survey"], self.translated())

    def test_a_refinement_translates_its_kept_topic_once(self):
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("CSV"),
        }
        state = {"topic": "coral reef survey"}
        for query, translated in (
            ("CSV only", ["coral reef survey"]),
            ("only CSV files", []),
        ):
            with self.subTest(query=query):
                value = self.turn(query=query, state=state)
                self.assertEqual(translated, self.translated())
                self.assertEqual(["珊瑚礁調查"], self.ranked())
                self.assertEqual("珊瑚礁調查", value["plan"]["topic_zh"])
                self.assertEqual(
                    bool(translated),
                    "conversation_translate" in value["timing_ms"],
                )

    def test_a_plan_with_a_chinese_form_keeps_it(self):
        self.backend.plan = {
            **PLAN,
            "topic": "coral reef",
            "topic_zh": "珊瑚礁",
        }
        value = self.turn(query="coral reef data")
        self.assertEqual([], self.translated())
        self.assertEqual("珊瑚礁", value["plan"]["topic_zh"])

    def assert_year_edit_preserves_text(self, previous, alternates, ranked):
        first = next(p for op, p, _ in self.backend.calls if op == "retrieve")
        self.assertEqual(alternates, first.get("alternates"))
        self.assertEqual(ranked, self.ranked())
        self.backend.calls.clear()
        response = self.http.client.post(
            "/v1/turn",
            headers=self.http.headers,
            json={
                "state": previous["state"],
                "retrieval_text": previous["retrieval_text"],
                "edit": {
                    "op": "add",
                    "value": {
                        "group": "time",
                        "start_year": 2024,
                        "end_year": 2024,
                    },
                },
            },
        )
        self.assertEqual(200, response.status_code, response.text)
        year = {"start": "2024-01-01", "end": "2024-12-31"}
        result = response.json()
        self.assertEqual("ok", result["status"])
        self.assertEqual({**previous["state"], "time": year}, result["state"])
        (edited,) = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertEqual(
            {**first, "conditions": {**first["conditions"], "time": year}},
            edited,
        )
        self.assertEqual(ranked, self.ranked())
        operations = [op for op, _, _ in self.backend.calls]
        for model in ("scope", "conversation_plan", "conversation_translate"):
            self.assertEqual(0, operations.count(model))

    def test_year_edit_preserves_the_planners_chinese_search_term(self):
        self.backend.plan = {
            **PLAN,
            "topic": "coral reef",
            "topic_zh": "珊瑚礁",
        }
        first = self.turn(query="coral reef data")
        self.assertEqual([], self.translated())
        self.assert_year_edit_preserves_text(first, ["珊瑚礁"], ["珊瑚礁"])

    def test_year_edit_preserves_omitted_translation_with_a_warm_cache(self):
        self.backend.plan = {**PLAN, "topic": "河川水質"}
        self.backend.english = {"topic_en": ["river water quality"]}
        fixture = self.backend.call

        async def call(operation, payload, timeout):
            value = await fixture(operation, payload, timeout)
            if operation == "retrieve":
                value["results"][0].update(
                    title="River water quality", notes="Water samples", tags=[]
                )
            return value

        self.backend.call = call
        self.turn(query="河川水質")
        self.assertEqual([["river water quality"]], self.retrieved())
        self.assertIn("river water quality", self.ranked())
        first = self.turn(query="河川水質，只要英文資料")
        self.assert_year_edit_preserves_text(first, None, ["河川水質"])

    def retrieved(self):
        return [
            payload.get("alternates")
            for operation, payload, _ in self.backend.calls
            if operation == "retrieve"
        ]

    def test_a_chinese_topic_also_retrieves_and_ranks_in_english(self):
        self.backend.english = {
            "topic_en": [
                "coral reef survey",
                "reef survey",
                "Coral Reef Survey",
            ]
        }
        retrieval = report("珊瑚礁調查", count=4)
        for row in retrieval["results"][:2]:
            row.update(
                title="Coral reef fish survey",
                notes="Monthly fish counts on two reef transects.",
                tags=["coral reef"],
            )
        self.backend.retrieval = retrieval
        for plan, state, translated in (
            ({**PLAN, "topic": "珊瑚礁調查"}, {}, ["珊瑚礁調查"]),
            # A refinement keeps the topic and its English forms.
            (
                {**PLAN, "action": "refine", "topic": None},
                {"topic": "珊瑚礁調查"},
                [],
            ),
        ):
            with self.subTest(plan=plan):
                self.backend.plan = plan
                value = self.turn(query="珊瑚礁調查資料", state=state)
                self.assertEqual(translated, self.translated())
                self.assertEqual(
                    [["coral reef survey", "reef survey"]], self.retrieved()
                )
                # English rows rank with the translation, Chinese rows
                # with the topic; the synonym only retrieves.
                self.assertEqual(
                    ["coral reef survey", "珊瑚礁調查"], self.ranked()
                )
                self.assertIsNone(value["plan"]["topic_zh"])
                self.assertEqual("珊瑚礁調查", value["state"]["topic"])
                self.assertEqual(
                    bool(translated),
                    "conversation_translate" in value["timing_ms"],
                )

    def test_unusable_english_forms_search_as_before(self):
        for index, reply in enumerate(
            (
                {"topic_en": []},
                {"topic_en": ["珊瑚礁", "coral reef"]},
                {"topic_en": ["null", "coral reef"]},
                {"topic_en": ["/", "coral reef"]},
                {"topic_en": ["coral\u200breef"]},
                {"topic_en": ["x" * 129]},
                {"topic_en": "coral reef"},
                {"topic_en": ["a", "b", "c", "d"]},
                {"topic_en": [1]},
                {"topic_zh": "珊瑚礁"},
            )
        ):
            with self.subTest(reply=reply):
                topic = f"珊瑚礁調查 {index}"
                self.backend.plan = {**PLAN, "topic": topic}
                self.backend.english = reply
                value = self.turn(query=f"{topic} 資料")
                self.assertEqual([topic], self.translated())
                self.assertEqual([None], self.retrieved())
                self.assertEqual([topic], self.ranked())
                self.assertEqual(topic, value["state"]["topic"])

    def test_a_place_exclusion_or_language_wording_translates_nothing(self):
        self.backend.plan = {**PLAN, "topic": "河川水質"}
        self.turn(query="河川水質資料，不要台北")
        self.assertEqual([], self.translated())
        self.assertEqual([None], self.retrieved())
        self.turn(query="河川水質，只要英文資料")
        self.assertEqual([], self.translated())
        self.assertEqual([None], self.retrieved())

    def test_a_reply_that_is_not_one_checked_chinese_phrase_is_unused(self):
        for index, reply in enumerate(
            (
                {"topic_zh": "coral reef survey"},
                {"topic_zh": "/null"},
                {"topic_zh": "PM2.5"},
                {"topic_zh": "珊瑚\u200b礁"},
                {"topic_zh": "珊瑚礁" * 86},
                {"topic_zh": None},
                {"topic_zh": 1},
                {"topic_zh": "珊瑚礁", "note": "x"},
                ["珊瑚礁"],
            )
        ):
            with self.subTest(reply=reply):
                topic = f"reef survey {index}"
                self.backend.plan = {**PLAN, "topic": topic}
                self.backend.translation = reply
                value = self.turn(query=f"{topic} data")
                self.assertEqual([topic], self.translated())
                self.assertEqual([topic], self.ranked())
                self.assertIsNone(value["plan"]["topic_zh"])
                self.assertEqual(topic, value["state"]["topic"])

    def test_a_failed_or_late_translation_ranks_without_it_and_retries(self):
        fixture = self.backend.call

        async def call(operation, payload, timeout):
            if operation == "conversation_translate" and self.error:
                self.backend.calls.append((operation, payload, timeout))
                raise self.error
            return await fixture(operation, payload, timeout)

        self.backend.call = call
        for self.error in (
            BackendFailure("private error"),
            BackendTimeout("deadline"),
            None,
        ):
            with self.subTest(error=self.error):
                value = self.turn(query="coral reef survey data")
                # Failures are not cached: each turn asks again.
                self.assertEqual(["coral reef survey"], self.translated())
                expected = None if self.error else "珊瑚礁調查"
                self.assertEqual(expected, value["plan"]["topic_zh"])
                self.assertEqual(
                    ["coral reef survey" if self.error else "珊瑚礁調查"],
                    self.ranked(),
                )
                self.assertEqual("coral reef survey", value["state"]["topic"])

    def test_recent_topics_are_kept_by_case_folded_text(self):
        replies = iter(["珊瑚礁", "紅樹林", "海溫", "紅樹林"])
        fixture = self.backend.call

        async def call(operation, payload, timeout):
            if operation == "conversation_translate":
                self.backend.translation = {"topic_zh": next(replies)}
            return await fixture(operation, payload, timeout)

        self.backend.call = call
        translated = []
        with patch("search.api.conversation.engine.TRANSLATION_CACHE_SIZE", 2):
            for topic in (
                "coral reef",
                "Coral  Reef",
                "mangrove",
                "coral reef",
                "sea temperature",
                "mangrove",
            ):
                self.backend.plan = {**PLAN, "topic": topic}
                self.turn(query=topic)
                translated += self.translated()
        # The oldest of two kept topics, mangrove, gave way to the third.
        self.assertEqual(
            ["coral reef", "mangrove", "sea temperature", "mangrove"],
            translated,
        )


def test_topic_translation_propagates_cancellation():
    engine = Mock()
    engine.search._score_session_active.return_value = False
    call = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            ConversationEngine.topic_forms(engine, "reef", call, "r", None)
        )


class TranslationWorkerTests(unittest.TestCase):
    REQUEST: ClassVar[dict[str, str]] = {"topic": "coral reef survey"}

    def generate(self, output, payload=REQUEST):
        planner = Mock()
        planner.generate.return_value = output
        value = translation.generate(payload, planner)
        return value, planner.generate.call_args

    def test_one_short_generation_reads_the_topic_as_data(self):
        with capture_stages(True, metrics=True) as trace:
            value, call = self.generate(
                {
                    "status": "ok",
                    "visible_output": '{"topic_zh": " 珊瑚礁\u3000調查 "}',
                    "eval_count": 19,
                }
            )
        calls = trace.turn_data()["model_calls"]["conversation_translate"]
        self.assertEqual(19, calls[0]["eval_count"])
        self.assertEqual({"topic_zh": "珊瑚礁 調查"}, value)
        prompt, message, schema = call.args
        self.assertEqual(translation.PROMPT, prompt)
        self.assertEqual({"topic": "coral reef survey"}, json.loads(message))
        self.assertEqual(translation.SCHEMA, schema)
        self.assertEqual({"think": "low"}, call.kwargs)

    def test_output_that_is_not_chinese_is_none(self):
        for text in ("coral reef survey", "/null", "PM2.5", "珊瑚\u200b礁"):
            with self.subTest(text=text):
                value, _ = self.generate(
                    {
                        "status": "ok",
                        "visible_output": json.dumps({"topic_zh": text}),
                    }
                )
                self.assertEqual({"topic_zh": None}, value)

    def test_invalid_requests_and_outputs_raise(self):
        complete = {"status": "ok", "visible_output": '{"topic_zh": "珊瑚礁"}'}
        for payload, output in (
            ({}, complete),
            ({"topic": ""}, complete),
            ({"topic": 1}, complete),
            ({"topic": "reef", "state": {}}, complete),
            (self.REQUEST, {"status": "incomplete", "visible_output": ""}),
            (self.REQUEST, {"status": "ok", "visible_output": "珊瑚礁"}),
            (
                self.REQUEST,
                {"status": "ok", "visible_output": '{"topic_zh": 1}'},
            ),
            (
                self.REQUEST,
                {"status": "ok", "visible_output": '{"zh": "珊瑚礁"}'},
            ),
        ):
            with (
                self.subTest(payload=payload, output=output),
                self.assertRaises((ValueError, TypeError)),
            ):
                self.generate(output, payload)

    def test_a_chinese_topic_gets_checked_english_forms(self):
        for output, expected in (
            (
                [
                    "sea surface temperature",
                    " SST ",
                    "sea  surface temperature",
                ],
                ["sea surface temperature", "SST"],
            ),
            (["Sun Moon Lake", "日月潭", "PM2.5"], ["Sun Moon Lake", "PM2.5"]),
            (["日月潭", "Sun Moon Lake"], []),
            (["None"], []),
        ):
            with self.subTest(output=output):
                value, call = self.generate(
                    {
                        "status": "ok",
                        "visible_output": json.dumps({"topic_en": output}),
                    },
                    {"topic": "海水表面溫度"},
                )
                self.assertEqual({"topic_en": expected}, value)
                prompt, message, schema = call.args
                self.assertEqual(translation.ENGLISH_PROMPT, prompt)
                self.assertEqual(
                    {"topic": "海水表面溫度"}, json.loads(message)
                )
                self.assertEqual(translation.ENGLISH_SCHEMA, schema)
                self.assertEqual({"think": "low"}, call.kwargs)
        for output in (
            '{"topic_en": "SST"}',
            '{"topic_en": ["a", "b", "c", "d"]}',
            '{"topic_zh": "海溫"}',
        ):
            with self.subTest(output=output), self.assertRaises(ValueError):
                self.generate(
                    {"status": "ok", "visible_output": output},
                    {"topic": "海水表面溫度"},
                )

    def test_the_worker_dispatches_to_the_answer_model(self):
        with (
            patch.object(translation, "ModelTransport") as transport,
            patch.object(translation, "LocalPlanner") as model,
        ):
            model.return_value.generate.return_value = {
                "status": "ok",
                "visible_output": '{"topic_zh": "珊瑚礁"}',
            }
            self.assertEqual(
                {"topic_zh": "珊瑚礁"},
                ConversationBackend().dispatch(
                    "conversation_translate", {"topic": "coral reef"}
                ),
            )
        transport.assert_called_once_with("answer", keep_alive=-1)
