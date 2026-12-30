"""Translate search topics for retrieval, ranking and session reuse."""

import asyncio
import json
import unittest
from time import time as wall_time
from typing import ClassVar
from unittest.mock import AsyncMock, Mock, patch

import pytest

from depositarai.api.conversation import translation
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute.search import (
    TRANSLATION_DEADLINE_S,
    topic_forms,
)
from depositarai.api.conversation.turn.ask import reply_schema
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared.admission import (
    SESSION_EXPIRY_HEADER,
    SESSION_HEADER,
    Busy,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.api.shared.session_cache import SIZES, SessionCache
from depositarai.api.shared.stages import capture_stages
from depositarai.reranker.contract import rank_scores
from tests.support.answer_model import answering
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    ConversationHTTPFixture,
    in_memory,
    report,
)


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
                    "depositarai.api.conversation.execute.search.checked_forms",
                    side_effect=ValueError("fixture programming error"),
                ):
                    with self.assertLogs(level="WARNING") as logs:
                        reply = self.send(query=query)
                self.assertEqual(503, reply.status_code)
                self.assertEqual(
                    json.loads(logs.records[0].getMessage())["kind"],
                    "ValueError",
                )

    def test_english_topic_ranks_chinese_metadata_with_its_chinese_topic(
        self,
    ):
        topic, chinese = "coral reef survey", "珊瑚礁調查"
        self.backend.translation = {"topic_zh": chinese}
        self.backend.plan = {**PLAN, "topic": topic}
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
        # The reply records the Chinese topic; the state does not keep it.
        self.assertEqual(chinese, value["retrieval_text"]["query_zh"])
        self.assertEqual(
            {**SearchState().model_dump(), "topic": topic}, value["state"]
        )


def chinese_form(reply):
    return reply["retrieval_text"]["query_zh"]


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
        self.assertEqual("珊瑚礁調查", chinese_form(value))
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
            self.assertEqual(translated_topic, chinese_form(result))
            cards.append(result["search"]["cards"])
        self.assertEqual(cards[0], cards[1])

        self.backend.plan.update(kind="refine", topic=None)
        for key, translated_topic in forms.items():
            self.use_session(key)
            result = self.turn(
                query="CSV only", state={"topic": "coral reef survey"}
            )
            self.assertEqual([], self.translated())
            self.assertEqual(translated_topic, chinese_form(result))
            self.assertEqual([translated_topic], self.ranked())

    def test_expired_and_unscoped_turns_do_not_reuse_translations(self):
        now = wall_time()
        expiry = int(now * 1000) + 60_000
        self.use_session("a", expiry=expiry)
        self.turn(query="coral reef survey data")
        with patch("depositarai.api.shared.admission.time") as clock:
            clock.time.return_value = now + 61
            self.turn(query="coral reef survey data")
        self.assertEqual(["coral reef survey"], self.translated())

        del self.http.headers[SESSION_HEADER]
        del self.http.headers[SESSION_EXPIRY_HEADER]
        for _ in range(2):
            self.turn(query="coral reef survey data")
            self.assertEqual(["coral reef survey"], self.translated())

    def test_a_refinement_translates_its_kept_topic_once(self):
        self.backend.plan = {**PLAN, "kind": "refine", "topic": None}
        state = {"topic": "coral reef survey"}
        for query, translated in (
            ("CSV only", ["coral reef survey"]),
            ("only CSV files", []),
        ):
            with self.subTest(query=query):
                value = self.turn(query=query, state=state)
                self.assertEqual(translated, self.translated())
                self.assertEqual(["珊瑚礁調查"], self.ranked())
                self.assertEqual("珊瑚礁調查", chinese_form(value))
                self.assertEqual(
                    bool(translated),
                    "conversation_translate" in value["timing_ms"],
                )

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

    def test_year_edit_preserves_the_chinese_search_term(self):
        first = self.turn(query="coral reef survey data")
        self.assert_year_edit_preserves_text(
            first, ["珊瑚礁調查"], ["珊瑚礁調查"]
        )

    def test_retry_of_an_empty_search_retries_a_failed_translation(self):
        self.backend.retrieval = report("coral reef survey", count=0)
        self.backend.fail = "conversation_translate"
        first = self.turn(query="coral reef survey data")
        self.assertEqual([], first["search"]["cards"])
        self.assertTrue(first["search_words"]["translation_unavailable"])
        self.backend.fail = None
        self.backend.retrieval = None
        self.backend.calls.clear()
        response = self.http.client.post(
            "/v1/turn",
            headers=self.http.headers,
            json={
                "state": first["state"],
                "retrieval_text": first["retrieval_text"],
                "edit": {"op": "repeat"},
            },
        )
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(["coral reef survey"], self.translated())
        self.assertEqual("珊瑚礁調查", chinese_form(response.json()))

    def test_year_edit_preserves_the_english_forms(self):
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
        first = self.turn(query="河川水質")
        self.assertEqual([["river water quality"]], self.retrieved())
        self.assert_year_edit_preserves_text(
            first, ["river water quality"], self.ranked()
        )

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
        topic = "珊瑚礁調查"
        for plan, state, translated in (
            ({**PLAN, "topic": topic}, {}, [topic]),
            # A refinement keeps the topic and its English forms.
            ({"kind": "refine", "topic": topic}, {"topic": topic}, []),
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
                self.assertIsNone(chinese_form(value))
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
                self.assertIsNone(chinese_form(value))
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
                self.assertEqual(expected, chinese_form(value))
                self.assertEqual(
                    ["coral reef survey" if self.error else "珊瑚礁調查"],
                    self.ranked(),
                )
                self.assertEqual("coral reef survey", value["state"]["topic"])

    def test_recent_topics_are_kept_by_case_folded_text(self):
        replies = iter(["珊瑚礁", "紅樹林", None, "海溫", "紅樹林"])
        fixture = self.backend.call

        async def call(operation, payload, timeout):
            if operation == "conversation_translate":
                self.backend.translation = {"topic_zh": next(replies)}
            return await fixture(operation, payload, timeout)

        self.backend.call = call
        translated = []
        with patch.dict(SIZES, translation=2):
            for topic in (
                "coral reef",
                "Coral  Reef",
                "mangrove",
                "tides",
                "mangrove",
                "coral reef",
                "sea temperature",
                "mangrove",
            ):
                self.backend.plan = {**PLAN, "topic": topic}
                self.turn(query=topic)
                translated += self.translated()
        # An empty translation leaves both topics in place. After the
        # next successful translation, the less recent mangrove gives way.
        self.assertEqual(
            ["coral reef", "mangrove", "tides", "sea temperature", "mangrove"],
            translated,
        )


def test_expanding_an_untranslated_list_keeps_its_words():
    backend = ConversationFixture()
    backend.translation = {"topic_zh": "珊瑚礁調查"}
    engine = ConversationEngine(backend.retrieval_settings, backend)
    request = ConditionEditRequest(
        state={"topic": "coral reef survey"},
        retrieval_text={"query": "coral reef survey"},
        previous_dataset_ids=[IDS[0]],
        edit={"op": "repeat"},
    )
    with patch("asyncio.to_thread", in_memory):
        reply = asyncio.run(engine.turn(request, "test"))
    assert reply.status == "ok"
    assert "conversation_translate" not in [op for op, *_ in backend.calls]
    assert chinese_form(reply.model_dump()) is None


def test_a_broken_query_checker_is_not_a_missing_translation():
    with patch.object(translation, "checked_query", side_effect=RuntimeError):
        with pytest.raises(RuntimeError):
            translation.checked_translation({"topic_zh": "珊瑚礁"})
        with pytest.raises(RuntimeError):
            translation.checked_english({"topic_en": ["reef"]})


def test_translation_keeps_the_budget_and_only_mutes_adapter_failures():
    call = AsyncMock()
    payload = {"topic": "reef"}
    for error in (RuntimeError, OSError, Busy):
        call.side_effect = error("unavailable")
        expected = Busy if error is Busy else BackendFailure
        with pytest.raises(expected):
            asyncio.run(translation.call_adapter(call, payload, 3))
        call.assert_awaited_with("conversation_translate", payload, 3)


def test_topic_translation_propagates_cancellation():
    call = AsyncMock(side_effect=asyncio.CancelledError)
    turn = Mock(session=None, call=call, deadline=float("inf"))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(topic_forms(turn, "reef"))


def test_a_translation_is_reused_only_in_its_own_session():
    async def translate():
        words = "珊瑚礁", "礁石", "礁岩"
        call = AsyncMock(side_effect=[{"topic_zh": word} for word in words])
        turn = Mock(deadline=float("inf"), call=call)
        turn.retrieval.session_cache = SessionCache()
        expiry = int(wall_time() * 1000) + 60_000
        one, two = (ScoreCacheSessionKey(name, expiry) for name in "ab")
        found = []
        for session in (one, two, None, one):
            turn.session = session
            found += await topic_forms(turn, "reef")
        assert found == [*words, words[0]]

    asyncio.run(translate())


class TranslationWorkerTests(unittest.TestCase):
    REQUEST: ClassVar[dict[str, str]] = {"topic": "coral reef survey"}

    def generate(self, output, payload=REQUEST, **counts):
        with answering(output, **counts) as generate:
            value = translation.generate(payload)
        return value, generate.call_args

    def test_acronym_changes_the_translation_direction(self):
        async def check():
            turn = Mock(
                deadline=float("inf"),
                session=ScoreCacheSessionKey(
                    "a", int(wall_time() * 1000) + 60_000
                ),
                call=AsyncMock(
                    side_effect=[{"topic_en": ["map"]}, {"topic_zh": "地圖"}]
                ),
            )
            turn.retrieval.session_cache = SessionCache()
            self.assertEqual(("map",), await topic_forms(turn, "GIS圖"))
            self.assertEqual(("地圖",), await topic_forms(turn, "gis圖"))
            self.assertEqual(("地圖",), await topic_forms(turn, "Gis圖"))
            self.assertEqual(2, turn.call.await_count)

        asyncio.run(check())

    def test_rejected_translation_is_tried_again(self):
        async def check():
            turn = Mock(
                deadline=float("inf"),
                session=ScoreCacheSessionKey(
                    "a", int(wall_time() * 1000) + 60_000
                ),
                call=AsyncMock(
                    side_effect=[{"topic_zh": None}, {"topic_zh": "地圖"}]
                ),
            )
            turn.retrieval.session_cache = SessionCache()
            self.assertEqual((), await topic_forms(turn, "map"))
            self.assertEqual(("地圖",), await topic_forms(turn, "map"))

        asyncio.run(check())

    def test_one_short_generation_reads_the_topic_as_data(self):
        with capture_stages(True, metrics=True) as trace:
            value, call = self.generate(
                '{"topic_zh": " 珊瑚礁\u3000調查 "}', eval_count=19
            )
        calls = trace.turn_data()["model_calls"]["conversation_translate"]
        self.assertEqual(19, calls[0]["eval_count"])
        self.assertEqual({"topic_zh": "珊瑚礁 調查"}, value)
        prompt, message, schema = call.args
        self.assertEqual(translation.PROMPT, prompt)
        self.assertEqual({"topic": "coral reef survey"}, json.loads(message))
        self.assertEqual(translation.SCHEMA, schema)
        self.assertEqual({"think": "low"}, call.kwargs)

    def test_planning_and_translation_accept_the_same_topic_length(self):
        plan = reply_schema(SearchState(), (), {})
        search = plan["anyOf"][1]["properties"]["topic"]
        chinese = translation.SCHEMA["properties"]["topic_zh"]
        self.assertEqual(search["maxLength"], chinese["maxLength"])
        topic = "水" * search["maxLength"]
        self.assertEqual(
            topic, translation.checked_translation({"topic_zh": topic})
        )
        self.assertIsNone(
            translation.checked_translation({"topic_zh": topic + "水"})
        )

    def test_output_that_is_not_chinese_is_none(self):
        for text in ("coral reef survey", "/null", "PM2.5", "珊瑚\u200b礁"):
            with self.subTest(text=text):
                value, _ = self.generate(json.dumps({"topic_zh": text}))
                self.assertEqual({"topic_zh": None}, value)
        self.assertIsNone(translation.checked_translation({"topic_zh": None}))
        for length, expected in ((256, "水" * 256), (257, None)):
            with self.subTest(length=length):
                reply = json.dumps({"topic_zh": "水" * length})
                value, _ = self.generate(reply)
                self.assertEqual({"topic_zh": expected}, value)

    def test_invalid_requests_and_outputs_raise(self):
        complete = '{"topic_zh": "珊瑚礁"}'
        for payload, output in (
            ({}, complete),
            ({"topic": ""}, complete),
            ({"topic": 1}, complete),
            ({"topic": "reef", "state": {}}, complete),
            (self.REQUEST, None),
            (self.REQUEST, "珊瑚礁"),
            (self.REQUEST, '{"topic_zh": 1}'),
            (self.REQUEST, '{"zh": "珊瑚礁"}'),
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
                    "Sea  Surface Temperature",
                ],
                ["sea surface temperature", "SST"],
            ),
            (["Sun Moon Lake", "日月潭", "PM2.5"], ["Sun Moon Lake", "PM2.5"]),
            (["日月潭", "Sun Moon Lake"], []),
            (["None"], []),
            (["a" * 128, "b" * 129], ["a" * 128]),
            (["reef", "bad\u200btext", "sea"], ["reef", "sea"]),
            # A model service doesn't enforce the number of phrases.
            (["reef", "sea", "fish", "crab"], ["reef", "sea", "fish"]),
        ):
            with self.subTest(output=output):
                value, call = self.generate(
                    json.dumps({"topic_en": output}), {"topic": "海水表面溫度"}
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
            '{"topic_en": ["reef", 2]}',
            '{"topic_en": ["reef"], "extra": 1}',
            '{"topic_zh": "海溫"}',
        ):
            with self.subTest(output=output), self.assertRaises(ValueError):
                self.generate(output, {"topic": "海水表面溫度"})

    def test_the_worker_dispatches_to_the_answer_model(self):
        with answering('{"topic_zh": "珊瑚礁"}'):
            self.assertEqual(
                {"topic_zh": "珊瑚礁"},
                ConversationBackend().dispatch(
                    "conversation_translate", {"topic": "coral reef"}
                ),
            )
