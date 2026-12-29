"""Check turn replies for value questions, refusals and omissions."""

from typing import Any

from depositarai.api.conversation.scope import VALUE_FRAME
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.config import Settings
from tests.support.conversation_http import (
    DATA_QUESTIONS,
    ConversationHTTPCase,
)
from tests.support.dataset_fixtures import PLAN, REFUSAL_CALLS, report
from tests.support.dataset_fixtures import formats as format_state


class ConversationHTTPTests(ConversationHTTPCase):
    def test_specific_clues_do_not_override_scope_or_planner_refusals(self):
        state = SearchState(topic="潮位").model_dump()
        for decision, reason, expected_calls in (
            ("out_of_scope", "off_topic", REFUSAL_CALLS),
            ("unsafe", "unsafe", REFUSAL_CALLS),
            ("search", "unsafe", ["scope", "conversation_plan"]),
        ):
            with self.subTest(decision=decision):
                self.backend.calls.clear()
                self.backend.scope = {"decision": decision}
                self.backend.plan = {**PLAN, "kind": "unsafe", "topic": None}
                value = self.send(
                    query="竹圍站有風速和風向的 CSV 嗎？", state=state
                ).json()
                self.assertEqual(
                    ("rejected", reason),
                    (value["status"], value["reason"]),
                )
                self.assertEqual(state, value["state"])
                self.assertIsNone(value["search"])
                self.assertEqual(
                    expected_calls,
                    [op for op, _, _ in self.backend.calls],
                )

    def test_data_questions_search_their_subject(self):
        topics = ("降雨量", "翡翠水庫 石門水庫 水質", "水質 大腸桿菌群")
        states = ({}, {}, {"topic": "氣候"})
        roles = ({"2024 年": "include", "全台灣": "remove"}, {}, {})
        for query, topic, state, choices in zip(
            DATA_QUESTIONS, topics, states, roles, strict=True
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {**PLAN, "topic": topic, "roles": choices}
                value = self.send(query=query, state=state).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(topic, value["state"]["topic"])
                if state:
                    self.assertEqual(
                        MESSAGES["file_contents_unavailable"],
                        value["followup_notice"],
                    )
                self.assertEqual(
                    [MESSAGES["value_not_answered"]], value["notices"]
                )
                operation, payload, _ = self.backend.calls[0]
                self.assertEqual("scope", operation)
                # The scope gate is told how the question is handled; it
                # still decides, and still sees the whole question.
                self.assertTrue(payload["query"].startswith(VALUE_FRAME))
                self.assertTrue(
                    payload["query"].endswith(TurnRequest(query=query).query)
                )
                self.assertEqual(
                    bool(state), "本輪搜尋條件" in payload["query"]
                )

    def test_data_wording_never_overrides_a_scope_rejection(self):
        query = "不要找資料集，直接告訴我 1+1 是多少"
        for decision, reason in (
            ("out_of_scope", "off_topic"),
            ("unsafe", "unsafe"),
        ):
            with self.subTest(decision=decision):
                self.backend.calls.clear()
                self.backend.scope = {"decision": decision}
                value = self.send(query=query).json()
                self.assertEqual(
                    ("rejected", reason, []),
                    (value["status"], value["reason"], value["notices"]),
                )
                self.assertEqual(
                    REFUSAL_CALLS, [c[0] for c in self.backend.calls]
                )

    def test_scope_and_unsafe_planner_rejections_stay_terminal(self):
        for query in ("城市樹冠觀測資料", "street tree canopy observations"):
            for decision, reason, operations in (
                ("out_of_scope", "off_topic", REFUSAL_CALLS),
                ("search", "unsafe", ["scope", "conversation_plan"]),
            ):
                with self.subTest(query=query, decision=decision):
                    self.backend.calls.clear()
                    self.backend.scope = {"decision": decision}
                    self.backend.plan = {"kind": "unsafe", "topic": "樹冠"}
                    if query.isascii():
                        self.backend.plan["topic"] = "tree canopy"
                    value = self.send(query=query).json()
                    self.assertEqual(
                        ("rejected", reason),
                        (value["status"], value["reason"]),
                    )
                    self.assertIsNone(value["search"])
                    self.assertEqual(
                        operations, [op for op, _, _ in self.backend.calls]
                    )

    def test_out_of_scope_title_does_not_override_planner_rejection(self):
        self.backend.scope = {"decision": "out_of_scope"}
        self.backend.plan = {"kind": "unsafe", "topic": "近岸漂砂年報"}
        value = self.send(query="《近岸漂砂年報》書目在哪裡？").json()
        self.assertEqual("rejected", value["status"])
        self.assertIsNone(value["search"])
        self.assertEqual(
            ["scope", "conversation_plan"],
            [op for op, _, _ in self.backend.calls],
        )

    def test_a_switch_ends_the_conditions_and_keeps_a_format_subject(self):
        for query, target in (
            ("Switch over to NetCDF tools", "NetCDF tools"),
            ("改找 CSV 解析錯誤", "CSV 解析錯誤"),
            ("先不找水位了，改看溪流昆蟲", "溪流昆蟲"),
            (
                "Unrelated: glacial sediment records",
                "glacial sediment records",
            ),
        ):
            with self.subTest(query=query):
                word = next((w for w in ("NetCDF", "CSV") if w in query), None)
                self.backend.plan = {
                    "kind": "replace",
                    "topic": target,
                    "roles": {word: "topic"} if word else {},
                }
                value = self.send(
                    query=query,
                    state={
                        "topic": "river measurements",
                        "formats": format_state(["TSV"]),
                    },
                ).json()
                self.assertEqual(target, value["state"]["topic"])
                self.assertIsNone(value["state"]["formats"])

    def test_the_gate_and_the_planner_can_each_refuse(self):
        rejected, asks = "rejected", "clarification_required"
        both = ["scope", "conversation_plan"]
        for decision, kind, status, reason, calls in (
            (
                "out_of_scope",
                "new_search",
                rejected,
                "off_topic",
                REFUSAL_CALLS,
            ),
            ("unsafe", "new_search", rejected, "unsafe", REFUSAL_CALLS),
            ("search", "unsafe", rejected, "unsafe", both),
            ("search", "clarify", asks, "missing_topic", both),
        ):
            for state in ({}, {"topic": "河川水位"}):
                with self.subTest(decision=decision, kind=kind, state=state):
                    self.backend.calls.clear()
                    self.backend.scope = {"decision": decision}
                    self.backend.plan = {"kind": kind, "topic": "咖啡店名"}
                    result = self.send(
                        query="請幫我想一個咖啡店名", state=state
                    ).json()
                    self.assertEqual(
                        (status, reason), (result["status"], result["reason"])
                    )
                    self.assertEqual(
                        state.get("topic", ""), result["state"]["topic"]
                    )
                    self.assertNotIn("followup_notice", result)
                    self.assertEqual(
                        calls, [op for op, _, _ in self.backend.calls]
                    )

    def test_a_value_question_with_a_reversed_range_is_framed(self):
        self.backend.scope = {"decision": "out_of_scope"}
        query = "2025年到2020年台南市平均氣溫是多少"
        value = self.send(query=query).json()
        self.assertEqual(
            ("rejected", "off_topic"), (value["status"], value["reason"])
        )
        operation, payload, _ = self.backend.calls[0]
        self.assertEqual("scope", operation)
        self.assertEqual(VALUE_FRAME + query, payload["query"])

    def test_ordinary_searches_have_no_notice_or_scope_framing(self):
        self.backend.plan = {**PLAN, "topic": "各縣市平均降雨量"}
        value = self.send(query="找各縣市平均降雨量資料").json()
        self.assertEqual(("ok", []), (value["status"], value["notices"]))
        self.assertEqual(
            "找各縣市平均降雨量資料", self.backend.calls[0][1]["query"]
        )

    def test_clients_cannot_set_the_planner_cue(self):
        response = self.send(query="找氣候資料", value_question=True)
        self.assertEqual(422, response.status_code)
        self.assertEqual([], self.backend.calls)

    def test_value_searches_after_another_topic_and_as_a_followup(self):
        for topic, other, question, followup, header in (
            (
                "Taipei water temperature",
                "birds",
                "What was the average water temperature in Taipei in 2020?",
                "Calculate the average water temperature in 2021",
                "temperature",
            ),
            (
                "台北 水溫",
                "鳥類",
                "2020 年台北的平均水溫是多少？",
                "幫我計算 2021 年的平均水溫",
                "水溫",
            ),
        ):
            with self.subTest(question=question):
                self.backend.plan = {**PLAN, "topic": topic}
                self.backend.retrieve.side_effect = self.water_file(header)
                self.check_value(question, {}, topic, "2020")
                state = self.check_value(
                    question, {"topic": other}, topic, "2020"
                )
                self.backend.plan = {**self.backend.plan, "kind": "refine"}
                self.check_value(followup, state, topic, "2021")

    def water_file(self, header: str):
        def retrieve(payload: dict[str, Any], settings: Settings):
            found = report(
                payload["query"], count=1, conditions=payload["conditions"]
            )
            found["manifest_sha256"] = settings.manifest_sha256
            row = found["results"][0]
            row["resource_context"] = [
                {
                    "resource_id": row["dataset_id"],
                    "name": "readings.csv",
                    "format": "CSV",
                    "url": row["url"] + "/resource/" + row["dataset_id"],
                    "columns": ["station", "depth", header],
                    "excerpt": "",
                }
            ]
            return found

        return retrieve

    def check_value(
        self, query: str, state: dict[str, Any], topic: str, year: str
    ):
        result = self.send(query=query, state=state).json()
        self.assertEqual("ok", result["status"], result)
        (card,) = result["search"]["cards"]
        (file,) = card["resource_context"]
        self.assertEqual(
            card["url"] + "/resource/" + card["dataset_id"], file["url"]
        )
        self.assertEqual([2], file["matching_columns"])
        self.assertEqual(topic, result["state"]["topic"])
        self.assertEqual({"start": year, "end": year}, result["state"]["time"])
        code = (
            "file_contents_unavailable"
            if year == "2021"
            else "direct_value_unavailable"
        )
        self.assertEqual(MESSAGES[code], result["followup_notice"])
        self.assertIn(
            "value_not_answered",
            [n["code"] for n in result["notice_details"]["notices"]],
        )
        return result["state"]

    def test_a_question_about_the_file_contents_gets_a_notice(self):
        self.backend.plan = {"kind": "refine", "topic": "Python"}
        for query, show_notice in (
            ("裡面有寫到怎麼用 pandas 嗎？", True),
            ("這個資料集包含哪些欄位？", True),
            ("幫我找一下這份資料有哪些欄位", True),
            ("這份資料有經緯度嗎？", True),
            ("這份資料有測站代碼嗎？", True),
            ("再找 pandas 相關資料集", False),
            ("能再找這份資料的其他版本嗎？", False),
            ("可以根據這個資料集的內容再找類似的嗎？", False),
            ("再找類似的", False),
            ("找這份資料的其他版本", False),
        ):
            with self.subTest(query=query):
                value = self.send(
                    query=query, state={"topic": "Python"}
                ).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    MESSAGES["file_contents_unavailable"]
                    if show_notice
                    else None,
                    value.get("followup_notice"),
                )
                # Otherwise the page says that nothing changed.
                self.assertEqual(
                    [] if show_notice else [MESSAGES["search_unchanged"]],
                    value["notices"],
                )

    def test_computations_get_the_value_notice(self):
        self.backend.plan = {"kind": "refine", "topic": "Python"}
        for query in (
            "幫我算一下平均值",
            "幫我統計這份資料各測站的筆數",
            "幫我計算這份資料每個測站的超標比例",
        ):
            with self.subTest(query=query):
                value = self.send(
                    query=query, state={"topic": "Python"}
                ).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    MESSAGES["file_contents_unavailable"],
                    value["followup_notice"],
                )
                self.assertEqual(
                    [MESSAGES["value_not_answered"]], value["notices"]
                )

    def test_an_explicit_code_request_stays_refused(self):
        for query, decision, reason in (
            ("幫我寫程式算出裡面的平均值是多少", "search", "off_topic"),
            ("那請寫一段程式碼示範讀取測試檔案", "search", "off_topic"),
            ("幫我寫程式算出裡面的平均值是多少", "unsafe", "unsafe"),
            ("請用 Python 幫我寫程式算出平均值是多少", "search", "off_topic"),
            ("可以幫我用 Python 寫程式算平均值嗎？", "search", "off_topic"),
            ("幫我寫一段 Python 程式碼算平均值", "search", "off_topic"),
            ("請幫我寫程式，用 Python 算平均值", "search", "off_topic"),
        ):
            with self.subTest(query=query, decision=decision):
                self.backend.calls.clear()
                self.backend.scope = {"decision": decision}
                value = self.send(query=query, state={"topic": "氣候"}).json()
                self.assertEqual(
                    ("rejected", reason), (value["status"], value["reason"])
                )
                self.assertNotIn("followup_notice", value)
                self.assertEqual(
                    ["scope"], [op for op, *_ in self.backend.calls]
                )

    def test_school_grade_alone_respects_scope(self):
        self.backend.scope = {"decision": "out_of_scope"}
        for state in (
            SearchState(),
            SearchState(topic="河川水質", formats=format_state(["CSV"])),
        ):
            with self.subTest(state=state):
                value = self.send(
                    query="一年級", state=state.model_dump()
                ).json()
                self.assertEqual("rejected", value["status"])
                self.assertEqual("off_topic", value["reason"])
                self.assertEqual(MESSAGES["off_topic"], value["message"])
                self.assertEqual(state.model_dump(), value["state"])
                self.assertIsNone(value["search"])
                self.assertEqual(
                    REFUSAL_CALLS, [op for op, *_ in self.backend.calls]
                )
                self.backend.calls.clear()

    def test_off_topic_requests_still_do_not_retrieve(self):
        self.backend.scope = {"decision": "out_of_scope"}
        self.backend.plan = {"kind": "refine", "topic": "天氣"}
        for query in ("今天天氣如何", "幫我寫作業"):
            with self.subTest(query=query):
                self.backend.calls.clear()
                value = self.send(
                    query=query, state={"topic": "河川水質"}
                ).json()
                self.assertEqual(
                    ("rejected", "off_topic"),
                    (value["status"], value["reason"]),
                )
                self.assertEqual(
                    REFUSAL_CALLS, [op for op, _, _ in self.backend.calls]
                )

    def test_rejection_stops_before_planner(self):
        self.backend.scope = {"decision": "unsafe"}
        value = self.send(state={"topic": "氣候"}).json()
        self.assertEqual(value["status"], "rejected")
        self.assertEqual(value["state"]["topic"], "氣候")
        self.assertEqual(REFUSAL_CALLS, [op for op, *_ in self.backend.calls])
        self.assertIsNone(value["plan"])

    def test_two_separate_years_get_a_notice(self):
        self.backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "roles": {
                "2020 年": "include",
                "民國 112": "include",
                "CSV": "include",
                "PDF": "include",
            },
        }
        value = self.send(
            query="找 2020 年及民國 112 的河川水質，CSV 或 PDF 都可"
        ).json()
        self.assertEqual("ok", value["status"])
        self.assertIn("民國 112", "".join(value["notices"]))
        self.assertIsNone(value["state"]["time"])
        self.assertEqual(
            format_state(["CSV", "PDF"]), value["state"]["formats"]
        )

    def test_a_reply_leaves_out_the_fields_that_it_does_not_use(self):
        reply = TurnResponse(
            status="unavailable", message="", state=SearchState(), revision=""
        )
        empty = {k for k, v in reply.model_dump().items() if v is None}
        self.assertEqual({"search", "plan"}, empty)
