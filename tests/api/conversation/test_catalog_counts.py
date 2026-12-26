"""Exercise catalog questions through the same planner and turn as search."""

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.index import code_area_members
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import ConversationFixture, browse_bundle

BROWSE = "depositarai.api.conversation.execute.periods"


async def in_memory(function, *args, **kwargs):
    """Run fixture reads inline, without an executor or a socket."""
    return function(*args, **kwargs)


class CatalogQuestions(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.backend = ConversationFixture()
        settings = Settings(
            "a" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
        )
        self.engine = ConversationEngine(settings, self.backend)
        self.bundle = browse_bundle()
        self.rows = list(self.bundle.condition_metadata.values())
        self.engine.search.facets.metadata = self.bundle.condition_metadata

        def members(settings, place):
            return code_area_members(self.bundle.condition_metadata, place)

        self.enterContext(patch(f"{BROWSE}.area_members", members))
        self.enterContext(
            patch(f"{BROWSE}.sealed_bundle", return_value=self.bundle)
        )

    def run_turn(self, **fields):
        return asyncio.run(self.engine.turn(TurnRequest(**fields), "test"))

    def ask(self, query, kind="count", topic=None, **fields):
        self.backend.plan = {"kind": kind, "topic": topic}
        self.backend.calls.clear()
        reply = self.run_turn(query=query, top_k=1, **fields)
        self.assertEqual(reply.reason, "catalog_count")
        self.assertIsNone(reply.plan)
        self.assertIsNone(reply.search)
        self.assertEqual(
            [op for op, *_ in self.backend.calls],
            ["scope", "conversation_plan"],
        )
        return reply

    def test_count_is_a_text_reply_without_a_summary_offer(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        query = "How many datasets are there?"
        result = self.ask(query)
        session = Session(expires=1)
        _settle(session, result, TurnRequest(query=query))
        self.assertEqual(session.state, SearchState())
        self.assertIsNone(session.overview)
        self.assertTrue(_project_result(session, result)["catalog_count"])
        self.assertFalse(session.can_overview(session.version))

    def test_page_language_wins_over_the_question(self):
        self.assertIn(
            "The catalog has 5 datasets.",
            self.ask("有幾筆資料集？", locale="en").message,
        )
        self.assertIn(
            "目錄共有 5 筆資料集。",
            self.ask("How many datasets?", locale="zh-TW").message,
        )

    def test_failed_area_lookup_never_counts_the_whole_catalog(self):
        with patch(f"{BROWSE}.area_members", side_effect=ValueError):
            self.backend.plan = {"kind": "count"}
            reply = self.run_turn(query="台南有幾筆資料集？")
        self.assertEqual("unavailable", reply.status)
        self.assertIsNone(reply.search)

    def test_topic_does_not_drop_the_county_filter(self):
        for doc in self.bundle.documents:
            doc["title"] = "水質"
        reply = self.ask("台南有幾筆水質資料集？", topic="水質")
        self.assertIn("有 4 筆資料集符合：標題或描述", reply.message)
        self.backend.plan = {"kind": "new_search"}
        browse = self.run_turn(query="找台南的資料")
        self.assertEqual(4, browse.search.condition_counts.match)

    def test_counts_before_page_limit_and_separates_unknowns(self):
        self.rows[1]["resource_declared_formats"] = [""]
        reply = self.ask("How many datasets have a CSV file?")
        self.assertIn("CSV", reply.message)
        self.assertIn("1 dataset matches: format CSV.", reply.message)
        self.assertIn("1 more can’t be checked", reply.message)
        self.assertEqual(reply.state, SearchState())

    def test_place_uses_membership_and_skips_withdrawals(self):
        self.rows[-1].pop("extent")
        removed = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            return_value=SimpleNamespace(ids={removed}),
        ):
            reply = self.ask("台南有幾筆資料集？")
        self.assertIn("台南", reply.message)
        self.assertIn("有 2 筆資料集符合", reply.message)
        self.assertIn("另有 1 筆的資訊不足", reply.message)

    def test_publisher_ties_use_only_literal_title_or_notes(self):
        for doc in self.bundle.documents:
            doc.update(title="river", notes="", content="water")
        self.bundle.documents[0]["title"] = "Water and soil"
        self.bundle.documents[1]["notes"] = "water"
        self.bundle.documents[2]["notes"] = "water"
        self.rows[0]["publisher"] = ["B", "B"]
        self.rows[1]["publisher"] = ["A"]
        self.rows[3]["publisher"] = ["C"]
        reply = self.ask(
            "Which publisher has the most datasets about water?",
            "top_publisher",
            "water",
        )
        self.assertIn("title or description contains “water”", reply.message)
        self.assertIn("3 datasets match", reply.message)
        self.assertIn("A, B (1 each)", reply.message)
        self.assertIn("1 names no publisher.", reply.message)

    def test_coverage_intervals_keep_gaps_and_ignore_file_years(self):
        for doc in self.bundle.documents:
            doc["title"] = "空氣品質"
        self.rows[0]["temporal"] = {"start": "2016", "end": "2018"}
        self.rows[1]["temporal"] = {"start": "2017", "end": "2019"}
        self.rows[2]["temporal"] = {"start": None, "end": None}
        self.rows[2]["title_coverage"] = {"start": "2022", "end": "2022"}
        self.rows[3]["temporal"] = {"start": "2021", "end": None}
        self.rows[3]["file_years"] = [2023]
        reply = self.ask("哪些年份有空氣品質資料？", "years", "空氣品質")
        self.assertIn("2016–2020、2022", reply.message)
        self.assertIn("有 1 筆沒有標示完整的期間", reply.message)
        self.assertNotIn("2023", reply.message)

    def test_publisher_is_the_group_not_the_subject(self):
        self.rows[0]["publisher"] = ["A"]
        reply = self.ask("哪個發布者的資料集最多？", "top_publisher", "發布者")
        self.assertIn("目錄共有 5 筆資料集。", reply.message)
        self.assertIn("發布最多的是 A（1 筆）。", reply.message)
        english = self.ask(
            "Which publisher has the most datasets?", "top_publisher"
        )
        self.assertIn("A (1).", english.message)

    def test_count_matches_whole_latin_words_and_both_scripts(self):
        for doc in self.bundle.documents:
            doc.update(
                title="Housing prices", notes="Business register, cafés"
            )
        self.bundle.documents[0]["title"] = "Rice, bus, café, 臺灣鐵路、水質"
        for topic in (
            "rice",
            "bus",
            "café",
            "台灣鐵路",
            "水質資料集",
            "rice data",
            "bus dataset",
            "rice datasets",
        ):
            with self.subTest(topic=topic):
                reply = self.ask(
                    f"How many {topic}?", topic=topic, locale="en"
                )
                self.assertIn("1 dataset matches: ", reply.message)

    def test_count_uses_the_subject_without_the_dataset_noun(self):
        for doc in self.bundle.documents:
            doc.update(title="河川水質", notes="")
        reply = self.ask("有幾筆河川水質資料？", "count", "河川水質資料")
        self.assertIn("包含「河川水質」", reply.message)
        self.assertIn("有 5 筆資料集符合", reply.message)

    def test_more_than_ten_leaders_are_explicitly_truncated(self):
        for index, row in enumerate(self.rows):
            row["publisher"] = [f"P{index}{n}" for n in range(3)]
        reply = self.ask("哪個發布者的資料集最多？", "top_publisher")
        self.assertIn("僅列前 10 個", reply.message)
        self.assertEqual(10, reply.message.count("P"))
        self.assertNotIn("P40", reply.message)

    def test_no_topic_or_filter_counts_the_whole_catalog(self):
        reply = self.ask("How many datasets are there?")
        self.assertIn("The catalog has 5 datasets.", reply.message)
        reply = self.ask(
            "Which publisher has the most datasets?", "top_publisher"
        )
        self.assertIn("None of them names a publisher.", reply.message)

    def test_count_menu_is_only_for_an_independent_question(self):
        key = self.bundle.documents[0]["dataset_id"]
        self.backend.plan = {"kind": "new_search", "topic": "water"}
        for fields in (
            {},
            {"state": SearchState(topic="water")},
            {"state": SearchState(browse=True)},
            {"state": SearchState(formats={"include": ["CSV"]})},
            {"previous_dataset_ids": [key]},
            {"map_area": "county:67000"},
        ):
            with self.subTest(fields=fields):
                self.backend.calls.clear()
                self.run_turn(query="Find water", **fields)
                payload = self.backend.calls[1][1]
                self.assertEqual(payload["counts"], not fields)
                schema = payload["reply_schema"]
                first = schema.get("anyOf", [schema])[0]
                kinds = first["properties"]["kind"]["enum"]
                self.assertEqual("count" in kinds, not fields)

    def test_invented_topic_does_not_count(self):
        reply = self.ask(
            "How many datasets mention water?", topic="water quality"
        )
        self.assertEqual("clarification_required", reply.status)
        self.assertEqual(SearchState(), reply.state)

    def test_search_handles_conditions_outside_a_count(self):
        for query, expected in (
            (
                "How many datasets have CSV or PDF?",
                {"include": ["CSV", "PDF"]},
            ),
            ("有幾筆不是 PDF 的資料集？", {"exclude": ["PDF"]}),
            ("台南和台北有幾筆資料集？", {"topic": "台南 台北"}),
        ):
            with self.subTest(query=query):
                self.backend.plan = {"kind": "count"}
                reply = self.run_turn(query=query)
                self.assertEqual("ok", reply.status)
                self.assertIsNotNone(reply.search)
                self.assertEqual("new_search", reply.plan.action)
                if "topic" in expected:
                    self.assertEqual(reply.state.topic, expected["topic"])
                else:
                    for key, values in expected.items():
                        self.assertEqual(
                            getattr(reply.state.formats, key), values
                        )

    def test_publisher_beside_a_format_is_never_dropped(self):
        self.rows[2]["publisher"] = ["Bay Lab"]
        for name, tail in (("Bay Lab", "CSV only"), ("East Lab", "and CSV")):
            with self.subTest(name=name):
                query = f"How many datasets published by {name} {tail}?"
                self.backend.plan = {"kind": "count"}
                reply = self.run_turn(query=query)
                if name == "Bay Lab":
                    self.assertIn("Bay Lab", reply.message)
                    self.assertIn("1 dataset matches: ", reply.message)
                else:
                    self.assertEqual("clarification_required", reply.status)
                    self.backend.plan = {"kind": "new_search"}
                    reply = self.run_turn(query=query)
                    self.assertTrue(any(name in n for n in reply.notices))

    def test_unsettled_format_does_not_become_a_catalog_total(self):
        self.backend.plan = {"kind": "count", "roles": {"CSV": "unsure"}}
        reply = self.run_turn(query="How many datasets have a CSV file?")
        self.assertEqual("clarification_required", reply.status)
        self.assertEqual("catalog_count", reply.reason)

    def test_the_model_cannot_supply_the_number(self):
        self.backend.plan = {"kind": "count", "total": 9000}
        reply = self.run_turn(query="How many datasets are there?")
        self.assertEqual("degraded", reply.status)
        self.assertNotIn("9000", reply.message)

    def test_withdrawal_change_invalidates_the_whole_answer(self):
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[
                SimpleNamespace(ids=set()),
                SimpleNamespace(ids={self.bundle.documents[0]["dataset_id"]}),
            ],
        ):
            self.backend.plan = {"kind": "count"}
            reply = self.run_turn(query="How many datasets?")
        self.assertEqual("unavailable", reply.status)
        self.assertIsNone(reply.search)

    def test_search_and_question_about_values_stay_searches(self):
        for query, topic in (
            ("Find water datasets", "water"),
            ("How many lakes are there?", "lakes"),
        ):
            self.backend.plan = {"kind": "new_search", "topic": topic}
            reply = self.run_turn(query=query)
            self.assertIsNotNone(reply.search)
            self.assertEqual("new_search", reply.plan.action)
