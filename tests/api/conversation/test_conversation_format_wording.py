"""Ground file formats and extensions in the user's words."""

import unittest

from depositarai.api.conversation.format_wording import (
    excludes_formats,
    required_together,
    stated_formats,
)
from depositarai.conditions.query import FORMATS
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import PLAN
from tests.support.dataset_fixtures import formats as format_state
from tests.support.growth import cost_ratio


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
            (stated_formats, edit),
            (required_together, mode),
        ):
            with self.subTest(parse=parse.__name__):
                longest = query(8).ljust(512, "。")
                self.assertEqual(expected, parse(longest))
                self.assertFalse(parse(longest + "。"), "over 512 characters")
                self.assertFalse(parse(query(9)), "over 32 formats")
                # Four times as many formats, within both limits.
                ratio = cost_ratio(
                    lambda text, ending, parse=parse: parse(text + ending),
                    query(2),
                    query(8),
                )
                self.assertLess(ratio, 16)

    def test_format_vocabulary_has_one_ordered_source(self):
        self.assertTrue({"CSV", "PDF", "HEIC", "WAV", "KML"} <= set(FORMATS))
        self.assertEqual(len(set(FORMATS)), len(FORMATS))


class ConversationHTTPTests(ConversationHTTPCase):
    def test_quotes_can_mark_a_format_operand_or_a_title(self):
        previous = {
            "topic": "航道疏濬紀錄",
            "formats": format_state(["CSV"], exclude=["ZIP"]),
        }
        for query, topic, roles, expected in (
            ("格式換成「PDF」", None, {"PDF": "only"}, ["PDF"]),
            ('switch to "XLSX"', None, {"XLSX": "only"}, ["XLSX"]),
            ("航道《格式換成 PDF》", "航道《格式換成 PDF》", {}, ["CSV"]),
            ("航道「PDF」書目", "航道「PDF」書目", {}, ["CSV"]),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {
                    "kind": "refine",
                    "topic": topic,
                    "roles": roles,
                }
                reply = self.send(query=query, state=previous)
                self.assertEqual(200, reply.status_code, reply.text)
                formats = format_state(expected, exclude=["ZIP"])
                self.assertEqual(formats, reply.json()["state"]["formats"])
                retrieval = next(
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                )
                self.assertEqual(
                    formats, retrieval["conditions"].get("formats")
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
                    "roles": {"1": "exclude"},
                }
                self.assert_first_retrieval_fields(
                    f"找木材密度，{clause}",
                    {},
                    "木材密度",
                    **{field: format_state(exclude=[value])},
                )

    def test_a_planner_cannot_turn_an_exclusion_into_a_requirement(self):
        for query, word in (
            ("找木材密度，CSV 檔不要", "CSV"),
            ("找木材密度，.zip 檔排除", ".zip"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": "木材密度",
                    "roles": {word: "include"},
                    "outside_schema": True,
                }
                reply = self.send(query=query).json()
                self.assertEqual("degraded", reply["status"], reply)
                self.assertIsNone(reply["state"]["formats"])
                self.assertIsNone(reply["state"]["extensions"])

    def test_a_suffix_list_leaves_the_next_exclusion_after_a_sharp_s(self):
        # ß has another length in lower case that is only for comparing.
        for street in ("Fußgängerstraße, Größe", "Boulevard"):
            query = f"{street}, 副檔名 csv, 不要 PDF"
            with self.subTest(query=query):
                self.assertTrue(excludes_formats(query))

    def test_a_book_title_excludes_nothing(self):
        for query in ("找《CSV 格式的不要》的書目", "找〈.zip 檔排除〉的書目"):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": query[1:]}
                reply = self.send(query=query).json()
                self.assertEqual("ok", reply["status"], reply)
                self.assertIsNone(reply["state"]["formats"])
                self.assertIsNone(reply["state"]["extensions"])

    def test_extension_replacement_uses_the_validator_vocabulary(self):
        previous = {
            "topic": "海報",
            "extensions": format_state(["jpg"], exclude=["zip"]),
        }
        for query in ("suffix: png", "擴展名: png"):
            with self.subTest(query=query):
                self.backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {"png": "only"},
                }
                value = self.send(query=query, state=previous).json()
                expected = format_state(["png"], exclude=["zip"])
                self.assertEqual(expected, value["state"]["extensions"])
                self.assertEqual(
                    expected,
                    value["search"]["applied_conditions"]["extensions"],
                )

    def test_a_format_and_a_suffix_stay_apart(self):
        state = {"topic": "水質"}
        for query, roles, formats, suffixes in (
            (
                "只要 CSV，副檔名限 .tsv",
                {"CSV": "include", ".tsv": "include"},
                ["CSV"],
                format_state(["tsv"]),
            ),
            (
                "找 .abc123",
                {".abc123": "include"},
                None,
                format_state(["abc123"]),
            ),
            (
                "我要 CSV 格式的資料，副檔名不要 .zip",
                {"CSV": "include", ".zip": "exclude"},
                ["CSV"],
                format_state(exclude=["zip"]),
            ),
            (
                "要 GeoJSON 的資料，但副檔名不要 zip",
                {"GeoJSON": "include", "zip": "exclude"},
                ["GEOJSON"],
                format_state(exclude=["zip"]),
            ),
        ):
            self.backend.plan = {
                **PLAN,
                "kind": "refine",
                "topic": None,
                "roles": roles,
            }
            with self.subTest(query=query):
                value = self.send(query=query, state=state).json()
                self.assertEqual("ok", value["status"])
                self.assertEqual([], value["notices"])
                self.assertEqual(
                    formats and format_state(formats),
                    value["state"]["formats"],
                )
                self.assertEqual(suffixes, value["state"]["extensions"])

    def test_named_format_does_not_supply_extension_evidence(self):
        self.backend.plan = {
            **PLAN,
            "kind": "refine",
            "topic": None,
            "roles": {"CSV": "include"},
        }
        value = self.send(
            query="只留 CSV 格式", state={"topic": "水質"}
        ).json()
        self.assertEqual("ok", value["status"])
        self.assertIsNotNone(value["search"])
        self.assertEqual(["CSV"], value["state"]["formats"]["include"])
        self.assertIsNone(value["state"]["extensions"])
        self.assertEqual([], value["notices"])

    def test_more_suffixes_than_a_filter_holds_get_a_notice(self):
        self.backend.plan = {**PLAN, "kind": "refine", "topic": None}
        value = self.send(
            query="副檔名不要 a、b、c、d、e", state={"topic": "水質"}
        ).json()
        self.assertEqual("ok", value["status"])
        self.assertIsNone(value["state"]["extensions"])
        self.assertIn("未套用的條件", "".join(value["notices"]))

    def test_client_state_extensions_are_still_validated(self):
        response = self.send(
            state={
                "topic": "水質",
                "extensions": format_state(["ABC123"]),
            }
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.backend.calls, [])

    def test_a_requirement_and_an_exclusion_hold_together(self):
        for query, excluded in (
            ("找 2021 年的河川水質資料，格式限 CSV，排除 ZIP", ["ZIP"]),
            ("找 2021 年的河川水質資料，格式限 CSV排除 ZIP", ["ZIP"]),
            ("找 2021 年的河川水質資料，格式限 CSV 排除 ZIP", ["ZIP"]),
            (
                "找 2021 年河川水質，只要 CSV，但不要 ZIP 跟 SHP",
                ["ZIP", "SHP"],
            ),
            ("找 2021 年河川水質，只要 CSV，排除 .zip", []),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {
                    **PLAN,
                    "topic": "河川水質",
                    "roles": {
                        "2021 年": "include",
                        "CSV": "include",
                        **dict.fromkeys(excluded or [".zip"], "exclude"),
                    },
                }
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
                self.backend.plan = {
                    **PLAN,
                    "topic": "river water" if query.isascii() else "河川水質",
                    "roles": {"1": "include"},
                }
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
        state = {"topic": "古河道圖", "formats": format_state(["PDF"])}
        for query, name, start, end in (
            ("改拿 TIF，涵蓋 1960 到 1962 年", "TIFF", "1960", "1962"),
            ("改成 PNG，涵蓋 1981 到 1983 年", "PNG", "1981", "1983"),
        ):
            with self.subTest(query=query):
                word = "TIF" if name == "TIFF" else name
                self.backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {word: "only", "2": "include"},
                }
                self.assert_only_retrieval_conditions(
                    query,
                    state,
                    formats=format_state([name]),
                    time={"start": start + "-01-01", "end": end + "-12-31"},
                )

    def test_naming_an_unavailable_format_searches_with_a_notice(self):
        for query, topic, name in (
            ("請找水文資料，格式要 Parquet", "水文資料", "Parquet"),
            ("請找海浪圖的WEBP格式", "海浪圖", "WEBP"),
            ("找林地樣區影像的壓縮檔", "林地樣區影像", "壓縮檔"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "roles": {"1": "include"},
                }
                reply = self.assert_only_retrieval_conditions(query)
                self.assertIn(
                    f"未套用的條件：{name}。", "".join(reply["notices"])
                )

    def test_supported_file_filter_survives_an_unavailable_format(self):
        self.backend.plan = {
            **PLAN,
            "topic": "河岸植生調查",
            "roles": {"CSV": "include", "WEBP": "include"},
        }
        result = self.assert_only_retrieval_conditions(
            "找河岸植生調查，要有 CSV 及 WEBP",
            formats=format_state(["CSV"]),
        )
        self.assertIn("未套用的條件：WEBP。", "".join(result["notices"]))

    def test_an_unsupported_format_is_no_subject(self):
        for state, status in (
            ({}, "clarification_required"),
            ({"topic": "水文監測"}, "ok"),
        ):
            with self.subTest(state=state):
                kind = "refine" if state else "new_search"
                self.backend.plan = {
                    "kind": kind,
                    "topic": None,
                    "roles": {"WEBP": "include"},
                }
                result = self.send(query="改成 WEBP", state=state).json()
                self.assertEqual(status, result["status"])
                self.assertEqual(
                    state.get("topic", ""), result["state"]["topic"]
                )
                self.assertIn("WEBP", "".join(result["notices"]))
                self.assertIsNone(result["state"]["formats"])

    def test_supported_format_only_browses_by_format(self):
        self.backend.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"1": "include"},
        }
        for query in ("只要 HEIC", "改成 WAV", "Switch to KML."):
            with self.subTest(query=query):
                result = self.send(query=query, state={}).json()
                self.assertEqual("ok", result["status"])
                self.assertEqual("", result["state"]["topic"])
                self.assertIsNotNone(result["search"])
                self.assertEqual([], result["notices"])

    def test_plural_format_in_a_dataset_request_is_grounded(self):
        self.backend.plan = {
            **PLAN,
            "topic": "moth surveys",
            "roles": {"PDFs": "include"},
        }
        self.assert_only_retrieval_conditions(
            "Which PDFs cover moth surveys?", formats=format_state(["PDF"])
        )
