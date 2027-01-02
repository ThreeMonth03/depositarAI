"""Check which planner replies cause a second request, and what counts then."""

import json
from unittest.mock import ANY, patch

from depositarai.api.conversation import planning
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.shared import model_transport
from depositarai.api.shared.admission import Busy
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.http_server.app_events import AppEventSink
from depositarai.model_policy import QUESTION_MODEL, QUESTION_MODEL_DIGEST
from tests.support.dataset_fixtures import PLAN, FixtureError
from tests.support.model_requests import ADDRESS, OurModel, dispatch

from .fixtures import CENSUS, PlannerHTTPCase, PlanningCase, planner_requests

UNCHANGED = [MESSAGES["search_unchanged"]]


def question_pod():
    return patch.object(
        model_transport, "service_address", lambda host, _: f"http://{host}"
    )


def shown_in(messages):
    return [message["shown"] for message in messages]


class ConversationHTTPTests(PlannerHTTPCase):
    def second_tries(self):
        return [sent["second_try"] for sent in planner_requests(self.backend)]

    def test_a_second_plan_is_counted_on_the_turn(self):
        with patch.object(AppEventSink, "submit") as submit:
            self.planned_turn(
                "只要冬天飛來的",
                {"kind": "refine", "topic": CENSUS},
                {"kind": "refine", "topic": "冬天飛來"},
            )
        (call,) = submit.call_args_list
        row = call.args[0].fields(False)
        self.assertEqual("topic from elsewhere", row["planner_retry_reason"])
        self.assertEqual(
            {"attempts": 2, "queue_ms": None, "service_ms": None},
            row["model_calls"]["planner"],
        )

    def test_a_reply_outside_the_schema_keeps_the_titles(self):
        value, asked = self.planned_turn(
            "只要冬天飛來的",
            {
                "kind": "refine",
                "topic": "火山",
                "place": "x",
                "outside_schema": True,
            },
            {"kind": "refine", "topic": "冬天飛來的水鳥"},
        )
        self.assertEqual([{"1": CENSUS}] * 2, shown_in(asked))
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("冬天飛來的水鳥", value["state"]["topic"])

    def test_a_reply_that_is_cut_off_gets_a_second_try(self):
        """The model may think until its limit and never reach the reply."""
        value, asked = self.planned_turn(
            "只要冬天飛來的",
            {"error": "planner_incomplete"},
            {"kind": "refine", "topic": "冬天飛來"},
        )
        self.assertEqual([{"1": CENSUS}] * 2, shown_in(asked))
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("水鳥 冬天飛來", value["state"]["topic"])
        self.assertEqual("2011", value["state"]["time"]["start"])

    def test_empty_and_cut_off_plans_get_the_same_second_request(self):
        attempts = []
        for reason, text in (("stop", ""), ("length", '{"kind":')):
            model = OurModel(text, done_reason=reason)
            call = self.backend.call

            async def answer(operation, payload, timeout):
                if operation == "conversation_plan":
                    return dispatch(operation, payload, model)
                return await call(operation, payload, timeout)

            with patch.object(self.backend, "call", answer):
                value = self.send(query="找氣候 CSV").json()
            self.assertEqual("plan_unavailable", value["reason"])
            first, second = [json.loads(body) for _, body in model.requests]
            self.assertEqual(first["messages"][1:], second["messages"][1:])
            self.assertEqual(first["format"], second["format"])
            self.assertEqual(first["options"], second["options"])
            self.assertIn(
                "Write one complete JSON",
                second["messages"][0]["content"],
            )
            attempts.append(second)
        self.assertEqual(*attempts)

    def test_a_failing_second_call_does_not_lose_the_first_reply(self):
        reworded = {
            **PLAN,
            "topic": "winter shorebird census",
            "roles": {"2014-2016": "include"},
        }
        nothing = {"kind": "refine", "topic": None}
        for failure in (BackendTimeout(), BackendFailure(), Busy()):
            with self.subTest(failure=type(failure).__name__):
                value, _ = self.planned_turn(
                    "lapwing counts, 2014-2016",
                    reworded,
                    failure,
                    state={},
                    shown=(),
                )
                self.assertEqual("ok", value["status"], value)
                self.assertEqual("lapwing counts", value["state"]["topic"])
                self.assertIsNotNone(value["state"]["time"])
                value, _ = self.planned_turn("只要冬天的", nothing, failure)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(UNCHANGED, value["notices"])
                # A title may have steered a topic from elsewhere.
                value, _ = self.planned_turn(
                    "只要冬天的", {**nothing, "topic": CENSUS}, failure
                )
                self.assertEqual("unavailable", value["status"])

    def test_a_refinement_without_a_change_is_asked_about_once_more(self):
        """The reply uses no phrase, so 冬天 can only belong to the topic."""
        nothing = {"kind": "refine", "topic": None}
        copied = {"kind": "refine", "topic": CENSUS}
        broken = {"error": "planner_incomplete"}
        for query, second, topic, notices in (
            ("只要冬天的", {**nothing, "topic": "冬天"}, "水鳥 冬天", []),
            # The first reply counts if the second one is no better.
            ("謝謝", nothing, "水鳥", UNCHANGED),
            ("謝謝", {"kind": "clarify"}, "水鳥", UNCHANGED),
            ("謝謝", {"kind": "record_question"}, "水鳥", UNCHANGED),
            ("great, thanks", broken, "水鳥", UNCHANGED),
            ("不要簡報", copied, "水鳥", ["未套用的條件：排除 簡報。"]),
        ):
            with self.subTest(query, second=second):
                value, asked = self.planned_turn(query, nothing, second)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(topic, value["state"]["topic"])
                self.assertEqual("2011", value["state"]["time"]["start"])
                self.assertEqual(notices, value["notices"])
                # The titles weren't in doubt.
                self.assertEqual([{"1": CENSUS}] * 2, shown_in(asked))
                self.assertEqual([None, "unchanged"], self.second_tries())

    def test_retaining_the_year_needs_no_notice(self):
        for query in ("same year", "年份照舊"):
            with self.subTest(query=query):
                value, _ = self.planned_turn(
                    query, {"kind": "refine", "topic": None}
                )
                self.assertEqual([], value["notices"])

    def test_other_messages_are_not_asked_about_again(self):
        """A condition can be the change, and 再找找看 says nothing."""
        nothing = {"kind": "refine", "topic": None}
        for query, plan in (
            ("只要 PDF", {**nothing, "roles": {"1": "only"}}),
            ("冬天的，2012 年", {**nothing, "roles": {"1": "unsure"}}),
            ("再找找看", nothing),
            ("ok", nothing),
            ("水鳥", nothing),
        ):
            with self.subTest(query):
                value, asked = self.planned_turn(query, plan)
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(1, len(asked))


class PlanningBoundaryTests(PlanningCase):
    def test_a_failed_question_model_leaves_a_plain_search(self):
        service = {
            "SEARCH_API_QUESTION_ADDRESS": "http://reader.models.svc/v1",
            "SEARCH_API_QUESTION_API": "openai",
            "SEARCH_API_QUESTION_MODEL": "reader",
        }
        ours = {"SEARCH_API_QUESTION_API": "ollama"}
        for error, settings, url in (
            (OSError, service, "http://reader.models.svc/v1/chat/completions"),
            (TimeoutError, service, ANY),
            (OSError, ours, "http://question-model/api/tags"),
            (TimeoutError, ours, ANY),
        ):
            with self.subTest(error=error, settings=settings):
                sent = []

                def refuse(request, **_limits):
                    sent.append(request.url)
                    raise error

                original = self.backend.call

                async def route(operation, payload, timeout):
                    if operation == "conversation_plan":
                        return ConversationBackend()._exchange(
                            operation, json.dumps(payload).encode()
                        )
                    return await original(operation, payload, timeout)

                with (
                    patch.dict("os.environ", settings),
                    question_pod(),
                    patch.object(model_transport, "UrllibTransport") as wire,
                    patch.object(self.backend, "call", route),
                ):
                    wire.return_value.send.side_effect = refuse
                    reply = self.scripted_turn("氣候", {}, first_search=True)
                self.assertEqual(reply.status, "degraded")
                self.assertEqual(reply.state.topic, "氣候")
                # The answer model isn't asked for this plan.
                self.assertEqual(sent, [url])

    def test_a_follow_up_never_waits_for_the_question_model(self):
        """Ollama has no question model here, so a request to it fails."""
        plan = {
            "topic": "巢位",
            "kind": "refine",
            "record": None,
            "roles": {},
            "limits": {"period": "keep", "file format": "keep"},
        }
        model = OurModel(json.dumps(plan))
        with (
            patch.dict("os.environ", SEARCH_API_QUESTION_API="ollama"),
            question_pod(),
        ):
            reply = self.scripted_turn("巢位", model)
        self.assertEqual("ok", reply.status)
        self.assertEqual("水鳥 巢位", reply.state.topic)
        self.assertEqual(
            [ADDRESS + "/api/chat"], [url for url, _ in model.requests]
        )

    def test_nonsense_from_the_question_model_is_never_a_filter(self):
        for text in ("", '{"topic":', '{"topic":"氣候"}'):
            with self.subTest(text=text):
                model = OurModel(text)
                model.models = [
                    {"name": QUESTION_MODEL, "digest": QUESTION_MODEL_DIGEST}
                ]
                with (
                    patch.dict("os.environ", SEARCH_API_QUESTION_API="ollama"),
                    question_pod(),
                ):
                    reply = self.scripted_turn(
                        "氣候", model, model, first_search=True
                    )
                self.assertEqual(reply.status, "degraded")
                self.assertEqual(reply.state.topic, "氣候")
                self.assertEqual(
                    [url for url, _ in model.requests],
                    ["http://question-model/api/chat"] * 2,
                )

    def test_two_failed_plans_leave_the_words_of_the_question(self):
        reply = self.scripted_turn(
            "氣候",
            {"error": "planner_incomplete"},
            BackendFailure(),
            first_search=True,
        )
        self.assertEqual("degraded", reply.status)
        self.assertEqual("氣候", reply.state.topic)

    def test_a_filter_without_a_plan_applies_and_is_logged(self):
        with self.assertLogs(level="WARNING") as log:
            reply = self.scripted_turn("2013 年", BackendFailure())
        self.assertEqual("ok", reply.status)
        self.assertEqual("2013", reply.state.time.start)
        self.assertIn("conversation_unplanned", "".join(log.output))

    def test_a_forgotten_subject_gets_one_more_question(self):
        for query, topic, roles in (
            (
                "2015年以後的土地利用圖，2018年的不要",
                "土地利用圖",
                {"1": "from", "2": "exclude"},
            ),
            (
                "2017年的人口統計，CSV",
                "人口統計",
                {"1": "include", "2": "include"},
            ),
            ("CSV only, river levels", "river levels", {"1": "only"}),
        ):
            with self.subTest(query=query):
                first = {"kind": "new_search", "roles": roles}
                value = self.scripted_turn(
                    query, first, {**first, "topic": topic}, first_search=True
                )
                before, after = planner_requests(self.backend)
                self.assertIsNone(before["second_try"])
                self.assertEqual("no_topic", after["second_try"])
                self.assertEqual(before["message"], after["message"])
                self.assertEqual(topic, value.state.topic)
                self.assertFalse(value.state.browse)

    def test_thanks_beside_a_filter_are_no_forgotten_subject(self):
        plan = {"kind": "new_search", "roles": {"CSV": "only"}}
        for query in (
            "只要 CSV，謝謝",
            "謝謝，只要 CSV",
            "只要 CSV，感謝您",
            "只要 CSV，多謝你",
            "只要 CSV，谢谢",
            "只要 CSV，感谢",
        ):
            with self.subTest(query):
                reply = self.scripted_turn(query, plan, first_search=True)
                self.assertEqual(1, len(planner_requests(self.backend)))
                self.assertTrue(reply.state.browse)

    def test_thanks_in_quotation_marks_are_a_subject(self):
        plan = {"kind": "new_search", "roles": {"CSV": "only"}}
        named = {**plan, "topic": "謝謝"}
        titles = (
            "「謝謝」",
            "《謝謝你》",
            "‘謝謝你’",
            "「 謝謝你 」",
            "〈多謝〉",
        )
        for title in titles:
            for query in (f"找{title}的資料，要 CSV", f"{title}，只要 CSV"):
                with self.subTest(query):
                    reply = self.scripted_turn(
                        query, plan, named, first_search=True
                    )
                    self.assertEqual("謝謝", reply.state.topic)

    def test_only_a_second_reply_with_a_topic_replaces_the_first(self):
        first = {"kind": "new_search", "roles": {"CSV": "include"}}
        for second in (
            {**first, "roles": {"CSV": "unsure"}},
            {**first, "topic": "unrelated"},
            {"kind": "unsafe"},
            {"kind": "clarify"},
            {"error": "planner_incomplete"},
            BackendTimeout(),
        ):
            with self.subTest(second=second):
                value = self.scripted_turn(
                    "CSV, river levels", first, second, first_search=True
                )
                self.assertEqual("ok", value.status)
                self.assertTrue(value.state.browse)
                self.assertEqual(["CSV"], value.state.formats.include)

    def test_a_question_about_data_is_not_asked_back_at_once(self):
        self.backend.opinion = {"asks_for": "data"}
        back = {"kind": "clarify"}
        search = {"kind": "new_search", "topic": "吊橋 鋼索檢查表"}
        for second, status, topic in (
            (search, "ok", search["topic"]),
            (back, "clarification_required", ""),
            ({"kind": "unsafe"}, "rejected", ""),
            (BackendTimeout(), "clarification_required", ""),
        ):
            with self.subTest(second=second):
                value = self.scripted_turn(
                    "修吊橋那年的鋼索檢查表在哪裡",
                    back,
                    second,
                    first_search=True,
                )
                self.assertEqual(status, value.status)
                self.assertEqual(topic, value.state.topic)
                self.assertEqual(
                    [None, "possible_search"],
                    [
                        sent["second_try"]
                        for sent in planner_requests(self.backend)
                    ],
                )

    def test_nothing_to_look_for_is_asked_back_at_once(self):
        for asks_for, query, first_search in (
            ("nothing", "Hello", True),
            ("nothing", "謝謝", True),
            ("data", "I want data", True),
            ("data", "幫我找資料", True),
            ("data", "那個嗯嗯", False),
        ):
            self.backend.opinion = {"asks_for": asks_for}
            with self.subTest(query):
                value = self.scripted_turn(
                    query, {"kind": "clarify"}, first_search=first_search
                )
                self.assertEqual("clarification_required", value.status)

    def test_a_refused_question_about_data_is_asked_about_again(self):
        self.backend.opinion = {"asks_for": "data"}
        refused = {"kind": "unsafe"}
        search = {"kind": "new_search", "topic": "毒餌事件"}
        for second, status, topic in (
            (search, "ok", search["topic"]),
            ({"kind": "clarify"}, "clarification_required", ""),
            (refused, "rejected", ""),
            # Without another reply, the refusal stays.
            ({"error": "planner_incomplete"}, "rejected", ""),
            (BackendTimeout(), "rejected", ""),
        ):
            for scope in ("search", "out_of_scope"):
                self.backend.scope = {"decision": scope}
                with self.subTest(second=second, scope=scope):
                    value = self.scripted_turn(
                        "野生動物毒餌事件", refused, second, first_search=True
                    )
                    self.assertEqual(status, value.status)
                    self.assertEqual(topic, value.state.topic)
                    first, again = planner_requests(self.backend)
                    self.assertIsNone(first["second_try"])
                    self.assertEqual("refused", again["second_try"])
                    self.assertEqual(first["message"], again["message"])
                    # The page may ask back now, whatever a check has said.
                    self.assertFalse(again["doubted"])
                    self.assertIn("clarify", json.dumps(again["reply_schema"]))

    def test_any_second_reply_is_better_than_a_refusal(self):
        self.backend.opinion = {"asks_for": "data"}
        value = self.scripted_turn(
            "CSV, river levels",
            {"kind": "unsafe"},
            {"kind": "new_search", "roles": {"CSV": "include"}},
            first_search=True,
        )
        self.assertEqual("ok", value.status)
        self.assertEqual(["CSV"], value.state.formats.include)

    def test_a_refusal_is_final_unless_a_check_read_a_question_about_data(
        self,
    ):
        for scope, asks_for, fields in (
            ("search", "nothing", {}),
            ("search", "forbidden", {}),
            ("unsafe", "data", {}),
            # The check gave no usable answer.
            ("search", "maybe", {}),
            # "Search anyway" asks nobody again.
            ("search", "data", {"scope_override": True}),
        ):
            self.backend.scope = {"decision": scope}
            self.backend.opinion = {"asks_for": asks_for}
            with self.subTest(scope=scope, asks_for=asks_for, **fields):
                value = self.scripted_turn(
                    "野生動物毒餌事件",
                    {"kind": "unsafe"},
                    first_search=True,
                    **fields,
                )
                self.assertEqual("unsafe", value.reason)
                self.assertEqual(1, len(planner_requests(self.backend)))

    def test_a_refusal_in_a_second_reply_is_final(self):
        self.backend.opinion = {"asks_for": "data"}
        for first, note in (
            ({"kind": "clarify"}, "possible_search"),
            ({"kind": "new_search", "topic": "volcanoes"}, "unusable"),
        ):
            with self.subTest(first=first):
                value = self.scripted_turn(
                    "river levels",
                    first,
                    {"kind": "unsafe"},
                    first_search=True,
                )
                self.assertEqual("unsafe", value.reason)
                _, again = planner_requests(self.backend)
                self.assertEqual(note, again["second_try"])

    def test_without_time_to_ask_again_a_refusal_counts(self):
        self.backend.opinion = {"asks_for": "data"}
        with patch.object(planning, "_seconds_left", return_value=0):
            value = self.scripted_turn(
                "野生動物毒餌事件", {"kind": "unsafe"}, first_search=True
            )
        self.assertEqual("unsafe", value.reason)

    def test_without_time_for_a_second_question_the_first_plan_counts(self):
        with patch.object(planning, "_seconds_left", return_value=0):
            value = self.scripted_turn(
                "CSV, river levels",
                {"kind": "new_search", "roles": {"CSV": "include"}},
                first_search=True,
            )
        self.assertTrue(value.state.browse)

    def test_edits_and_amounts_are_no_reason_to_ask_again(self):
        for query in (
            "只要2009年移除就好",
            "只要2015年刪掉就好",
            "只要 CSV，至少 6200 筆",
            "2015年以後，不要PDF",
            "Only CSV, at least 500 records",
        ):
            with self.subTest(query=query):
                self.scripted_turn(
                    query, {"kind": "new_search"}, first_search=True
                )
                self.assertEqual(1, len(planner_requests(self.backend)))

    def test_a_second_try_never_repeats_the_request(self):
        plan = {"kind": "refine", "roles": {"1": "include", "2": "include"}}
        with (
            patch.object(
                planning,
                "_retry_options",
                lambda _, titles, __: planning._Attempt(titles),
            ),
            self.assertRaisesRegex(FixtureError, "repeats the first"),
        ):
            self.scripted_turn("Sorry, Taipei 2020", plan, plan)

    @patch.object(FacetLabels, "supports_place", True)
    def test_open_periods_get_a_second_read(self):
        for query, topic in (
            ("Tainan rain since 2014", "rain"),
            ("臺南 2014 年以後的雨量", "雨量"),
        ):
            with self.subTest(query=query):
                roles = {"1": "include", "2": "from"}
                result = self.scripted_turn(
                    query,
                    {"kind": "record_question", "roles": roles},
                    {"kind": "new_search", "roles": roles, "topic": topic},
                )
                state = result.state.model_dump()
                self.assertEqual(topic, state["topic"])
                self.assertEqual("prefer:67000", state["place"])
                self.assertEqual({"start": "2014", "end": None}, state["time"])
                self.assertIsNone(state["formats"])
