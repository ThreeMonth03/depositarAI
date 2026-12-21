"""Exercise literal conditions with real planner parsing and API commits."""

from unittest.mock import patch

import pytest

from search.api.retrieval.engine import RetrievalEngine, executable_conditions
from search.web.public_reply import _browser_notices
from tests.api.conversation.test_conversation_decisions import (
    coverage,
    decision,
)
from tests.support.conversation_http import (
    ConversationHTTPCase,
    slot_replies,
)
from tests.support.dataset_fixtures import formats, include

pytestmark = pytest.mark.image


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

    @slot_replies("include_only")
    def test_preference_is_public_but_not_executable(self):
        key = f"prefer:{64000}"
        reply = self.turn(
            "Find Kaohsiung City street trees with CSV only",
            "street trees",
            place_decision=decision(
                "set", "Kaohsiung City", reference="named", role="preference"
            ),
            format_decision=decision("set", "CSV only"),
            formats=include("CSV"),
        )
        search = reply["search"]
        self.assertEqual(key, reply["state"]["place"])
        self.assertEqual(key, search["applied_conditions"]["place"])
        self.assertIsNone(search["parsed_conditions"]["place"])
        self.assertNotIn(
            "place", executable_conditions(search["applied_conditions"])
        )
        checks = [
            p["conditions"]
            for op, p, _ in self.backend.calls
            if op in {"retrieve", "condition_states"}
        ]
        self.assertTrue(checks)
        self.assertTrue(
            all("place" not in conditions for conditions in checks)
        )

    @slot_replies("include_only")
    def test_carried_preference_without_anchor_has_no_omission(self):
        key = f"prefer:{10002}"
        for query, subject, followup in (
            (
                "Find Yilan County coastal erosion",
                "coastal erosion",
                "CSV only",
            ),
            ("找宜蘭縣的海岸侵蝕", "海岸侵蝕", "只要 CSV"),
        ):
            with self.subTest(query=query):
                first = self.turn(query, subject)
                self.assertEqual(key, first["state"]["place"])
                self.assertIsNone(first["state"].get("place_anchor"))
                self.use_model_output(
                    action="refine",
                    topic=None,
                    formats=include("CSV"),
                    decisions={
                        "subject": decision(
                            "keep", "topic", source="previous"
                        ),
                        "time": decision("keep", followup),
                        "format": decision("set", followup),
                        "place": decision("keep", "place", source="previous"),
                    },
                )
                second = self.send(query=followup, state=first["state"]).json()
                self.assertEqual("ok", second["status"], second)
                self.assertEqual(
                    key, second["search"]["applied_conditions"]["place"]
                )
                self.assertEqual([], second["notices"])

    def test_direction_omission_identifies_localizable_category(self):
        for query, subject, place in (
            (
                "Find coastal erosion in northern Canada",
                "coastal erosion",
                "Canada",
            ),
            ("找加拿大東部的海岸侵蝕", "海岸侵蝕", "加拿大"),
        ):
            with self.subTest(query=query):
                reply = self.turn(query, subject)
                self.assertIn("未套用的條件：地區篩選。", reply["notices"])
                labels = [
                    label
                    for item in reply["notice_details"]["notices"]
                    if item["code"] == "conditions_omitted"
                    for label in item["params"]["labels"]
                ]
                self.assertIn(
                    {"kind": "category", "value": "area_filter"}, labels
                )
                self.assertIn({"kind": "literal", "value": place}, labels)

    def test_western_taiwan_notice_keeps_canonical_region_through_bff(self):
        for query, topic in (
            (
                "Find kite launch counts in Western Taiwan",
                "kite launch counts",
            ),
            ("Find kite launch counts in Taiwan's west", "kite launch counts"),
            ("找西臺灣的紙鳶放飛次數", "紙鳶放飛次數"),
            ("找台湾西部的纸鸢放飞次数", "纸鸢放飞次数"),
        ):
            with self.subTest(query=query):
                self.use_model_output(topic=topic)
                reply = self.send(query=query).json()
                self.assertEqual("ok", reply["status"], reply)
                self.assertIsNone(reply["state"].get("place"))
                notices = reply["notice_details"]["notices"]
                _browser_notices(reply)
                self.assertEqual(notices, reply["notices"])
                self.assertEqual("conditions_omitted", notices[0]["code"])
                self.assertEqual(
                    [{"kind": "category", "value": "region 西部"}],
                    notices[0]["params"]["labels"],
                )

    @slot_replies("not_time", "not_condition")
    def test_legacy_year_omission_carries_a_civil_value(self):
        self.use_model_output(topic="noise measurements")
        reply = self.send(
            query="Find noise measurements for 2020 in CSV."
        ).json()
        self.assertEqual("ok", reply["status"])
        labels = [
            label
            for item in reply["notice_details"]["notices"]
            if item.get("code") == "conditions_omitted"
            for label in item["params"]["labels"]
        ]
        self.assertIn({"kind": "category", "value": "period 2020"}, labels)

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
        self.assert_place_accounted(reply, "Yilan County", {f"prefer:{10002}"})
        self.assertNotIn(
            reply["state"].get("place"), {f"prefer:{63000}", "region:南部"}
        )
        notices = "".join(reply["notices"])
        self.assertNotIn("Taipei City", notices)
        self.assertNotIn("southern Japan", notices)

    @slot_replies("start", "end")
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

    @slot_replies("single", "include_only")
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

    def test_independent_refine_switches_even_with_generic_overlap(self):
        for old, query, topic in (
            (
                "bird population survey",
                "Find a lichen population survey",
                "lichen population survey",
            ),
            ("鳥類分布調查", "找道路交通調查", "道路交通調查"),
        ):
            for action in ("refine", "new_search"):
                with self.subTest(query=query, action=action):
                    reply = self.turn(
                        query,
                        topic,
                        action=action,
                        state={"topic": old, "formats": formats(["PDF"])},
                    )
                    self.assertEqual("new_search", reply["plan"]["action"])
                    self.assertEqual(topic, reply["state"]["topic"])
                    self.assertIsNone(reply["state"]["formats"])

    def test_unrelated_subject_in_a_search_request_switches(self):
        for old, query, topic in (
            (
                "bird population survey",
                "Search for soil erosion records.",
                "soil erosion",
            ),
            ("鳥類分布調查", "幫我找土壤侵蝕資料", "土壤侵蝕"),
        ):
            with self.subTest(query=query):
                reply = self.turn(
                    query,
                    topic,
                    action="refine",
                    state={"topic": old, "formats": formats(["PDF"])},
                )
                self.assertEqual("new_search", reply["plan"]["action"])
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertIsNone(reply["state"]["formats"])

    def refine(self, old, query, focus):
        reply = self.turn(
            query,
            focus,
            action="refine",
            state={"topic": old, "formats": formats(["PDF"])},
        )
        self.assertEqual("refine", reply["plan"]["action"])
        self.assertEqual(["PDF"], reply["state"]["formats"]["include"])
        return reply["state"]["topic"]

    def test_narrowing_reply_without_a_search_request_joins_the_topic(self):
        for old, query, focus in (
            ("bird population survey", "Only the wetland ones.", "wetland"),
            ("bird population survey", "Just the nesting records.", "nesting"),
            ("鳥類分布調查", "只要濕地的那些。", "濕地"),
            ("鳥類分布調查", "只看有繁殖紀錄的。", "繁殖"),
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    f"{old} {focus}", self.refine(old, query, focus)
                )

    def test_request_sharing_a_modifier_stays_a_refinement(self):
        for old, query, focus in (
            (
                "bird population survey",
                "Find bird nesting sites",
                "bird nesting sites",
            ),
            ("鳥類分布調查", "找鳥類繁殖地", "鳥類繁殖地"),
        ):
            with self.subTest(query=query):
                topic = self.refine(old, query, focus)
                self.assertTrue(topic.startswith(old), topic)

    @slot_replies(
        "single",
        "include_only",
        variants={
            ("2020", "2025 年", "CSV"): (
                "start",
                "end",
                "include_only",
            )
        },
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
            self.assert_place_accounted(second, "臺北市", {f"prefer:{63000}"})
        with self.subTest(turn=2, condition="format"):
            self.assertEqual(formats(["CSV"]), second["state"]["formats"])
        self.assertEqual(coverage("2024"), second["state"]["time"])
        self.assertEqual("河川水質監測", second["state"]["topic"])

    @slot_replies("single", "include_only")
    def test_home_page_examples_in_english(self):
        first = self.turn(
            "Find northern Taiwan soil samples for 2024, CSV only.",
            "soil samples",
            time=coverage("2024"),
            time_decision=decision("set", "2024"),
            formats=include("CSV"),
            format_decision=decision("set", "CSV only"),
        )
        second = self.turn(
            "Find Taipei City river water quality monitoring data for "
            "2024, CSV only.",
            "river water quality monitoring",
            action="refine",
            state=first["state"],
            time_decision=decision("keep", "2024"),
            format_decision=decision("keep", "CSV"),
        )
        with self.subTest(turn=1):
            self.assert_place_accounted(
                first, "northern Taiwan", {"region:北部"}
            )
        with self.subTest(turn=2, condition="place"):
            self.assert_place_accounted(
                second, "Taipei City", {f"prefer:{63000}"}
            )
        with self.subTest(turn=2, condition="subject"):
            self.assertEqual(
                "river water quality monitoring", second["state"]["topic"]
            )
        self.assertEqual(coverage("2024"), second["state"]["time"])
        self.assertEqual(["CSV"], second["state"]["formats"]["include"])
