"""Exercise literal conditions with real planner parsing and API commits."""

from unittest.mock import patch

from search.api.retrieval.engine import RetrievalEngine
from search.tests.conversation_test_support import ConversationHTTPCase
from search.tests.fixtures import formats, include
from search.tests.test_conversation_decisions import coverage, decision


class LiteralConditionsTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def turn(
        self, query, subject, *, action="new_search", state=None, **fields
    ):
        clear = decision("clear", subject)
        overrides = {
            name: fields.pop(name)
            for name in ("time_decision", "format_decision", "place_decision")
            if name in fields
        }
        self.use_model_output(
            action=action,
            topic=subject,
            decisions={
                "subject": decision("set", subject),
                **{
                    name: overrides.get(f"{name}_decision", clear)
                    for name in ("time", "format", "place")
                },
            },
            **fields,
        )
        reply = self.send(query=query, state=state or {}).json()
        self.assertEqual("ok", reply["status"], reply)
        self.assertIsNotNone(reply["plan"].get("decisions"))
        return reply

    def assert_place_accounted(self, reply, value, keys):
        if reply["state"].get("place") not in keys:
            self.assertTrue(
                any(
                    value in notice and "未套用" in notice
                    for notice in reply["notices"]
                ),
                reply["notices"],
            )

    def test_resolved_region_survives_all_non_applying_decisions(self):
        for query, subject, place in (
            ("麻煩查北部的林地", "林地", "北部"),
            (
                "Find forest plots in southern Taiwan",
                "forest plots",
                "southern Taiwan",
            ),
        ):
            for operation, details in (
                ("clear", {}),
                ("keep", {}),
                ("set", {"reference": "named", "role": "preference"}),
                ("set", {"reference": "named", "role": "anchor"}),
            ):
                with self.subTest(query=query, operation=operation, **details):
                    reply = self.turn(
                        query,
                        subject,
                        place_decision=decision(operation, place, **details),
                    )
                    self.assert_place_accounted(
                        reply, place, {"region:北部", "region:南部"}
                    )

    def test_position_independent_place_names(self):
        for query, subject, place, code in (
            ("Find soil data in Taipei City", "soil", "Taipei City", "63000"),
            (
                "查鳥類分布，地點在臺南市安平區",
                "鳥類分布",
                "臺南市安平區",
                "67000360",
            ),
        ):
            with self.subTest(query=query):
                reply = self.turn(query, subject)
                self.assert_place_accounted(
                    reply, place, {f"prefer:{code}", f"county:{code}"}
                )

    def test_place_scan_skips_title_exclusion_and_foreign_qualifier(self):
        reply = self.turn(
            'Find "Taipei City" soil samples in Yilan County, '
            "excluding Hualien County; survey in southern Japan.",
            "soil samples",
        )
        self.assert_place_accounted(reply, "Yilan County", {"prefer:10002"})
        self.assertNotIn(
            reply["state"].get("place"), {"prefer:63000", "region:南部"}
        )
        notices = "".join(reply["notices"])
        self.assertNotIn("Taipei City", notices)
        self.assertNotIn("southern Japan", notices)

    def test_switch_uses_restated_range(self):
        for query, topic, operand in (
            (
                "找樹冠覆蓋從 2018 到 2020 年的資料",
                "樹冠覆蓋",
                "從 2018 到 2020 年",
            ),
            (
                "Find ferry records from 2018 through 2020",
                "ferry records",
                "2018 through 2020",
            ),
        ):
            with self.subTest(query=query):
                period = {"start": "2018", "end": "2020"}
                reply = self.turn(
                    query,
                    topic,
                    state={"topic": "road damage", "time": period},
                    time_decision=decision("clear", operand),
                )
                self.assertEqual(period, reply["state"]["time"])

    def test_unresolved_region_notice_names_the_region(self):
        reply = self.turn(
            "查東部的潮位資料",
            "潮位",
            place_decision=decision(
                "set", "東部", reference="unresolved", role="area"
            ),
        )
        self.assertNotIn("附近地區", "".join(reply["notices"]))
        self.assert_place_accounted(reply, "東部", {"region:東部"})

    def test_switch_uses_restated_conditions_with_keep_or_clear(self):
        for query, topic, year, file_name in (
            ("找 2022 年的漁獲統計 JSON", "漁獲統計", "2022 年", "JSON"),
            ("Find eel counts in 2022, TSV", "eel counts", "2022", "TSV"),
        ):
            for operation in ("keep", "clear"):
                with self.subTest(query=query, operation=operation):
                    reply = self.turn(
                        query,
                        topic,
                        state={
                            "topic": "land use",
                            "time": coverage("2022"),
                            "formats": formats([file_name]),
                        },
                        time_decision=decision(operation, year),
                        format_decision=decision(operation, file_name),
                    )
                    self.assertEqual(coverage("2022"), reply["state"]["time"])
                    self.assertEqual(
                        [file_name], reply["state"]["formats"]["include"]
                    )

    def test_home_page_examples_in_chinese(self):
        first = self.turn(
            "找北部從 2020 到 2025 年的土壤樣本 CSV",
            "土壤樣本",
            time={"start": "2020", "end": "2025"},
            time_decision=decision("set", "從 2020 到 2025 年"),
            formats=include("CSV"),
            format_decision=decision("set", "CSV"),
        )
        second = self.turn(
            "找 2024 年臺北市的河川水質監測 CSV",
            "河川水質監測",
            state=first["state"],
            time=coverage("2024"),
            time_decision=decision("set", "2024 年"),
            format_decision=decision("keep", "CSV"),
        )
        with self.subTest(turn=1):
            self.assert_place_accounted(first, "北部", {"region:北部"})
        with self.subTest(turn=2, condition="place"):
            self.assert_place_accounted(second, "臺北市", {"prefer:63000"})
        with self.subTest(turn=2, condition="format"):
            self.assertEqual(formats(["CSV"]), second["state"]["formats"])
        self.assertEqual(coverage("2024"), second["state"]["time"])
        self.assertEqual("河川水質監測", second["state"]["topic"])
