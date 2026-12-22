"""Ground file formats and extensions in the user's words."""

import json
import unittest
from typing import get_args
from unittest.mock import patch

import pytest

from search.api.conversation.extract import literal_refinement
from search.api.conversation.file_grounding import (
    required_together,
    stated_extension,
    stated_format_conditions,
    ungrounded_extensions,
)
from search.api.conversation.planner_models import TurnPlan
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.conversation.worker import plan as worker_plan
from search.planning.conditions import FORMATS, FormatName
from tests.support.conversation_http import (
    ConversationHTTPCase,
    slot_replies,
)
from tests.support.conversation_regressions import (
    grammar_regressions,
    written_format_regressions,
)
from tests.support.dataset_fixtures import PLAN, include
from tests.support.dataset_fixtures import formats as format_state
from tests.support.growth import cost_ratio

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ContractTests(unittest.TestCase):
    def test_only_explicit_wording_requires_every_format(self):
        for query, names in (
            (
                "河川資料，要有 CSV 也要有 PDF，但不要 ZIP 跟 SHP",
                {"CSV", "PDF"},
            ),
            ("CSV 和 PDF 兩個都要", {"CSV", "PDF"}),
            ("CSV、JSON都要有", {"CSV", "JSON"}),
            ("同時有CSV和PDF", {"CSV", "PDF"}),
            ("both CSV and PDF", {"CSV", "PDF"}),
            ("GEOJSON和JSON都要", {"GEOJSON", "JSON"}),
            # Any one, or merely naming formats, is not this wording.
            ("CSV 或 PDF 任一即可", set()),
            ("CSV 和 PDF 其中一個可有可無", set()),
            ("找有 CSV 和 PDF 的河川資料", set()),
            ("CSV和PDF都可以", set()),
            ("CSV和PDF都要排除", set()),
            ("不要CSV也要PDF", set()),
        ):
            with self.subTest(query=query):
                self.assertEqual(names, required_together(query))

    def test_format_parsing_is_bounded(self):
        def edit(repetitions):
            return f"排除 {format_list(repetitions)}。"

        def mode(repetitions):
            return f"{format_list(repetitions)} 都要。"

        def format_list(repetitions):
            return "、".join(("CSV", "PDF", "JSON", "ZIP") * repetitions)

        expected = {"CSV", "PDF", "JSON", "ZIP"}
        for parse, query in (
            (stated_format_conditions, edit),
            (required_together, mode),
        ):
            with self.subTest(parse=parse.__name__):
                longest = query(8).ljust(512, "。")
                self.assertEqual(expected, parse(longest))
                self.assertFalse(parse(longest + "。"), "over 512 characters")
                self.assertFalse(parse(query(9)), "over 32 formats")
                # Four times as many formats, within both limits.
                self.assertLess(cost_ratio(parse, query(2), query(8)), 16)

    def test_format_vocabulary_has_one_ordered_source(self):
        self.assertTrue({"CSV", "PDF", "HEIC", "WAV", "KML"} <= set(FORMATS))
        self.assertEqual(FORMATS, get_args(FormatName))
        self.assertEqual(len(set(FORMATS)), len(FORMATS))

    def test_tiff_spellings_are_recognized_by_text_search(self):
        for name in ("TIF", "TIFF"):
            with self.subTest(name=name):
                self.assertEqual(
                    {"CSV", "TIFF"}, stated_format_conditions(f"CSV 或 {name}")
                )
                request = TurnRequest(
                    query=name, state=SearchState(topic="氣候")
                )
                self.assertFalse(literal_refinement(request))

    def test_extension_grounding_needs_the_users_own_text(self):
        for text, value, stated in (
            ("找 .ABC123 的資料", "abc123", True),
            ("副檔名 abc123", "abc123", True),
            ("file extension TAR.GZ", "tar.gz", True),
            ("monitoring.csv.gz 的檔案", "csv.gz", True),
            ("monitoring.csv.gz 的檔案", "gz", True),
            ("monitoring.csv.gz 的檔案", "csv", False),
            ("找 .xabc123", "abc123", False),
            ("找 .abc1234", "abc123", False),
            ("找 abc123", "abc123", False),
            ("只要 CSV", "csv", False),
            ("水質資料", "zip", False),
            # Bare values count only in the list right after the word.
            ("副檔名是 ABC123", "abc123", True),
            ("副檔名：ＡＢＣ１２３", "abc123", True),
            ("副檔名不是 zip", "zip", True),
            ("副檔名只要 abc123。", "abc123", True),
            ("副檔名要 csv、tsv 或 txt", "txt", True),
            ("副檔名不要zip和rar的檔案", "rar", True),
            ("extensions: csv, zip", "zip", True),
            ("extension is csv.", "csv", True),
            ("我要 CSV 格式的水質資料，副檔名不要 .zip", "zip", True),
            ("我要 CSV 格式的水質資料，副檔名不要 .zip", "csv", False),
            ("要 GeoJSON 的資料，但副檔名不要 zip", "zip", True),
            ("要 GeoJSON 的資料，但副檔名不要 zip", "geojson", False),
            ("abc123 副檔名", "abc123", False),
            ("water quality data without extension .zip", "water", False),
            ("副檔名 csv and zip files", "files", False),
            ("extensionless csv", "csv", False),
            # A later clause needs its own extension word or a dot.
            ("副檔名要 csv，不要 zip", "zip", False),
        ):
            with self.subTest(text=text, value=value):
                self.assertIs(stated_extension(value, text), stated)
        state = SearchState(
            topic="水質", extensions=format_state(exclude=["zip"])
        )

        def plan(action, extensions):
            return TurnPlan.model_validate(
                {
                    **PLAN,
                    "action": action,
                    "topic": "水質" if action == "new_search" else None,
                    "extensions": extensions,
                }
            )

        restated = {"include": "keep", "exclude": ["zip", "rar"]}
        self.assertFalse(
            ungrounded_extensions(
                plan("refine", restated), state, ("也不要 .rar",)
            )
        )
        # A new search starts over, so the old value is not grounded.
        self.assertTrue(
            ungrounded_extensions(
                plan("new_search", restated), state, ("也不要 .rar",)
            )
        )
        self.assertTrue(
            ungrounded_extensions(
                plan("refine", include("abc123")), state, ("只要 CSV", "")
            )
        )
        # A format named elsewhere in the sentence is not an extension.
        mixed = include("csv", exclude=["zip"])
        cue = "我要 CSV 格式的水質資料，副檔名不要 .zip"
        self.assertTrue(
            ungrounded_extensions(plan("refine", mixed), state, (cue,))
        )
        self.assertFalse(
            ungrounded_extensions(
                plan("refine", {"include": "keep", "exclude": ["zip"]}),
                state,
                (cue,),
            )
        )
        self.assertFalse(
            ungrounded_extensions(
                plan("refine", include("abc123")), state, ("", "副檔名 abc123")
            )
        )
        self.assertFalse(
            ungrounded_extensions(plan("refine", "clear"), state, ("",))
        )


class ConversationHTTPTests(ConversationHTTPCase):
    def test_quotes_can_mark_a_format_operand_or_a_title(self):
        self.use_model_output(action="refine", topic=None)
        previous = {
            "topic": "航道疏濬紀錄",
            "formats": format_state(["CSV"], exclude=["ZIP"]),
        }
        for query, expected in (
            ("格式換成「PDF」", format_state(["PDF"], exclude=["ZIP"])),
            ('switch to "XLSX"', format_state(["XLSX"], exclude=["ZIP"])),
            ("查書名《格式換成 PDF》", previous["formats"]),
            ("改找「PDF」的書目", None),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                reply = self.send(query=query, state=previous)
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual(expected, reply.json()["state"]["formats"])
                retrieval = next(
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                )
                self.assertEqual(
                    expected, retrieval["conditions"].get("formats")
                )

    def test_postposed_file_exclusions_reach_retrieval(self):
        for clause, field, value in (
            ("CSV 格式的不要", "formats", "CSV"),
            ("JSON 檔案請排除", "formats", "JSON"),
            (".zip 檔排除", "extensions", "zip"),
            ("副檔名 .bak 的請剔除", "extensions", "bak"),
        ):
            with self.subTest(clause=clause):
                self.backend.plan = {
                    **PLAN,
                    "topic": "木材密度",
                    field: {"include": "keep", "exclude": [value]},
                }
                self.assert_retrieved_conditions(
                    f"找木材密度，{clause}",
                    {},
                    "木材密度",
                    **{field: format_state(exclude=[value])},
                )

    def test_file_exclusion_evidence_preserves_direction_and_book_titles(self):
        for query, field, edit, expected in (
            (
                "找木材密度，格式不要 JSON",
                "formats",
                {"exclude": ["JSON"]},
                "ok",
            ),
            (
                "找木材密度，不要 .zip 檔",
                "extensions",
                {"exclude": ["zip"]},
                "ok",
            ),
            (
                "找《CSV 格式的不要》的書目",
                "formats",
                {"exclude": ["CSV"]},
                "clarification_required",
            ),
            (
                "找〈.zip 檔排除〉的書目",
                "extensions",
                {"exclude": ["zip"]},
                "clarification_required",
            ),
            (
                "找木材密度，CSV 檔不要",
                "formats",
                include("CSV"),
                "clarification_required",
            ),
            (
                "找木材密度，.zip 檔排除",
                "extensions",
                include("zip"),
                "clarification_required",
            ),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {
                    **PLAN,
                    "topic": "木材密度",
                    field: {"include": "keep", **edit},
                }
                reply = self.send(
                    query=query, state={"topic": "木材密度"}
                ).json()
                self.assertEqual("ok", reply["status"], reply)
                applied = reply["state"][field] or format_state()
                if expected == "clarification_required":
                    self.assertFalse(applied["include"])
                    if "書目" in query:
                        self.assertFalse(applied["exclude"])
                else:
                    self.assertEqual(edit["exclude"], applied["exclude"])

    def test_main_grammar_regressions(self):
        for case, request, plan, expected in grammar_regressions():
            with self.subTest(case=case, query=request["query"]):
                self.assert_grammar_turn(request, plan, expected)

    def test_written_formats_ground_replacements_after_clear(self):
        for request, plan, expected in written_format_regressions():
            with self.subTest(query=request["query"]):
                self.assert_grammar_turn(request, plan, expected)

    @slot_replies("exclude")
    def test_file_mentions_ground_only_their_stated_group(self):
        for field, value, query in (
            ("formats", "ZIP", "找木材密度資料，格式不要 ZIP"),
            ("extensions", "zip", "找木材密度資料，副檔名不要 zip"),
        ):
            with self.subTest(field=field):
                self.backend.calls.clear()
                self.use_model_output(
                    topic="木材密度", **{field: include(value)}
                )
                result = self.send(
                    query=query, state={"topic": "木材密度"}
                ).json()
                self.assertEqual("ok", result["status"])
                applied = result["state"][field] or format_state()
                self.assertNotIn(value, applied["include"])
                self.assertIsNotNone(result["search"])

    @slot_replies("include_only")
    def test_dated_replacement_accepts_the_same_quoted_format_operand(self):
        self.use_model_output(action="clarify", topic=None)
        previous = {
            "topic": "船塢測繪",
            "time": {"start": "2000", "end": "2000"},
            "formats": format_state(["CSV"]),
        }
        for query in (
            "涵蓋 2001 年的資料，改「PDF」",
            "涵蓋 2001 年的影像，格式改成『JPEG』",
        ):
            with self.subTest(query=query):
                value = self.send(query=query, state=previous).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    {"start": "2001", "end": "2001"},
                    value["state"]["time"],
                )
                expected = "PDF" if "PDF" in query else "JPEG"
                self.assertEqual(
                    [expected], value["state"]["formats"]["include"]
                )
        for planned in ("keep", include("PDF")):
            with self.subTest(planned=planned):
                self.use_model_output(
                    action="refine", topic=None, formats=planned
                )
                value = self.send(
                    query="繼續查船塢測繪，格式換成「PDF」", state=previous
                ).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(["PDF"], value["state"]["formats"]["include"])

    def test_extension_replacement_uses_the_validator_vocabulary(self):
        self.use_model_output(
            action="refine", topic=None, extensions=include("png")
        )
        previous = {
            "topic": "海報",
            "extensions": format_state(["jpg"], exclude=["zip"]),
        }
        for query in ("suffix: png", "擴展名: png"):
            with self.subTest(query=query):
                value = self.send(query=query, state=previous).json()
                expected = format_state(["png"], exclude=["zip"])
                self.assertEqual(expected, value["state"]["extensions"])
                self.assertEqual(
                    expected,
                    value["search"]["applied_conditions"]["extensions"],
                )

    def test_model_cannot_introduce_an_extension(self):
        state = {"topic": "水質"}
        for query, extensions in (
            ("只要 CSV，副檔名限 .tsv", include("csv")),
            ("找 .abc123", include("abc1234")),
            ("不要壓縮檔", {"include": "keep", "exclude": ["zip"]}),
            (
                "我要 CSV 格式的資料，副檔名不要 .zip",
                include("csv", exclude=["zip"]),
            ),
            ("要 GeoJSON 的資料，但副檔名不要 zip", include("geojson")),
        ):
            self.backend.calls.clear()
            self.backend.plan = {
                **PLAN,
                "action": "refine",
                "topic": None,
                "extensions": extensions,
            }
            with self.subTest(query=query):
                value = self.send(query=query, state=state).json()
                self.assertEqual("ok", value["status"])
                self.assertEqual(query == "不要壓縮檔", bool(value["notices"]))
                applied = value["state"]["extensions"] or format_state()
                self.assertNotIn("abc1234", applied["include"])
                self.assertNotIn("csv", applied["include"])
                self.assertNotIn("geojson", applied["include"])
                self.assertIsNotNone(value["search"])

    def test_named_format_does_not_supply_extension_evidence(self):
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("CSV"),
            "extensions": include("csv"),
        }
        value = self.send(
            query="只留 CSV 格式", state={"topic": "水質"}
        ).json()
        self.assertEqual("ok", value["status"])
        self.assertIsNotNone(value["search"])
        self.assertEqual(["CSV"], value["state"]["formats"]["include"])
        self.assertIsNone(value["state"]["extensions"])
        self.assertEqual([], value["notices"])

    @slot_replies("single", "exclude", preserve_fields=True)
    def test_malformed_model_extension_asks_and_keeps_the_state(self):
        state = {
            "topic": "水質",
            "time": {"start": "2024", "end": "2024"},
            "formats": format_state(["CSV"]),
            "extensions": format_state(exclude=["zip"]),
        }
        model_output = {
            "action": "refine",
            "topic": "河川水質",
            # A valid time change in the same plan must not apply either.
            "time": {"start": "2020", "end": "2020"},
            "formats": "clear",
            "extensions": {"include": "keep", "exclude": ["c*"]},
            "reason": "none",
        }
        with (
            patch("search.api.conversation.worker.ModelTransport"),
            patch("search.api.conversation.worker.LocalPlanner") as model,
        ):
            model.return_value.generate.return_value = {
                "status": "ok",
                "visible_output": json.dumps(model_output),
            }
            self.backend.plan = worker_plan(
                TurnRequest(
                    query="改成2020年，不要 .c*", state=state
                ).model_dump()
            )
        self.assertEqual(
            self.backend.plan, {"error": "planner_invalid_extensions"}
        )
        response = self.send(query="改成2020年，不要 .c*", state=state)
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual("ok", value["status"])
        self.assertIn("副檔名", "".join(value["notices"]))
        self.assertEqual(state["extensions"], value["state"]["extensions"])
        self.assertEqual(state["formats"], value["state"]["formats"])
        self.assertEqual(
            {"start": "2020", "end": "2020"}, value["state"]["time"]
        )
        self.assertIsNotNone(value["search"])

    def test_model_extension_duplicates_and_limit(self):
        state = {"topic": "水質"}
        for query, extensions, expected in (
            ("繼續查水質", include("CSV", ".csv"), format_state(["csv"])),
            (
                "副檔名不要 a、b、c、d、e",
                {"include": "keep", "exclude": ["a", "b", "c", "d", "e"]},
                None,
            ),
        ):
            output = {
                "action": "refine",
                "topic": None,
                "time": "keep",
                "formats": "keep",
                "extensions": extensions,
                "reason": "none",
            }
            if expected is None:
                output["mention_roles"] = {
                    str(index): {"role": "exclude"} for index in range(1, 6)
                }
            with (
                self.subTest(query=query),
                patch("search.api.conversation.worker.ModelTransport"),
                patch("search.api.conversation.worker.LocalPlanner") as model,
            ):
                model.return_value.generate.return_value = {
                    "status": "ok",
                    "visible_output": json.dumps(output),
                }
                self.backend.plan = worker_plan(
                    TurnRequest(query=query, state=state).model_dump()
                )
                if expected:
                    self.assertEqual(
                        include("csv"), self.backend.plan["extensions"]
                    )
                previous = (
                    {**state, "extensions": expected} if expected else state
                )
                value = self.send(query=query, state=previous).json()
                self.assertEqual(value["state"]["extensions"], expected)
                if expected is None:
                    self.assertEqual(
                        (value["status"], value["reason"]),
                        ("ok", "none"),
                    )
                    self.assertIn("副檔名", "".join(value["notices"]))

    def test_client_state_extensions_are_still_validated(self):
        response = self.send(
            state={
                "topic": "水質",
                "extensions": format_state(["ABC123"]),
            }
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.backend.calls, [])

    def test_explicit_format_exclusion_survives_an_omitted_plan_group(self):
        # The archive committed CSV and no exclusion, and reported ZIP
        # missing. Reconstruct just the planner's effective format edit.
        self.backend.plan = {
            **PLAN,
            "topic": "河川水質",
            "formats": include("CSV"),
            "time_op": "set",
            "time": {"start": "2021", "end": "2021"},
        }
        for query, excluded in (
            ("找 2021 年的河川水質資料，格式限 CSV，排除 ZIP", ["ZIP"]),
            ("找 2021 年的河川水質資料，格式限 CSV排除 ZIP", ["ZIP"]),
            ("找 2021 年的河川水質資料，格式限 CSV 排除 ZIP", ["ZIP"]),
            (
                "找 2021 年河川水質，只要 CSV，但不要 ZIP 跟 SHP",
                ["SHP", "ZIP"],
            ),
            ("找 2021 年河川水質，只要 CSV，排除 .zip", []),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                value = self.send(query=query).json()
                self.assertEqual("ok", value["status"], value)
                expected = format_state(["CSV"], exclude=excluded)
                self.assertEqual(expected, value["state"]["formats"])
                self.assertEqual(
                    expected, value["search"]["applied_conditions"]["formats"]
                )
                self.assertEqual([], value["notices"])
                payload = next(
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                )
                self.assertEqual(expected, payload["conditions"]["formats"])

    def test_stated_format_aliases_reach_retrieval(self):
        for query, name in (
            ("找河川水質，只要逗號分隔格式", "CSV"),
            ("Find river water data in comma-separated values", "CSV"),
            ("找河川水質，只要 Excel 格式", "XLSX"),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {**PLAN, "formats": include(name)}
                value = self.send(query=query).json()
                self.assertEqual("ok", value["status"], value["message"])
                self.assertEqual(
                    format_state([name]),
                    value["state"]["formats"],
                )
                self.assertEqual(
                    [{"formats": format_state([name])}],
                    [
                        payload["conditions"]
                        for op, payload, _ in self.backend.calls
                        if op == "retrieve"
                    ],
                )

    def test_format_replacement_can_include_a_closed_period(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "ambiguous_time",
        }
        state = {"topic": "古河道圖", "formats": format_state(["PDF"])}
        for query, name, start, end in (
            ("改拿 TIF，涵蓋 1960 到 1962 年", "TIFF", "1960", "1962"),
            ("改成 PNG，涵蓋 1981 到 1983 年", "PNG", "1981", "1983"),
        ):
            with self.subTest(query=query):
                self.assert_condition_search(
                    query,
                    state,
                    formats=format_state([name]),
                    time={"start": start + "-01-01", "end": end + "-12-31"},
                )

    def test_naming_an_unavailable_format_searches_with_a_notice(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "unsupported_condition",
        }
        for query, name in (
            ("請找水文資料，格式要 Parquet", "Parquet"),
            ("請找海浪圖的WEBP格式", "WEBP"),
        ):
            with self.subTest(query=query):
                reply = self.assert_condition_search(query)
                self.assertIn(
                    f"未套用的條件：{name}。", "".join(reply["notices"])
                )
        for query in ("水文資料要某種格式", "我需要指定格式的海浪圖"):
            with self.subTest(query=query):
                result = self.assert_condition_search(query)
                self.assertIn("無法確認的檔案格式", "".join(result["notices"]))

    def test_supported_file_filter_survives_an_unavailable_format(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "unsupported_condition",
        }
        result = self.assert_condition_search(
            "找河岸植生調查，要有 CSV 及 WEBP",
            formats=format_state(["CSV"]),
        )
        self.assertIn("未套用的條件：WEBP。", "".join(result["notices"]))

    def test_unsupported_format_only_cannot_supply_a_search_topic(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "unsupported_condition",
        }
        for state in ({}, {"topic": "水文監測"}):
            with self.subTest(state=state):
                self.backend.calls.clear()
                result = self.send(query="改成 WEBP", state=state).json()
                self.assertEqual("ok", result["status"])
                self.assertEqual(
                    state.get("topic", ""), result["state"]["topic"]
                )
                self.assertIn("WEBP", "".join(result["notices"]))
                self.assertIsNone(result["state"]["formats"])
                self.assertIsNotNone(result["search"])

    def test_supported_format_only_browses_by_format(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "unsupported_condition",
        }
        for query in ("只要 HEIC", "改成 WAV", "Switch to KML."):
            with self.subTest(query=query):
                result = self.send(query=query, state={}).json()
                self.assertEqual("ok", result["status"])
                self.assertEqual("", result["state"]["topic"])
                self.assertIsNotNone(result["search"])
                self.assertEqual([], result["notices"])

    def test_plural_format_in_a_dataset_request_is_grounded(self):
        self.backend.plan = {**PLAN, "formats": include("PDF")}
        self.assert_condition_search(
            "Which PDFs cover moth surveys?", formats=format_state(["PDF"])
        )

    def test_container_request_does_not_assume_a_specific_format(self):
        self.backend.plan = {**PLAN, "formats": include("ZIP")}
        result = self.assert_condition_search("找林地樣區影像的壓縮檔")
        self.assertIn("未套用的條件：壓縮檔。", "".join(result["notices"]))

    def test_unstated_dates_and_formats_do_not_reach_retrieval(self):
        committed = SearchState(
            topic="森林調查",
            time={"start": "2010", "end": "2015"},
            formats=format_state(["CSV"], exclude=["ZIP"]),
        ).model_dump()
        for query, edit in (
            (
                "改成 2020 年第一季",
                {
                    "time_op": "set",
                    "time": {"start": "2020-02", "end": "2020-03"},
                },
            ),
            ("改成 CSV 和 JSON", {"formats": include("CSV", "JSON", "PDF")}),
            (
                "不要 JSON",
                {"formats": {"include": "keep", "exclude": ["JSON", "PDF"]}},
            ),
            (
                "把期間改成 2020 年到 2022 年",
                {
                    "time_op": "set",
                    "time": {"start": "2020", "end": "2021"},
                },
            ),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": None,
                    **edit,
                }
                value = self.send(
                    query=query,
                    state=committed,
                    pending="再加上 2021 年，改成 PDF",
                ).json()
                self.assertEqual("ok", value["status"])
                self.assertEqual(committed["topic"], value["state"]["topic"])
                self.assertNotIn("PDF", str(value["state"]["formats"]))
                self.assertNotEqual(
                    {"start": "2020-02", "end": "2020-03"},
                    value["state"]["time"],
                )
                self.assertNotEqual(
                    {"start": "2020", "end": "2021"}, value["state"]["time"]
                )
                self.assertIsNotNone(value["search"])
