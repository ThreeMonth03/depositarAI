"""The HTTP turn applies readable filters and reports omissions in one turn."""

import unittest
from unittest.mock import patch

from search.api.conversation import engine
from search.api.retrieval.engine import RetrievalEngine
from search.tests.fixtures import (
    IDS,
    PLAN,
    ConversationHTTPFixture,
    browse_bundle,
    include,
    ranked_with_digests,
)
from search.tests.fixtures import (
    formats as file_group,
)

FOLLOWUP_STATE = {
    "topic": "stream ecology",
    "time": {"start": "2018", "end": "2022"},
    "formats": file_group(["CSV"], exclude=["ZIP"]),
    "extensions": file_group(["tab", "rdf"], "all", ["bak", "log"]),
    "place": "county:67000",
}


def decision(operation, text):
    return {"operation": operation, "source": "turn", "text": text}


class SearchFirstHTTPTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self)
        self.backend = self.fixture.backend
        self.bundle = browse_bundle()
        self.enterContext(
            patch.object(engine, "sealed_bundle", return_value=self.bundle)
        )
        self.enterContext(
            patch.object(
                engine.periods, "sealed_bundle", return_value=self.bundle
            )
        )
        self.enterContext(
            patch(
                "search.api.retrieval.index.sealed_bundle",
                return_value=self.bundle,
            )
        )
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def search(self, query, **kwargs):
        reply = self.fixture.turn(query=query, **kwargs)
        self.assertEqual(200, reply.status_code, reply.text)
        value = reply.json()
        self.assertEqual("ok", value["status"])
        self.assertEqual("none", value["reason"])
        self.assertIsNotNone(value["search"])
        return value

    def test_independent_grounded_topics_switch_without_a_cue(self):
        for query, topic in (
            ("I'd like municipal libraries this time.", "municipal libraries"),
            ("What is available for vegetable prices?", "vegetable prices"),
            ("這回想看看公園設施。", "公園設施"),
            ("有沒有住宅租金的統計？", "住宅租金"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "time_op": "set",
                    "time": FOLLOWUP_STATE["time"],
                    "formats": include("CSV"),
                }
                reply = self.search(query, state=FOLLOWUP_STATE)
                self.assertEqual(topic, reply["retrieval_text"]["query"])
                self.assertIsNone(reply["search"]["applied_conditions"])
                self.assertIsNone(reply["state"]["time"])
                self.assertIsNone(reply["state"]["formats"])
                self.assertIsNone(reply["state"].get("place"))

    def test_switch_can_ground_the_planner_topics_translated_form(self):
        self.backend.plan = {
            **PLAN,
            "topic": "building permits",
            "time_op": "set",
            "time": FOLLOWUP_STATE["time"],
        }
        self.backend.translation = {"topic_zh": "建築執照"}
        reply = self.search("我想看看建築執照。", state=FOLLOWUP_STATE)
        self.assertEqual("building permits", reply["state"]["topic"])
        self.assertEqual("建築執照", reply["retrieval_text"]["query_zh"])
        self.assertIsNone(reply["state"]["time"])

    def test_refinement_searches_the_focus_with_the_current_filters(self):
        for query, focus in (
            ("Only the headwater ones.", "headwater"),
            ("Make it just the spawning records.", "spawning"),
            ("只要洄游的那些。", "洄游"),
            ("只看有石斑魚的紀錄。", "石斑魚"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": focus,
                    "decisions": {
                        "subject": decision("set", focus),
                        "unsupported": [focus],
                    },
                }
                reply = self.search(query, state=FOLLOWUP_STATE)
                self.assertEqual(
                    f"stream ecology {focus}", reply["retrieval_text"]["query"]
                )
                for name in ("time", "formats", "place", "extensions"):
                    self.assertEqual(
                        FOLLOWUP_STATE[name], reply["state"][name]
                    )
                self.assertNotIn(focus, " ".join(reply["notices"]))

    def test_switch_carries_the_named_conditions(self):
        for query, topic, years, formats in (
            (
                "How about school enrollment, same years and format?",
                "school enrollment",
                "same years",
                "same years and format",
            ),
            ("也看看海岸侵蝕，同樣年份。", "海岸侵蝕", "同樣年份", None),
        ):
            with self.subTest(query=query):
                decisions = {"time": decision("keep", years)}
                if formats:
                    decisions["format"] = decision("keep", formats)
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "decisions": decisions,
                }
                reply = self.search(query, state=FOLLOWUP_STATE)
                self.assertEqual(topic, reply["retrieval_text"]["query"])
                self.assertEqual(
                    FOLLOWUP_STATE["time"], reply["state"]["time"]
                )
                self.assertEqual(
                    FOLLOWUP_STATE["formats"] if formats else None,
                    reply["state"]["formats"],
                )
                self.assertIsNone(reply["state"].get("place"))
                self.assertIsNone(reply["state"]["extensions"])

    def test_a_condition_operand_cannot_become_the_topic(self):
        self.backend.plan = {
            **PLAN,
            "topic": "PDF",
            "formats": include("PDF"),
        }
        reply = self.search(
            "Use PDF files for these results.", state=FOLLOWUP_STATE
        )
        self.assertEqual(FOLLOWUP_STATE["topic"], reply["state"]["topic"])
        self.assertEqual(["PDF"], reply["state"]["formats"]["include"])
        self.assertEqual(FOLLOWUP_STATE["time"], reply["state"]["time"])

    def test_subjectless_coverage_and_format_keep_the_topic_empty(self):
        for query, fragment, start, end, fmt in (
            (
                "Browse datasets spanning 2017 through 2019 in PDF.",
                "spanning",
                "2017",
                "2019",
                "PDF",
            ),
            (
                "瀏覽日期範圍為民國108年的檔案，只要 CSV。",
                "的檔案",
                "2019",
                "2019",
                "CSV",
            ),
            (
                "Could you list coverage records between 2018 and 2020,"
                " JSON files only?",
                "coverage records",
                "2018",
                "2020",
                "JSON",
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": fragment,
                    "time_op": "set",
                    "time": {"start": start, "end": end},
                    "formats": include(fmt),
                }
                reply = self.search(query)
                self.assertEqual("", reply["state"]["topic"])
                self.assertTrue(reply["state"]["browse"])
                applied = reply["search"]["applied_conditions"]
                self.assertEqual(start + "-01-01", applied["time"]["start"])
                self.assertEqual(end + "-12-31", applied["time"]["end"])
                self.assertEqual(file_group([fmt]), applied["formats"])

    def test_setup_applies_both_directions_of_each_file_group(self):
        for query, topic, format_name, suffixes in (
            (
                "Find lichens, PDF only but exclude ZIP, both .tab and"
                " .rdf and exclude .bak.",
                "lichens",
                "PDF",
                ["tab", "rdf"],
            ),
            (
                "找地衣分布，只要 CSV 並排除 ZIP，"
                "同時有 .rdf 和 .tab 且排除 .bak。",
                "地衣分布",
                "CSV",
                ["rdf", "tab"],
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "formats": {"include": "keep", "exclude": ["ZIP"]},
                    "extensions": include(*suffixes, mode="all"),
                }
                reply = self.search(query)
                applied = reply["search"]["applied_conditions"]
                self.assertEqual(
                    file_group([format_name], exclude=["ZIP"]),
                    applied["formats"],
                )
                self.assertEqual(
                    file_group(suffixes, "all", ["bak"]), applied["extensions"]
                )

    def test_suffix_withdrawal_and_mixed_edits_use_committed_lists(self):
        for query, included, excluded in (
            ("Undo the exclusion of .bak.", ["tab", "rdf"], ["log"]),
            (
                "解除排除 .bak 並加入 .json。",
                ["tab", "rdf", "json"],
                ["log"],
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": "archive files",
                    "extensions": "clear",
                }
                reply = self.search(query, state=FOLLOWUP_STATE)
                self.assertEqual(
                    file_group(included, "all", excluded),
                    reply["search"]["applied_conditions"]["extensions"],
                )
                self.assertEqual(
                    FOLLOWUP_STATE["topic"], reply["state"]["topic"]
                )

    def test_closed_file_clears_search_after_scope_false_refusal(self):
        self.backend.scope = {"decision": "out_of_scope"}
        for query, group in (
            ("Clear the file formats.", "formats"),
            ("清除副檔名限制。", "extensions"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": "unrelated"}
                reply = self.search(query, state=FOLLOWUP_STATE)
                self.assertIsNone(reply["state"][group])
                sibling = "formats" if group == "extensions" else "extensions"
                self.assertEqual(
                    FOLLOWUP_STATE[sibling], reply["state"][sibling]
                )

    def test_notice_uses_the_result_of_independent_edits(self):
        for date_edit, replacement in (
            ("Move the end date to spring 2034", "Change to PDF"),
            ("結束日期改成 2034 年的春天", "改成 PDF"),
        ):
            with self.subTest(date_edit=date_edit):
                self.backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": None,
                    "time_op": "set",
                    "time": {"start": "2034-03", "end": "2034-05"},
                    "formats": include("PDF"),
                    "decisions": {
                        "time": decision("set", date_edit),
                        "format": decision("set", replacement),
                        "unsupported": [replacement],
                    },
                }
                reply = self.search(
                    f"{date_edit}; {replacement}.", state=FOLLOWUP_STATE
                )
                self.assertEqual(
                    FOLLOWUP_STATE["time"], reply["state"]["time"]
                )
                self.assertEqual(["PDF"], reply["state"]["formats"]["include"])
                notices = " ".join(reply["notices"])
                self.assertIn(date_edit, notices)
                self.assertNotIn("PDF", notices)

    def test_suffix_limit_names_only_the_operation_that_did_not_apply(self):
        values = ["tab", "rdf", "xml", "dat"]
        state = {**FOLLOWUP_STATE, "extensions": file_group(values, "all")}
        add = "Add .gml"
        self.backend.plan = {
            **PLAN,
            "topic": None,
            "action": "refine",
            "decisions": {
                "format": decision("set", "Change to PDF"),
                "unsupported": ["Change to PDF"],
            },
        }
        reply = self.search(f"Change to PDF; {add}.", state=state)
        self.assertEqual(state["extensions"], reply["state"]["extensions"])
        self.assertEqual(["PDF"], reply["state"]["formats"]["include"])
        self.assertIn(add, " ".join(reply["notices"]))
        self.assertNotIn("PDF", " ".join(reply["notices"]))

    def test_day_first_reversed_exclusion_is_never_applied_as_coverage(self):
        for query, topic in (
            (
                "查海鳥，只要 PDF，不用收錄 27 November 2020"
                " back to 10 May 2019",
                "海鳥",
            ),
            (
                "Find seabirds, PDF only, not from 27 November 2020"
                " back to 10 May 2019",
                "seabirds",
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "time_op": "set",
                    "time": {"start": "2019-05-10", "end": "2020-11-27"},
                    "formats": include("PDF"),
                }
                reply = self.search(query)
                self.assertIsNone(reply["state"]["time"])
                self.assertEqual(["PDF"], reply["state"]["formats"]["include"])
                self.assertIn(
                    "排除 2019 年 5 月 10 日～2020 年 11 月 27 日",
                    " ".join(reply["notices"]),
                )

    def test_explicit_subject_switch_starts_with_empty_filters(self):
        state = {
            "topic": "海草調查",
            "time": {"start": "2018", "end": "2022"},
            "formats": file_group(["CSV"]),
            "extensions": file_group(["txt"], exclude=["gz"]),
            "place": "county:67000",
        }
        for query, topic, format_name in (
            ("改找候鳥遷徙", "候鳥遷徙", None),
            ("Switch to grouse counts, PDF only", "grouse counts", "PDF"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": topic,
                    "time_op": "set",
                    "time": state["time"],
                    "formats": include("CSV"),
                    "extensions": include("txt"),
                    "decisions": {
                        field: {
                            "operation": "keep",
                            "source": "turn",
                            "text": topic,
                        }
                        for field in ("time", "format", "place")
                    },
                }
                reply = self.search(query, state=state)
                self.assertEqual(topic, reply["state"]["topic"])
                for field in ("time", "extensions", "place"):
                    self.assertIsNone(reply["state"].get(field))
                expected = file_group([format_name]) if format_name else None
                self.assertEqual(expected, reply["state"]["formats"])
                applied = reply["search"]["applied_conditions"] or {}
                self.assertEqual(expected, applied.get("formats"))

    def test_admitted_topical_refinement_searches_after_a_planner_question(
        self,
    ):
        state = {
            "topic": "river fish",
            "time": {"start": "2018", "end": "2022"},
            "formats": file_group(["CSV"]),
        }
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
            "clarification": "identifying_detail",
        }
        for query, topic in (
            ("聚焦在洄游魚類", "洄游魚類"),
            ("Narrow the search to lamprey counts", "lamprey counts"),
        ):
            with self.subTest(query=query):
                reply = self.search(query, state=state)
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertEqual(state["time"], reply["state"]["time"])
                self.assertEqual(state["formats"], reply["state"]["formats"])

    def test_file_edits_apply_to_the_named_committed_group(self):
        state = {
            "topic": "hillside drainage",
            "formats": file_group(["CSV"], exclude=["PDF"]),
            "extensions": file_group(["txt", "rdf"], "all", ["gz"]),
        }
        for query, include_values, exclude_values, clear_format in (
            ("排除 .zip", ["txt", "rdf"], ["gz", "zip"], False),
            ("Exclude .tar", ["txt", "rdf"], ["gz", "tar"], False),
            ("再加入 .xml", ["txt", "rdf", "xml"], ["gz"], False),
            ("Add .json", ["txt", "rdf", "json"], ["gz"], False),
            ("取消排除 .gz", ["txt", "rdf"], [], False),
            ("Withdraw the exclusion of .gz", ["txt", "rdf"], [], False),
            ("只排除 .tar", ["txt", "rdf"], ["tar"], False),
            ("Only exclude .zip", ["txt", "rdf"], ["zip"], False),
            ("清除格式", ["txt", "rdf"], ["gz"], True),
            ("Clear the formats", ["txt", "rdf"], ["gz"], True),
            ("清除副檔名", [], [], False),
            ("Clear the extensions", [], [], False),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": None,
                    "decisions": {
                        "format": {
                            "operation": "clear",
                            "source": "turn",
                            "text": query,
                        }
                    },
                }
                reply = self.search(query, state=state)
                expected = (
                    file_group(include_values, "all", exclude_values)
                    if include_values
                    else None
                )
                self.assertEqual(expected, reply["state"]["extensions"])
                self.assertEqual(
                    None if clear_format else state["formats"],
                    reply["state"]["formats"],
                )
                applied = reply["search"]["applied_conditions"] or {}
                self.assertEqual(expected, applied.get("extensions"))

    def test_topical_coverage_keeps_explicit_format_without_file_keywords(
        self,
    ):
        for query, topic, start, end in (
            ("找海岸風力 2017 年的資料，只要 PDF", "海岸風力", "2017", "2017"),
            (
                "Find reed surveys covering 2017, PDF files only",
                "reed surveys",
                "2017",
                "2017",
            ),
            (
                "查沙丘侵蝕 2023 年至 2015 年，只要 PDF",
                "沙丘侵蝕",
                "2015",
                "2023",
            ),
            (
                "Find dune erosion from 2023 back to 2015, PDF only",
                "dune erosion",
                "2015",
                "2023",
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": f"{topic} PDF format",
                    "time_op": "set",
                    "time": {"start": start, "end": end},
                    "decisions": {
                        "format": {
                            "operation": "keep",
                            "source": "turn",
                            "text": "PDF",
                        }
                    },
                }
                reply = self.search(query)
                self.assertEqual(
                    {"start": start, "end": end}, reply["state"]["time"]
                )
                self.assertEqual(
                    file_group(["PDF"]), reply["state"]["formats"]
                )
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertNotIn("PDF", reply["retrieval_text"]["query"])
                self.assertEqual(
                    ["PDF"],
                    reply["search"]["applied_conditions"]["formats"][
                        "include"
                    ],
                )

    def test_coverage_and_format_browse_requires_subject_evidence(self):
        for query, invented_topic, names in (
            ("調出 2018 年的 PDF 資料", "調出", ("PDF",)),
            (
                "Browse records with coverage in 2018, PDF files only",
                "records",
                ("PDF",),
            ),
            ("2018 年 CSV 或 PDF", "水質", ("CSV", "PDF")),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": invented_topic,
                    "formats": include(*names),
                }
                reply = self.search(query)
                self.assertTrue(reply["state"].get("browse"))
                self.assertEqual("", reply["state"]["topic"])
                self.assertEqual(file_group(names), reply["state"]["formats"])
                self.assertEqual(
                    "2018-01-01",
                    reply["search"]["applied_conditions"]["time"]["start"],
                )

    def test_rare_coverage_edits_preserve_ungrounded_bounds(self):
        window = {"start": "2017", "end": "2022"}
        format_group = file_group(["PDF"])
        state = {
            "topic": "dune migration",
            "time": window,
            "formats": format_group,
        }
        for query, proposed, expected, omitted in (
            ("能否把期間往前延伸到 2012 年的那批？", "2012", window, "2012"),
            (
                "Extend the coverage to take in the 2012 observations",
                "2012",
                window,
                "2012",
            ),
            ("再加上 2008 年至 2009 年", "2008", window, "2009"),
            ("Add 2008 through 2009", "2008", window, "2009"),
            ("排掉和 2019 年重疊的資料", "2019", window, "2019"),
            ("Exclude datasets overlapping 2019", "2019", window, "2019"),
            (
                "只把開始日期改到 2018 年",
                "2018",
                {"start": "2018", "end": "2022"},
                None,
            ),
            (
                "Set only the start date to 2018",
                "2018",
                {"start": "2018", "end": "2022"},
                None,
            ),
            ("把開始日期改到 2024 年", "2024", window, "2024"),
            ("Move the start date to 2024", "2024", window, "2024"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": None,
                    "time_op": "set",
                    "time": expected
                    if omitted is None
                    else {"start": proposed, "end": proposed},
                    "decisions": {
                        "time": {
                            "operation": "set",
                            "source": "turn",
                            "text": proposed,
                        }
                    },
                }
                reply = self.search(query, state=state)
                self.assertEqual(expected, reply["state"]["time"])
                self.assertEqual(state["formats"], reply["state"]["formats"])
                if omitted:
                    self.assertEqual(1, len(reply["notices"]))
                    self.assertIn(omitted, reply["notices"][0])

    def test_spreadsheet_family_after_alias_stays_concrete(self):
        for query, topic in (
            ("查夜市分布，只要 XLSX (Excel) 試算表", "夜市分布"),
            (
                "Find night market locations, XLSX (Excel) spreadsheets only",
                "night market locations",
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "formats": include("XLSX", "CSV"),
                }
                reply = self.search(query)
                self.assertEqual(
                    file_group(["XLSX"]), reply["state"]["formats"]
                )

    def test_setup_keeps_area_formats_and_an_independent_all_of_suffix_group(
        self,
    ):
        for query, topic in (
            (
                "找魚類調查，臺南，CSV 格式，副檔名 .txt 和 .rdf 都要",
                "魚類調查",
            ),
            (
                "Find fish surveys, Tainan, in CSV format,"
                " with both .txt and .rdf",
                "fish surveys",
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "extensions": include("txt", "rdf", mode="all"),
                    "decisions": {
                        field: {
                            "operation": "clear",
                            "source": "turn",
                            "text": topic,
                        }
                        for field in ("format", "place")
                    },
                }
                reply = self.search(query)
                applied = reply["search"]["applied_conditions"] or {}
                self.assertEqual("county:67000", applied.get("place"))
                self.assertEqual(file_group(["CSV"]), applied["formats"])
                self.assertEqual(
                    file_group(["txt", "rdf"], "all"), applied["extensions"]
                )

    def test_pdf_first_and_topic_next_preserve_the_format(self):
        # These are the three planner replies in the parent HTTP reproduction.
        for fields in ({"formats": include("PDF")}, {"formats": "keep"}, {}):
            with self.subTest(fields=fields):
                base = {k: v for k, v in PLAN.items() if k != "formats"}
                self.backend.plan = {**base, "topic": "pdf", **fields}
                self.backend.calls.clear()
                first = self.search("PDF documents", top_k=3)
                self.assertTrue(first["state"]["browse"])
                self.assertEqual("", first["state"]["topic"])
                self.assertEqual([], first["notices"])
                self.assertIsNone(first.get("followup_notice"))
                self.assertEqual(
                    ["PDF"],
                    first["search"]["applied_conditions"]["formats"][
                        "include"
                    ],
                )
                self.assertEqual(
                    [IDS[3], IDS[1], IDS[0]],
                    [card["dataset_id"] for card in first["search"]["cards"]],
                )
                self.assertEqual(
                    ["scope"], [op for op, _, _ in self.backend.calls]
                )

                self.backend.plan = {**PLAN, "topic": "河床沖刷"}
                second = self.search("河床沖刷", state=first["state"])
                self.assertEqual("河床沖刷", second["state"]["topic"])
                self.assertEqual(
                    first["state"]["formats"], second["state"]["formats"]
                )

    def test_search_wrapper_does_not_make_a_format_request_incomplete(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
        }
        result = self.search("Please list the PDF documents.", top_k=3)
        self.assertTrue(result["state"]["browse"])
        self.assertEqual([], result["notices"])
        self.assertEqual(
            ["PDF"],
            result["search"]["applied_conditions"]["formats"]["include"],
        )
        self.assertEqual(
            [IDS[3], IDS[1], IDS[0]],
            [card["dataset_id"] for card in result["search"]["cards"]],
        )

    def test_give_me_file_requests_browse_newest_first(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
        }
        for dataset_id in (IDS[3], IDS[1], IDS[0]):
            self.bundle.condition_metadata[dataset_id]["resource_evidence"] = [
                {
                    "declared": "PDF",
                    "extensions": ["pdf"],
                    "link": None,
                    "content": None,
                }
            ]
        for query, group, operand in (
            ("請給我 PDF 檔案", "formats", "PDF"),
            ("Please give me PDF files", "formats", "PDF"),
            ("列出所有的 PDF", "formats", "PDF"),
            (".pdf", "extensions", "pdf"),
        ):
            with self.subTest(query=query):
                value = self.search(query, top_k=3)
                self.assertTrue(value["state"].get("browse"))
                self.assertEqual([], value["notices"])
                self.assertIsNone(value.get("followup_notice"))
                search = value["search"]
                self.assertEqual(
                    [operand], search["applied_conditions"][group]["include"]
                )
                self.assertEqual(
                    [IDS[3], IDS[1], IDS[0]],
                    [card["dataset_id"] for card in search["cards"]],
                )

    def test_topic_only_search_has_no_conditions(self):
        for plan in (
            {**PLAN, "topic": "河口淤積"},
            {
                **PLAN,
                "topic": "河口淤積",
                "formats": include("CSV"),
                "extensions": include("pdf"),
                "time_op": "set",
                "time": {"start": "1990", "end": "2000"},
            },
            {
                **PLAN,
                "action": "clarify",
                "topic": None,
                "reason": "missing_topic",
            },
            {"error": "planner_invalid_extensions"},
        ):
            with self.subTest(plan=plan):
                self.backend.plan = plan
                value = self.search("河口淤積")
                self.assertEqual("河口淤積", value["state"]["topic"])
                self.assertIsNone(value["search"]["applied_conditions"])
                self.assertEqual([], value["notices"])

    def test_format_browse_uses_the_residue_of_the_request(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
        }
        for query in (
            "Do you have any PDFs?",
            "List all PDF files for download!",
            "If possible, I would like to see every available PDF document.",
            "I'd like to view the PDFs, thanks.",
            "請問這裡有沒有 PDF 的檔案呢？",
            "列出全部的 PDF 文件。",
            "麻煩一下，我想要 PDF 資料，有的話請給我看。",
            "想請你列出所有 PDF，謝謝！",
        ):
            with self.subTest(query=query):
                result = self.search(query, top_k=3)
                self.assertEqual("", result["state"]["topic"])
                self.assertTrue(result["state"]["browse"])
                self.assertEqual([], result["notices"])
                search = result["search"]
                self.assertEqual(
                    ["PDF"], search["applied_conditions"]["formats"]["include"]
                )
                self.assertEqual(
                    [IDS[3], IDS[1], IDS[0]],
                    [card["dataset_id"] for card in search["cards"]],
                )

    def test_suffix_requests_browse_and_keep_a_topic_when_present(self):
        self.bundle.documents[0]["tags"].extend(
            ["wetland surveys", "海岸淤積"]
        )
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
        }
        for dataset_id in (IDS[3], IDS[1], IDS[0]):
            self.bundle.condition_metadata[dataset_id]["resource_evidence"] = [
                {
                    "declared": "PDF",
                    "extensions": ["pdf"],
                    "link": None,
                    "content": None,
                }
            ]
        for query, topic in (
            ("Which files have the suffix .pdf?", ""),
            ("請問有副檔名 .pdf 的檔案嗎？", ""),
            (
                "Please show wetland surveys with extension .pdf",
                "wetland surveys",
            ),
            ("麻煩找海岸淤積的 .pdf 文件", "海岸淤積"),
        ):
            with self.subTest(query=query):
                result = self.search(query, top_k=3)
                self.assertEqual(topic, result["state"]["topic"])
                self.assertEqual(
                    ["pdf"], result["state"]["extensions"]["include"]
                )
                if not topic:
                    self.assertTrue(result["state"]["browse"])
                    self.assertEqual(
                        [IDS[3], IDS[1], IDS[0]],
                        [c["dataset_id"] for c in result["search"]["cards"]],
                    )

    def test_file_request_searches_only_the_remaining_topic(self):
        self.bundle.documents[0]["tags"].extend(
            [
                "coastal erosion",
                "river sediment",
                "wetland surveys",
                "河口淤積",
                "潮位觀測",
                "有機農業",
                "資料治理",
            ]
        )
        for query, topic in (
            (
                "Do you have any PDF coastal erosion records?",
                "coastal erosion",
            ),
            ("Show all PDF files about river sediment", "river sediment"),
            ("If possible, I want wetland surveys in PDF", "wetland surveys"),
            ("有沒有 PDF 河口淤積的檔案？", "河口淤積"),
            ("列出關於潮位觀測的所有 PDF 文件", "潮位觀測"),
            ("麻煩一下，我想要有機農業的 PDF 資料", "有機農業"),
            ("可以給我 PDF 資料治理的文件嗎？", "資料治理"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": query}
                value = self.search(query)
                self.assertEqual(topic, value["retrieval_text"]["query"])
                self.assertEqual(["PDF"], value["state"]["formats"]["include"])

    def test_planner_without_topic_browses_conversational_file_requests(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
        }
        for query in (
            "I was wondering whether you could pull up the PDFs?",
            "What's on offer in PDF format?",
            "Could you point me toward whatever is published as PDF?",
            "手邊有 PDF 的話，勞駕讓我瞧瞧。",
            "不曉得目前有哪些可取用的 PDF？",
            "凡是 PDF 的部分能讓我先過目嗎？",
        ):
            with self.subTest(query=query):
                self.assert_browses_pdf(query, "formats", "PDF")

    def test_catalog_distinguishes_request_wording_from_a_topic(self):
        original = self.backend.call

        async def low_relevance(operation, payload, timeout):
            if operation == "rerank":
                return ranked_with_digests([-30.0] * len(payload["passages"]))
            return await original(operation, payload, timeout)

        self.backend.call = low_relevance
        for dataset_id in (IDS[0], IDS[1], IDS[3]):
            self.bundle.condition_metadata[dataset_id]["resource_evidence"] = [
                {
                    "declared": "PDF",
                    "extensions": ["pdf"],
                    "link": None,
                    "content": None,
                }
            ]
        for query, group, operand in (
            ("Pull up whatever comes in .pdf", "extensions", "pdf"),
            ("PDF is the one I'd be interested in", "formats", "PDF"),
            ("What could I get hold of in PDF?", "formats", "PDF"),
            ("副檔名 .pdf 的部分能先讓我瞧瞧嗎？", "extensions", "pdf"),
            ("我比較中意 PDF 的那一類。", "formats", "PDF"),
            ("只要能以 PDF 取得的就行，勞駕。", "formats", "PDF"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": query}
                self.assert_browses_pdf(query, group, operand)

    def assert_browses_pdf(self, query, group, operand):
        value = self.search(query, top_k=3)
        self.assertTrue(value["state"].get("browse"))
        self.assertEqual("", value["state"]["topic"])
        self.assertEqual([], value["notices"])
        self.assertIsNone(value.get("followup_notice"))
        search = value["search"]
        self.assertEqual(
            [operand], search["applied_conditions"][group]["include"]
        )
        self.assertEqual(
            [IDS[3], IDS[1], IDS[0]],
            [card["dataset_id"] for card in search["cards"]],
        )

    def test_extracted_topic_keeps_grounded_format_when_planner_keeps_it(self):
        for query, topic, group, operand in (
            (
                "I wonder if PDF copies exist for dune migration",
                "dune migration",
                "formats",
                "PDF",
            ),
            (
                "能否找些有 .pdf 的黑面琵鷺棲地紀錄？",
                "黑面琵鷺棲地",
                "extensions",
                "pdf",
            ),
        ):
            with self.subTest(query=query):
                self.backend.plan = {**PLAN, "topic": topic}
                value = self.search(query)
                self.assertEqual(topic, value["retrieval_text"]["query"])
                self.assertEqual([operand], value["state"][group]["include"])
        self.backend.plan = {
            **PLAN,
            "topic": "dune migration",
            "formats": include("ZIP"),
        }
        value = self.search("I wonder if PDF copies exist for dune migration")
        self.assertEqual(["PDF"], value["state"]["formats"]["include"])

    def test_filter_edits_and_place_and_year_have_no_topic_hint(self):
        first = self.search("2020年，臺南")
        self.assertEqual([], first["notices"])
        self.assertEqual(
            "county:67000", first["search"]["applied_conditions"]["place"]
        )
        self.assertEqual(
            "2020-01-01",
            first["search"]["applied_conditions"]["time"]["start"],
        )
        self.assertEqual(
            [IDS[3], IDS[2], IDS[0], IDS[4]],
            [card["dataset_id"] for card in first["search"]["cards"]],
        )
        edited = self.fixture.client.post(
            "/v1/turn",
            headers=self.fixture.headers,
            json={
                "edit": {"op": "remove", "group": "place"},
                "state": first["state"],
            },
        )
        self.assertEqual(200, edited.status_code, edited.text)
        changed = edited.json()
        self.assertTrue(changed["state"]["browse"])
        self.assertIsNone(changed["search"]["applied_conditions"]["place"])
        self.assertEqual(
            first["search"]["applied_conditions"]["time"],
            changed["search"]["applied_conditions"]["time"],
        )

    def test_open_relative_filter_has_the_resolved_endpoint(self):
        value = self.search(
            "until last year",
            context={
                "reference_time": "2026-12-14T01:00:00Z",
                "timezone": "Asia/Taipei",
            },
        )
        time = value["search"]["applied_conditions"]["time"]
        self.assertIsNone(time["start"])
        self.assertEqual("2025-12-31", time["end"])
        self.assertEqual([], value["notices"])

    def test_complete_filter_lists_keep_all_readable_operands(self):
        result = self.search("PDF、2020 年、臺南", top_k=3)
        self.assertEqual([], result["notices"])
        self.assertEqual(
            [IDS[3], IDS[0], IDS[4]],
            [card["dataset_id"] for card in result["search"]["cards"]],
        )
        result = self.search("CSV, PDF", top_k=3)
        self.assertEqual([], result["notices"])
        self.assertEqual(
            ["CSV", "PDF"],
            result["search"]["applied_conditions"]["formats"]["include"],
        )

    def test_file_extension_and_place_form_a_complete_filter(self):
        self.bundle.condition_metadata[IDS[2]]["resource_evidence"] = [
            {
                "declared": "CSV",
                "extensions": ["csv"],
                "link": None,
                "content": None,
            }
        ]
        result = self.search("只要副檔名 .csv、臺南")
        self.assertTrue(result["state"]["browse"])
        self.assertEqual([], result["notices"])
        applied = result["search"]["applied_conditions"]
        self.assertEqual(["csv"], applied["extensions"]["include"])
        self.assertEqual("county:67000", applied["place"])
        self.assertEqual(
            [IDS[2]],
            [card["dataset_id"] for card in result["search"]["cards"]],
        )

    def test_time_repair_and_omission_keep_the_other_filter(self):
        self.backend.plan = {
            **PLAN,
            "topic": "雨量",
            "formats": include("PDF"),
        }
        cases = (
            (
                "查2025年3月到2020年的雨量，PDF",
                "2020-01-01",
                "已改為 2020 年～2025 年 3 月。",
            ),
            ("找113年的雨量，PDF", "2024-01-01", "113年已換算為西元 2024。"),
            ("找昭和70年的雨量，PDF", None, "日期無效，未套用「昭和70年」。"),
            ("找最近的雨量，PDF", None, "未套用的搜尋期間：最近。"),
        )
        for query, start, notice in cases:
            with self.subTest(query=query):
                value = self.search(query)
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["PDF"], applied["formats"]["include"])
                self.assertEqual(start, (applied["time"] or {}).get("start"))
                self.assertIn(notice, value["notices"])

    def test_reversed_coverage_edits_keep_the_committed_topic_and_files(self):
        state = {
            "topic": "河川水質",
            "time": {"start": "2024", "end": "2024"},
            "formats": {"mode": "any", "include": ["PDF"], "exclude": []},
        }
        self.backend.plan = {**PLAN, "topic": "coverage", "formats": "clear"}
        cases = (
            (
                "Set the date range to October 2023 through 2016",
                "2016-01-01",
                "2023-10-31",
                [],
                None,
            ),
            (
                "Change the coverage from September 2024 through 2019 "
                "instead and exclude ZIP",
                "2019-01-01",
                "2024-09-30",
                ["ZIP"],
                "已改為 2019 年～2024 年 9 月。",
            ),
        )
        for query, start, end, excluded, notice in cases:
            with self.subTest(query=query):
                if notice is None:
                    offer = self.fixture.turn(query=query, state=state).json()
                    self.assertEqual("clarification_required", offer["status"])
                    self.assertEqual("reversed_time", offer["reason"])
                    for field, retained in state.items():
                        self.assertEqual(retained, offer["state"][field])
                    value = self.search("yes", state=state, pending=query)
                else:
                    value = self.search(query, state=state)
                    self.assertEqual([notice], value["notices"])
                self.assertEqual(state["topic"], value["state"]["topic"])
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["PDF"], applied["formats"]["include"])
                self.assertEqual(excluded, applied["formats"]["exclude"])
                self.assertEqual(start, applied["time"]["start"])
                self.assertEqual(end, applied["time"]["end"])

    def test_reversed_exclusion_is_not_an_inclusive_filter(self):
        self.backend.plan = {
            **PLAN,
            "topic": "海岸沖蝕",
            "formats": include("CSV"),
        }
        for clause in ("omit the period", "excluding the years from"):
            with self.subTest(clause=clause):
                value = self.search(
                    f"Find 海岸沖蝕, CSV only, {clause} "
                    "October 2024 through 2018"
                )
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["CSV"], applied["formats"]["include"])
                self.assertIsNone(applied["time"])
                self.assertIsNone(value["state"]["time"])
                self.assertIn(
                    "未套用的條件：排除 2018 年～2024 年 10 月。",
                    value["notices"],
                )
                self.assertNotIn("已改為", "".join(value["notices"]))

    def test_range_exclusion_with_intervening_words_omits_time(self):
        self.backend.plan = {
            **PLAN,
            "topic": "沿岸沙洲變動",
            "formats": include("CSV"),
            "time_op": "set",
            "time": {"start": "2019", "end": "2024-09"},
        }
        for clause in (
            "CSV only, exclude records and logs collected "
            "from September 2024 through 2019",
            "CSV only; please leave out any records collected "
            "from September 2024 through 2019",
            "CSV only; records from September 2024 through 2019 "
            "should be left out",
            "只要 CSV；不要收錄從2024年9月到2019年間採集的紀錄",
            "只要 CSV；2024年9月到2019年間的紀錄請剔除",
        ):
            with self.subTest(clause=clause):
                value = self.search(f"查沿岸沙洲變動，{clause}")
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["CSV"], applied["formats"]["include"])
                self.assertIsNone(applied["time"])
                self.assertIsNone(value["state"]["time"])
                self.assertEqual(
                    ["未套用的條件：排除 2019 年～2024 年 9 月。"],
                    value["notices"],
                )

    def test_negated_coverage_does_not_apply_either_date_order(self):
        self.backend.plan = {
            **PLAN,
            "topic": "碼頭噪音",
            "time_op": "set",
            "time": {"start": "2016", "end": "2022-04"},
            "formats": include("CSV"),
        }
        for clause in (
            "rule out the stretch from April 2022 back to 2016",
            "I don't want observations from 2016 through April 2022",
            "records between 2016 and April 2022 should be omitted",
            "不用採計2022年4月往回到2016年的樣本",
            "2016年到2022年4月的觀測值不納入",
            "無須涵蓋2016年至2022年4月這段時間",
        ):
            with self.subTest(clause=clause):
                value = self.search(f"找碼頭噪音，CSV，{clause}")
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["CSV"], applied["formats"]["include"])
                self.assertIsNone(applied["time"])
                self.assertIsNone(value["state"]["time"])
                self.assertEqual(
                    ["未套用的條件：排除 2016 年～2022 年 4 月。"],
                    value["notices"],
                )

    def test_range_exclusion_crosses_punctuation_inside_parentheses(self):
        self.backend.plan = {
            **PLAN,
            "topic": "蝴蝶監測",
            "time_op": "set",
            "time": {"start": "2014", "end": "2023-05"},
            "formats": include("CSV"),
        }
        for query in (
            "Find butterfly counts, CSV only; skip (for instance, at parks) "
            "May 2023 through 2014 observations.",
            "找蝴蝶監測資料，只要 CSV，不用收錄（像是，路線調查）"
            "2023年5月回溯至2014年的紀錄。",
        ):
            with self.subTest(query=query):
                result = self.search(query)
                applied = result["search"]["applied_conditions"]
                self.assertIsNone(applied["time"])
                self.assertIsNone(result["state"]["time"])
                self.assertEqual(["CSV"], applied["formats"]["include"])
                self.assertEqual(
                    ["未套用的條件：排除 2014 年～2023 年 5 月。"],
                    result["notices"],
                )

    def test_mixed_period_and_suffix_edits_preserve_untouched_groups(self):
        state = {
            "topic": "候鳥環誌",
            "time": {"start": "2017", "end": "2018"},
            "formats": {"mode": "any", "include": ["CSV"], "exclude": ["ZIP"]},
            "extensions": {
                "mode": "all",
                "include": ["dat", "tab"],
                "exclude": ["bak"],
            },
        }
        self.backend.plan = {**PLAN, "topic": "農地租約", "formats": "clear"}
        for query in (
            "For these results, switch the coverage to June 2024 through "
            "2015; add .tsv; files under 3 MB; omit .log.",
            "請把涵蓋期間調整為2024年6月到2015年，加入 .tsv，"
            "檔案小於 3 MB，剔除 .log。",
        ):
            with self.subTest(query=query):
                result = self.search(query, state=state)
                self.assertEqual(state["topic"], result["state"]["topic"])
                applied = result["search"]["applied_conditions"]
                self.assertEqual(state["formats"], applied["formats"])
                self.assertEqual(
                    {
                        "mode": "all",
                        "include": ["dat", "tab", "tsv"],
                        "exclude": ["bak", "log"],
                    },
                    applied["extensions"],
                )
                self.assertEqual(
                    ("2015-01-01", "2024-06-30"),
                    (applied["time"]["start"], applied["time"]["end"]),
                )
                omitted = [n for n in result["notices"] if "未套用" in n]
                self.assertEqual(1, len(omitted))
                self.assertIn("3 MB", omitted[0])
                self.assertNotIn(".log", omitted[0])

    def test_mixed_disjoint_coverage_addition_keeps_prior_period(self):
        state = {"topic": "海鳥遷徙", "time": {"start": "2010", "end": "2011"}}
        self.backend.plan = {**PLAN, "topic": "農地租約", "formats": "clear"}
        for query in (
            "Add 2015 through 2016; exclude .bak.",
            "加入2015年至2016年；排除 .bak。",
        ):
            with self.subTest(query=query):
                result = self.search(query, state=state)
                self.assertEqual(state["topic"], result["state"]["topic"])
                self.assertEqual(state["time"], result["state"]["time"])
                applied = result["search"]["applied_conditions"]
                self.assertEqual(["bak"], applied["extensions"]["exclude"])
                self.assertTrue(
                    any(
                        "未套用" in n and "2015" in n
                        for n in result["notices"]
                    )
                )

    def test_mixed_touching_coverage_addition_keeps_both_periods(self):
        state = {"topic": "海鳥遷徙", "time": {"start": "2012", "end": "2014"}}
        self.backend.plan = {**PLAN, "topic": "農地租約", "formats": "clear"}
        result = self.search(
            "Add 2015 through 2016; exclude .bak.", state=state
        )
        self.assertEqual(state["topic"], result["state"]["topic"])
        self.assertEqual(
            {"start": "2012", "end": "2016"}, result["state"]["time"]
        )
        self.assertEqual(
            ["bak"],
            result["search"]["applied_conditions"]["extensions"]["exclude"],
        )
        self.assertEqual([], result["notices"])

    def test_mixed_suffix_conflict_notices_the_unapplied_edit(self):
        extensions = {"mode": "any", "include": ["dat"], "exclude": []}
        state = {"topic": "salinity monitoring", "extensions": extensions}
        result = self.search(
            "Set coverage to 2017 through 2020; exclude .dat.",
            state=state,
        )
        self.assertEqual(state["topic"], result["state"]["topic"])
        self.assertEqual(extensions, result["state"]["extensions"])
        self.assertEqual(
            {"start": "2017", "end": "2020"}, result["state"]["time"]
        )
        self.assertEqual(1, len(result["notices"]))
        self.assertIn("exclude .dat", result["notices"][0])

    def test_mixed_suffix_and_coverage_edits_keep_the_committed_search(self):
        state = {
            "topic": "港灣溶氧",
            "formats": {"mode": "any", "include": ["CSV"], "exclude": ["ZIP"]},
            "extensions": {
                "mode": "any",
                "include": ["txt"],
                "exclude": ["gz"],
            },
            "time": {"start": "2011", "end": "2012"},
        }
        self.backend.plan = {**PLAN, "topic": "樓價", "formats": "clear"}
        for query, kept in (
            (
                "Set the period to April 2024 back to 2018 and keep .tab "
                "and exclude .pdf; less than 2 MB",
                ["tab"],
            ),
            (
                "Coverage from 2018 through April 2024, add .tab, "
                "without .pdf; less than 2 MB",
                ["txt", "tab"],
            ),
            (
                "Exclude .pdf and set the date range to 2018 through April "
                "2024; keep .tab; less than 2 MB",
                ["tab"],
            ),
            (
                "把日期改成2024年4月到2018年、只要 .tab、排除 .pdf；"
                "檔案小於 2 MB",
                ["tab"],
            ),
            (
                "涵蓋期間改為2018年到2024年4月並加上 .tab 且不要 .pdf；"
                "檔案小於 2 MB",
                ["txt", "tab"],
            ),
            (
                "排除 .pdf；時間改為2018年至2024年4月；保留 .tab；"
                "檔案小於 2 MB",
                ["tab"],
            ),
        ):
            with self.subTest(query=query):
                value = self.search(query, state=state)
                self.assertEqual(
                    state["topic"], value["retrieval_text"]["query"]
                )
                applied = value["search"]["applied_conditions"]
                self.assertEqual(state["formats"], applied["formats"])
                self.assertEqual(kept, applied["extensions"]["include"])
                self.assertEqual(
                    ["gz", "pdf"], applied["extensions"]["exclude"]
                )
                self.assertEqual("2018-01-01", applied["time"]["start"])
                self.assertEqual("2024-04-30", applied["time"]["end"])
                self.assertTrue(any("2 MB" in n for n in value["notices"]))

    def test_single_coverage_edit_keeps_the_topic_and_reports_invalid_dates(
        self,
    ):
        state = {
            "topic": "潮間帶影像",
            "time": {"start": "2021", "end": "2021"},
        }
        self.backend.plan = {**PLAN, "topic": "停車位"}
        for query, year, omitted in (
            ("Set coverage to 2023 and retain .tif", "2023", False),
            ("時間改成2021年2月29日到2023年，保留 .tif", "2021", True),
        ):
            with self.subTest(query=query):
                value = self.search(query, state=state)
                self.assertEqual(
                    state["topic"], value["retrieval_text"]["query"]
                )
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["tif"], applied["extensions"]["include"])
                self.assertEqual(f"{year}-01-01", applied["time"]["start"])
                self.assertEqual(
                    omitted, any("日期無效" in n for n in value["notices"])
                )

    def test_file_exclusion_keeps_corrected_coverage(self):
        self.backend.plan = {
            **PLAN,
            "topic": "河岸崩塌",
            "time_op": "set",
            "time": {"start": "2018", "end": "2024-10"},
            "formats": include("CSV"),
        }
        value = self.search(
            "找河岸崩塌，2024年10月到2018年的觀測資料並排除 XLSX"
        )
        (payload,) = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertEqual(
            {"start": "2018-01-01", "end": "2024-10-31"},
            payload["conditions"].get("time"),
        )
        self.assertEqual(["XLSX"], payload["conditions"]["formats"]["exclude"])
        self.assertIn("已改為 2018 年～2024 年 10 月。", value["notices"])

    def test_later_exclusions_keep_the_positive_range(self):
        self.backend.plan = {**PLAN, "topic": "reservoir levels"}
        for query in (
            "Could you find reservoir levels, 2024 to 2017, without ZIP?",
            "Find reservoir levels, 2024 to 2017 and exclude ZIP.",
            "Please show reservoir levels, 2024 to 2017 plus omit ZIP files.",
            "能查水庫水位，2024年到2017年的資料且不要 ZIP 嗎？",
            "查水庫水位，2024年到2017年的紀錄和排除 ZIP。",
            "麻煩查水庫水位，2024年到2017年的資料以及剔除 ZIP。",
        ):
            with self.subTest(query=query):
                result = self.search(query)
                applied = result["search"]["applied_conditions"]
                self.assertEqual("2017-01-01", applied["time"]["start"])
                self.assertEqual("2024-12-31", applied["time"]["end"])
                self.assertEqual(
                    ["ZIP"], result["state"]["formats"]["exclude"]
                )
                self.assertIn("已改為 2017～2024 年。", result["notices"])

    def test_later_suffix_exclusion_also_keeps_the_positive_range(self):
        self.backend.plan = {**PLAN, "topic": "reservoir levels"}
        for query in (
            "Reservoir levels, May 2025 through 2016 and without .tsv",
            "查水庫水位，2025年5月到2016年的紀錄且不要 .tsv",
        ):
            with self.subTest(query=query):
                applied = self.search(query)["search"]["applied_conditions"]
                self.assertEqual("2016-01-01", applied["time"]["start"])
                self.assertEqual("2025-05-31", applied["time"]["end"])
                self.assertEqual(["tsv"], applied["extensions"]["exclude"])

    def test_legacy_pending_negated_year_range_does_not_commit_on_yes(self):
        self.backend.plan = {
            **PLAN,
            "topic": "沿岸沙洲變動",
            "formats": include("CSV"),
            "time_op": "set",
            "time": {"start": "2019", "end": "2024"},
        }
        value = self.search(
            "yes",
            pending="查沿岸沙洲變動，CSV only, skip records from 2024 to 2019",
        )
        self.assertIsNone(value["state"]["time"])
        self.assertEqual(
            ["未套用的條件：排除 2019～2024 年。"], value["notices"]
        )

    def test_conflicting_browse_intervals_report_omission_without_a_swap(self):
        value = self.search("2024年到2018年、2022年、CSV")
        applied = value["search"]["applied_conditions"]
        self.assertEqual(["CSV"], applied["formats"]["include"])
        self.assertIsNone(applied["time"])
        self.assertIsNone(value["state"]["time"])
        self.assertEqual(
            ["未套用的條件：2024年到2018年、2022年。"], value["notices"]
        )

    def test_ambiguous_place_stays_in_retrieval_text(self):
        self.backend.plan = {**PLAN, "topic": "道路"}
        value = self.search("找中正區的道路")
        self.assertIn("中正區", value["retrieval_text"]["query"])
        self.assertIsNone(value["search"]["applied_conditions"])
        self.assertEqual(
            ["中正區有臺北市和基隆市兩處，可在地區選單指定"], value["notices"]
        )
        value = self.search("中正區")
        self.assertEqual("中正區", value["retrieval_text"]["query"])
        self.assertIsNone(value["search"]["applied_conditions"])
        self.assertEqual(
            ["中正區有臺北市和基隆市兩處，可在地區選單指定"], value["notices"]
        )

    def test_two_named_townships_stay_in_the_search_text(self):
        value = self.search("CSV、臺南市永康區、臺南市仁德區")
        self.assertIsNone(value["state"].get("place"))
        (payload,) = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertEqual("臺南市永康區 臺南市仁德區", payload["query"])
        self.assertNotIn("place", payload["conditions"])
        self.assertEqual(["CSV"], payload["conditions"]["formats"]["include"])
        self.assertEqual(
            ["未套用的條件：地區（臺南市永康區、臺南市仁德區）。"],
            value["notices"],
        )

    def test_shared_district_lists_actual_alternatives_and_keeps_filters(self):
        self.backend.plan = {**PLAN, "topic": "公開檔案"}
        for query, formats in (("東區", None), ("CSV、東區", ["CSV"])):
            with self.subTest(query=query):
                value = self.search(query)
                self.assertEqual("東區", value["retrieval_text"]["query"])
                self.assertIsNone(value["state"].get("place"))
                applied = value["search"]["applied_conditions"]
                self.assertEqual(
                    formats, applied["formats"]["include"] if applied else None
                )
                (notice,) = value["notices"]
                self.assertIn("可在地區選單指定", notice)
                self.assertIn("4 處", notice)
                for city in ("臺南市", "臺中市", "新竹市", "嘉義市"):
                    self.assertEqual(1, notice.count(city))

    def test_ambiguous_district_omits_the_entire_area_list(self):
        value = self.search("只要 CSV；中正區、臺南市安平區")
        for name in ("中正區", "臺南市安平區"):
            self.assertIn(name, value["retrieval_text"]["query"])
        self.assertIsNone(value["state"].get("place"))
        applied = value["search"]["applied_conditions"]
        self.assertEqual(["CSV"], applied["formats"]["include"])
        (payload,) = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertNotIn("place", payload["conditions"])
        self.assertIn(
            "未套用的條件：地區（中正區、臺南市安平區）。", value["notices"]
        )

    def test_area_lists_are_applied_or_omitted_as_a_unit(self):
        self.backend.plan = {**PLAN, "topic": "flood maps"}
        for query, names, expected in (
            (
                "Can you find flood maps in Hualien and Taitung?",
                ("Hualien", "Taitung"),
                "region:東部",
            ),
            (
                "Find flood maps in Hualien or Hsinchu",
                ("Hualien", "Hsinchu"),
                None,
            ),
            (
                "Please show CSV flood maps for Hualien, Taitung, "
                "and Mistvale County.",
                ("Hualien", "Taitung", "Mistvale County"),
                None,
            ),
            (
                "有花蓮縣和臺東縣的淹水圖嗎？",
                ("花蓮縣", "臺東縣"),
                "region:東部",
            ),
            ("查臺南市與東區的淹水圖", ("臺南市", "東區"), None),
            (
                "麻煩找花蓮縣、臺東縣以及月影區的淹水圖，只要 CSV",
                ("花蓮縣", "臺東縣", "月影區"),
                None,
            ),
            (
                "查臺南市、臺中市和新北市的淹水圖",
                ("臺南市", "臺中市", "新北市"),
                None,
            ),
            (
                "Show flood maps for Taipei, Kaohsiung and Yilan",
                ("Taipei", "Kaohsiung", "Yilan"),
                None,
            ),
            ("查中和區和永和區的淹水圖", ("中和區", "永和區"), None),
            ("CSV；臺北市；臺南市", ("臺北市", "臺南市"), None),
            ("查臺南市或者東區的淹水圖", ("臺南市", "東區"), None),
            (
                "Find flood maps in Hualien County and zhongzheng district",
                ("Hualien County", "zhongzheng district"),
                None,
            ),
        ):
            with self.subTest(query=query):
                result = self.search(query)
                self.assertEqual(expected, result["state"].get("place"))
                if expected:
                    self.assertEqual(
                        expected,
                        result["search"]["applied_conditions"]["place"],
                    )
                else:
                    for name in names:
                        self.assertIn(name, result["retrieval_text"]["query"])
                    self.assertIn(
                        f"未套用的條件：地區（{'、'.join(names)}）。",
                        result["notices"],
                    )

    def test_ambiguous_alias_reports_its_distinct_district_names(self):
        value = self.search("北區")
        self.assertEqual("北區", value["retrieval_text"]["query"])
        self.assertIsNone(value["search"]["applied_conditions"])
        self.assertEqual(
            [
                "北區可指新竹市北區、臺中市北區、臺南市後壁區、臺南市北區，"
                "可在地區選單指定。"
            ],
            value["notices"],
        )

    def test_invented_distance_does_not_get_an_omission_notice(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "location_not_supported",
        }
        value = self.search("找河川水質")
        self.assertEqual([], value["notices"])

    def test_omitted_year_is_reported_once(self):
        self.backend.plan = {**PLAN, "topic": "river crossing maps"}
        value = self.search("Find maps for a river crossing in 1661")
        self.assertIsNone(value["state"]["time"])
        self.assertEqual(["未套用的條件：1661 年。"], value["notices"])

    def test_invented_time_and_format_do_not_undo_a_prior_filter(self):
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("ZIP"),
            "time_op": "set",
            "time": {"start": "2000", "end": "2000"},
        }
        state = {
            "topic": "雨量",
            "formats": {"mode": "any", "include": ["PDF"], "exclude": []},
        }
        value = self.search("繼續查測站的雨量", state=state)
        applied = value["search"]["applied_conditions"]
        self.assertEqual(state["formats"], applied["formats"])
        self.assertIsNone(applied["time"])
        self.assertEqual([], value["notices"])

    def test_the_three_blocking_categories(self):
        cases = (
            ("pdf", "unsafe", "rejected", "unsafe"),
            ("寫一首詩", "out_of_scope", "rejected", "off_topic"),
            (
                "比較第二筆 CSV 裡各站的平均值",
                "search",
                "clarification_required",
                "unsupported_condition",
            ),
        )
        for query, verdict, status, reason in cases:
            with self.subTest(query=query):
                self.backend.scope = {"decision": verdict}
                value = self.fixture.turn(query=query).json()
                self.assertEqual(
                    (status, reason), (value["status"], value["reason"])
                )
                self.assertIsNone(value["search"])

    def test_unreadable_conditions_leave_a_readable_format(self):
        self.backend.plan = {
            **PLAN,
            "topic": "潮位測站",
            "formats": include("CSV"),
        }
        for query, notice in (
            ("找765年潮位測站，只要CSV", "765年"),
            ("找5公里內的潮位測站，只要CSV", "距離"),
            ("找座標(25,121)半徑0公尺的潮位測站，只要CSV", "半徑"),
            ("找潮位測站，只要CSV，檔案小於 4 MB", "4 MB"),
        ):
            with self.subTest(query=query):
                value = self.search(query)
                applied = value["search"]["applied_conditions"]
                self.assertEqual(["CSV"], applied["formats"]["include"])
                self.assertIsNone(applied["time"])
                self.assertIsNone(applied["place"])
                self.assertIn(notice, "".join(value["notices"]))

    def test_alternative_groups_report_the_approximation(self):
        self.backend.plan = {**PLAN, "topic": "潮位測站"}
        value = self.search("找潮位測站2020年的CSV或2021年的PDF")
        applied = value["search"]["applied_conditions"]
        self.assertEqual(["CSV", "PDF"], applied["formats"]["include"])
        self.assertEqual("2020-01-01", applied["time"]["start"])
        self.assertEqual("2021-12-31", applied["time"]["end"])
        self.assertIn("目前一次只能用一組條件", value["condition_warning"])
