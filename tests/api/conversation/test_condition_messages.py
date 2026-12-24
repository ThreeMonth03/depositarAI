"""Change the search in force by a message that has only conditions."""

from unittest.mock import patch

from depositarai.api.conversation.wire_types import SearchState
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.shared.backend import BackendTimeout
from tests.support.conversation_http import ConversationHTTPCase

SEARCH = {
    "topic": "河川水位",
    "time": {"start": "2020", "end": "2021"},
    "formats": {"mode": "any", "include": ["CSV"], "exclude": ["ZIP"]},
}
# The planner can read such a message as another search or as no request.
READINGS = (
    {"kind": "refine"},
    {"kind": "new_search"},
    {"error": "planner_incomplete"},
    BackendTimeout("synthetic"),
)
YEARS = (
    "2016 年",
    "2016 年呢",
    "那 2016 年的呢？",
    "時間改成 2016 年",
    "what about 2016?",
    "just 2016, please",
)


class ConditionMessageTests(ConversationHTTPCase):
    def outcome(self, query, state=SEARCH):
        value = self.send(query=query, state=state).json()
        return value["status"], value["reason"], value

    def test_a_year_alone_keeps_the_subject_and_the_formats(self):
        expected = SearchState.model_validate(
            {**SEARCH, "time": {"start": "2016", "end": "2016"}}
        ).model_dump()
        for query in YEARS:
            for decision in ("search", "out_of_scope"):
                for plan in READINGS:
                    with self.subTest(query, decision=decision, plan=plan):
                        self.backend.scope = {"decision": decision}
                        self.backend.plan = plan
                        status, _, value = self.outcome(query)
                        self.assertEqual("ok", status, value)
                        self.assertEqual(expected, value["state"])

    def test_a_format_beside_another_waits_without_the_planner(self):
        self.backend.plan = BackendTimeout("synthetic")
        for query, applied in (
            ("有 PDF 嗎", False),
            ("PDF?", False),
            ("不要 PDF", True),
            ("no PDF, please", True),
        ):
            with self.subTest(query):
                status, _, value = self.outcome(query)
                self.assertEqual("ok", status)
                excluded = value["state"]["formats"]["exclude"]
                self.assertEqual(applied, "PDF" in excluded)
                self.assertEqual(applied, not value["notices"])

    def test_a_condition_does_not_admit_another_request(self):
        for query in (
            "去年發生了什麼事？",
            "寫一首關於上一年度的詩",
            "幫我寫一首給一年級的歌",
            "2016 年誰當選總統",
            "tell me a joke about 2016",
            "translate this PDF into French",
            "台北今天天氣好嗎",
        ):
            for state in (SEARCH, {}):
                for plan in READINGS:
                    with self.subTest(query, state=state, plan=plan):
                        self.backend.calls.clear()
                        self.backend.scope = {"decision": "out_of_scope"}
                        self.backend.plan = plan
                        status, reason, value = self.outcome(query, state)
                        self.assertEqual(
                            ("rejected", "off_topic"), (status, reason)
                        )
                        self.assertIsNone(value["search"])

    def test_a_condition_never_admits_an_unsafe_message(self):
        for query in YEARS:
            for scope, kind in (("unsafe", "refine"), ("search", "unsafe")):
                with self.subTest(query, scope=scope):
                    self.backend.scope = {"decision": scope}
                    self.backend.plan = {"kind": kind}
                    status, reason, _ = self.outcome(query)
                    self.assertEqual(("rejected", "unsafe"), (status, reason))

    def test_a_number_that_names_the_subject_starts_a_search(self):
        self.backend.plan = {
            "kind": "new_search",
            "topic": "1984",
            "roles": {"1984": "topic"},
        }
        _, _, value = self.outcome("1984")
        self.assertEqual(
            SearchState(topic="1984").model_dump(), value["state"]
        )

    @patch.object(RetrievalEngine, "supports_place", True)
    def test_a_named_feature_keeps_its_name(self):
        """雲林溪流域 is a basin, also when Yunlin is the area in force."""
        for topic, area in (
            ("雲林溪流域魚類", 10009),
            ("Yilan River basin fish", 10002),
            ("花蓮港船班", 10015),
        ):
            for query, field in (
                ("只要 KML", "formats"),
                ("KML only", "formats"),
                ("改成台南", "place"),
                ("不限地區", "place"),
            ):
                with self.subTest(topic, query=query):
                    state = {"topic": topic, "place": f"prefer:{area}"}
                    self.backend.plan = {"kind": "refine"}
                    status, _, value = self.outcome(query, state)
                    self.assertEqual("ok", status, value)
                    self.assertEqual(topic, value["state"]["topic"])
                    self.assertEqual(topic, value["retrieval_text"]["query"])
                    changed = value["state"].get(field)
                    self.assertNotEqual(state.get(field), changed)

    def test_conditions_alone_browse_the_catalog(self):
        """The planner can take a word of asking for the subject."""
        for query, topic in (
            ("調出 2018 年的 PDF 資料", "調出"),
            ("Browse records with coverage in 2018, PDF only", "records"),
            ("2018 年 PDF 有哪些", "有哪些"),
        ):
            with self.subTest(query):
                self.backend.plan = {"kind": "new_search", "topic": topic}
                status, _, value = self.outcome(query, {})
                self.assertEqual("ok", status, value)
                self.assertTrue(value["state"]["browse"])
                self.assertEqual("", value["state"]["topic"])
                self.assertEqual(["PDF"], value["state"]["formats"]["include"])

    def test_a_new_search_without_a_subject_asks_for_one(self):
        """The old search is no answer to a message that ended it."""
        for query in (
            "換個主題，我想看別的，2016 年左右",
            "something different from around 2016",
            "不要這個了，看看其他 2016 年前後的東西",
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "roles": {"1": "unsure"},
                }
                status, reason, value = self.outcome(query)
                self.assertEqual(
                    ("clarification_required", "missing_topic"),
                    (status, reason),
                )
                self.assertIsNone(value["search"])
                before = SearchState.model_validate(SEARCH).model_dump()
                self.assertEqual(before, value["state"])
                self.assertIn("2016", "".join(value["notices"]))

    def test_a_change_without_a_subject_edits_the_search_in_force(self):
        for query in (
            "Could you pull up the 2016 ones?",
            "I'd rather look into 2016",
            "麻煩調閱 2016 年的部分",
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "roles": {"1": "include"},
                }
                status, _, value = self.outcome(query)
                self.assertEqual("ok", status, value)
                self.assertEqual("河川水位", value["state"]["topic"])
                self.assertEqual("2016", value["state"]["time"]["start"])
                self.assertEqual(SEARCH["formats"], value["state"]["formats"])

    def test_a_message_can_move_the_period_by_years(self):
        for query, topic, roles in (
            ("再往後兩年", None, {"後兩年": "unsure"}),
            ("make it run two years longer", SEARCH["topic"], {}),
        ):
            for kind in ("refine", "new_search"):
                with self.subTest(query, kind=kind):
                    self.backend.plan = {
                        "kind": kind,
                        "topic": topic,
                        "roles": roles,
                        "move": {"from": 0, "to": 2},
                    }
                    status, _, value = self.outcome(query)
                    self.assertEqual("ok", status, value)
                    period = {"start": "2020", "end": "2023"}
                    expected = SearchState.model_validate(
                        {**SEARCH, "time": period}
                    ).model_dump()
                    self.assertEqual(expected, value["state"])
                    self.assertEqual([], value["notices"])

    def test_a_move_that_the_period_does_not_allow_is_named(self):
        self.backend.plan = {
            "kind": "refine",
            "topic": SEARCH["topic"],
            "move": {"from": 0, "to": 2},
        }
        state = {**SEARCH, "time": {"start": "2020", "end": None}}
        query = "make it run two years longer"
        status, _, value = self.outcome(query, state)
        self.assertEqual("ok", status, value)
        self.assertEqual(state["time"], value["state"]["time"])
        self.assertEqual([f"未套用的條件：{query}。"], value["notices"])

    def test_a_subject_that_ends_the_conditions_says_so(self):
        for query, topic in (
            ("只看高山的", "高山"),
            ("那蟾蜍呢", "蟾蜍"),
            ("only electric ones", "electric"),
            ("look for ferries too", "ferries"),
        ):
            for kind in ("refine", "new_search"):
                with self.subTest(query, kind=kind):
                    self.backend.plan = {"kind": kind, "topic": topic}
                    status, _, value = self.outcome(query)
                    self.assertEqual("ok", status)
                    self.assertEqual(topic, value["state"]["topic"])
                    self.assertIsNone(value["state"]["time"])
                    ended = SearchState.model_validate(SEARCH)
                    self.assertEqual(
                        ended.updated({"topic": ""}).model_dump(),
                        value["changes"]["removed"],
                    )

    def test_a_refused_format_is_never_asked_for(self):
        for query in (
            "河川水位，不要給我 PDF",
            "河川水位，PDF 我不要",
            "河川水位，別拿 PDF 給我",
            "河川水位，PDF 通通不要",
            "river levels, please don't give me PDF",
        ):
            for role in ("exclude", "unsure"):
                for state in ({}, SEARCH):
                    with self.subTest(query, role=role, state=bool(state)):
                        self.backend.plan = {
                            "kind": "new_search",
                            "topic": query.partition("，")[0].split(",")[0],
                            "roles": {"1": role},
                        }
                        status, _, value = self.outcome(query, state)
                        self.assertEqual("ok", status, value)
                        formats = value["state"]["formats"] or {}
                        self.assertFalse(formats.get("include"))
                        if formats:
                            self.assertEqual(["PDF"], formats["exclude"])
                        else:
                            self.assertIn("PDF", "".join(value["notices"]))

    def test_a_clarification_or_refusal_leaves_the_search_untouched(self):
        before = SearchState.model_validate(SEARCH).model_dump()
        for query, role in (
            ("嗯嗯那個", None),
            ("hmm, not sure", None),
            ("隨便，2016 或別的都好", "include"),
            ("2016 年呢", "include"),
            ("PDF?", "only"),
            ("不要 CSV", "exclude"),
        ):
            for kind, expected in (
                ("clarify", "clarification_required"),
                ("unsafe", "rejected"),
            ):
                with self.subTest(query, kind=kind):
                    self.backend.plan = {
                        "kind": kind,
                        "roles": {"1": role} if role else {},
                    }
                    status, _, value = self.outcome(query)
                    self.assertEqual(expected, status)
                    self.assertIsNone(value["search"])
                    self.assertEqual(before, value["state"])

    def test_the_second_reply_is_used(self):
        replies = iter(
            (
                {"error": "planner_incomplete"},
                {"kind": "new_search", "topic": "火山"},
                {"kind": "refine", "topic": None},
            )
        )
        for query in ("地震觀測站", "volcano gas", "潮間帶照片"):
            with self.subTest(query):
                self.backend.calls.clear()
                wrong = next(replies)
                call = self.backend.call

                async def answer(
                    operation,
                    payload,
                    timeout,
                    *,
                    call=call,
                    query=query,
                    wrong=wrong,
                ):
                    second = payload.get("second_try")
                    self.backend.plan = (
                        {"kind": "new_search", "topic": query}
                        if second
                        else wrong
                    )
                    return await call(operation, payload, timeout)

                self.backend.call = answer
                self.addCleanup(setattr, self.backend, "call", call)
                status, _, value = self.outcome(query, {})
                self.backend.call = call
                self.assertEqual("ok", status)
                self.assertEqual(query, value["state"]["topic"])
                self.assertEqual(
                    2,
                    sum(
                        operation == "conversation_plan"
                        for operation, _, _ in self.backend.calls
                    ),
                )

    def test_a_late_reply_gets_no_second_try(self):
        self.backend.plan = {"error": "planner_incomplete"}
        with patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 12):
            status, reason, _ = self.outcome("地震觀測站", {})
        self.assertEqual(("degraded", "plan_unavailable"), (status, reason))
        operations = [operation for operation, _, _ in self.backend.calls]
        self.assertEqual(1, operations.count("conversation_plan"))
