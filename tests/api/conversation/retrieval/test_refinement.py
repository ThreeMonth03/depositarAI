"""Check changes to time and format filters against declared metadata."""

import unittest
from collections.abc import Sequence
from copy import deepcopy
from typing import Any

from depositarai.conditions.predicates import combine, condition_fields
from depositarai.conditions.query import classify_parts
from depositarai.reranker.contract import MODEL_REVISION
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    ConversationHTTPFixture,
    condition_document,
    csv_context,
    formats,
    report,
)


class MetadataBackend(ConversationFixture):
    """Script retrieval order, but derive eligibility from declared
    metadata.
    """

    PROFILES = (
        ("2020", "2025", "complete", ["CSV"]),
        ("2020", "2020", "complete", ["CSV"]),
        ("2024", None, "partial", ["CSV"]),
        (None, None, "absent", ["CSV"]),
        ("2024-02-30", "2024", "invalid", ["CSV"]),
        ("2024", "2024", "complete", ["PDF"]),
        ("2026", "2026", "complete", []),
    )

    def __init__(
        self,
        profiles: Sequence[
            tuple[str | None, str | None, str, list[str]]
        ] = PROFILES,
    ):
        super().__init__()
        self.rows = report("氣候", count=len(profiles))["results"]
        self.metadata = {}
        for row, (start, end, status, declared) in zip(self.rows, profiles):
            row.update(
                title="2020 年上架的氣候資料",
                metadata_created="2020-01-01T00:00:00",
                resource_formats=sorted({f for f in declared if f}),
                temporal_coverage={
                    "start": start,
                    "end": end,
                    "status": status,
                },
            )
            self.metadata[row["dataset_id"]] = condition_document(
                start, end, formats=declared
            )

    def parts(self, identifier: str, conditions: dict[str, Any]):
        return classify_parts(
            condition_fields(self.metadata[identifier]), conditions
        )

    def condition(self, identifier: str, conditions: dict[str, Any]):
        return combine(self.parts(identifier, conditions).values())

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation not in {"retrieve", "condition_states", "rerank"}:
            return await super().call(operation, payload, timeout)
        self.calls.append((operation, deepcopy(payload), timeout))
        if operation == "retrieve":
            value = report(payload["query"], conditions=payload["conditions"])
            value["results"] = [
                deepcopy(row)
                for row in self.rows
                if self.condition(row["dataset_id"], payload["conditions"])
                != "outside"
            ][: payload["top_k"]]
            return value
        if operation == "condition_states":
            parts = {
                identifier: self.parts(identifier, payload["conditions"])
                for identifier in payload["ids"]
            }
            return {
                "manifest_sha256": "b" * 64,
                "states": {k: combine(v.values()) for k, v in parts.items()},
                "parts": parts,
            }
        return {
            "model_revision": MODEL_REVISION,
            "order": list(reversed(range(len(payload["passages"])))),
        }


class ConversationConditionRegressionTests(unittest.TestCase):
    def setUp(self):
        self.backend = MetadataBackend()
        self.fixture = ConversationHTTPFixture(self, self.backend)

    def turn(
        self, query: str, *, state: dict[str, Any] | None = None, **plan: Any
    ):
        self.backend.plan = {**PLAN, **plan}
        response = self.fixture.turn(query=query, state=state or {}, top_k=20)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_year_followup_preserves_topic_and_dataset_coverage(self):
        row = self.backend.rows[0]
        context = csv_context(
            row["url"],
            IDS[6],
            "Observations published in 2020",
            ["2020 reference", "temperature"],
        )
        row["resource_context"] = [context]
        first = self.turn(
            "找 2020 到 2025 年的氣候資料",
            roles={"2020 到 2025 年": "include"},
        )
        self.assertEqual(
            [
                (IDS.index(card["dataset_id"]), card["condition_status"])
                for card in first["search"]["cards"]
            ],
            [
                (5, "match"),
                (2, "match"),
                (1, "match"),
                (0, "match"),
                (4, "unknown"),
                (3, "unknown"),
            ],
        )
        second = self.turn(
            "我要2024年的",
            state=first["state"],
            kind="refine",
            topic=None,
            roles={"2024年": "include"},
        )
        self.assertEqual(second["state"]["topic"], "氣候")
        self.assertEqual(
            second["state"]["time"], {"start": "2024", "end": "2024"}
        )
        retrieved = [p for op, p, _ in self.backend.calls if op == "retrieve"]
        self.assertEqual([p["query"] for p in retrieved], ["氣候", "氣候"])
        self.assertEqual(
            [p["conditions"] for p in retrieved],
            [
                {"time": {"start": "2020-01-01", "end": "2025-12-31"}},
                {"time": {"start": "2024-01-01", "end": "2024-12-31"}},
            ],
        )
        search = second["search"]
        self.assertEqual(
            search["parsed_conditions"], search["applied_conditions"]
        )
        self.assertEqual(search["filter_scope"], "index_prefilter")
        self.assertEqual(
            search["condition_counts"],
            {"match": 3, "unknown": 2, "outside": 0, "not_checked": 0},
        )
        cards = search["cards"]
        self.assertEqual(
            [(c["dataset_id"], c["condition_status"]) for c in cards],
            [
                (IDS[5], "match"),
                (IDS[2], "match"),
                (IDS[0], "match"),
                (IDS[4], "unknown"),
                (IDS[3], "unknown"),
            ],
        )
        self.assertEqual(
            [c["temporal_coverage"] for c in cards],
            [
                {**coverage, "source": "metadata"}
                for coverage in (
                    {"start": "2024", "end": "2024", "status": "complete"},
                    {"start": "2024", "end": None, "status": "partial"},
                    {"start": "2020", "end": "2025", "status": "complete"},
                    {
                        "start": "2024-02-30",
                        "end": "2024",
                        "status": "invalid",
                    },
                    {"start": None, "end": None, "status": "absent"},
                )
            ],
        )
        self.assertIn("unknown_condition_results_retained", search["warnings"])
        self.assertEqual(cards[2]["resource_context"], [context])
        self.assertTrue(
            all(
                card["resource_context"] == []
                for index, card in enumerate(cards)
                if index != 2
            )
        )

    def test_year_and_format_refinements_preserve_the_other_condition(self):
        first = self.turn(
            "找 2020 到 2025 年的氣候 CSV 資料",
            roles={"2020 到 2025 年": "include", "CSV": "include"},
        )
        second = self.turn(
            "我要2024年的",
            state=first["state"],
            kind="refine",
            topic=None,
            roles={"2024年": "include"},
        )
        self.assertEqual(second["state"]["formats"], formats(["CSV"]))
        self.assertEqual(
            [
                (c["dataset_id"], c["condition_status"])
                for c in second["search"]["cards"]
            ],
            [
                (IDS[2], "match"),
                (IDS[0], "match"),
                (IDS[4], "unknown"),
                (IDS[3], "unknown"),
            ],
        )
        third = self.turn(
            "只要 PDF",
            state=second["state"],
            kind="refine",
            topic=None,
            roles={"PDF": "only"},
        )
        self.assertEqual(
            third["state"]["time"], {"start": "2024", "end": "2024"}
        )
        self.assertEqual(
            third["search"]["applied_conditions"]["formats"],
            formats(["PDF"]),
        )
        self.assertEqual(
            [
                (c["dataset_id"], c["condition_status"])
                for c in third["search"]["cards"]
            ],
            [(IDS[5], "match")],
        )

    def test_explicit_clears_and_new_search_do_not_reuse_old_conditions(self):
        first = self.turn(
            "找 2024 年的氣候 CSV 資料",
            roles={"2024 年": "include", "CSV": "include"},
        )
        second = self.turn(
            "取消時間限制",
            state=first["state"],
            kind="refine",
            topic=None,
            roles={"取消時間限制": "remove"},
        )
        self.assertIsNone(second["state"]["time"])
        self.assertEqual(second["state"]["formats"], formats(["CSV"]))
        self.assertEqual(
            [
                (IDS.index(c["dataset_id"]), c["condition_status"])
                for c in second["search"]["cards"]
            ],
            # Confirmed CSV matches first; the possible CSV dataset stays.
            [
                (4, "match"),
                (3, "match"),
                (2, "match"),
                (1, "match"),
                (0, "match"),
                (6, "unknown"),
            ],
        )
        third = self.turn(
            "不限格式",
            state=second["state"],
            kind="refine",
            topic=None,
            roles={"不限格式": "remove"},
        )
        self.assertEqual(third["search"]["filter_scope"], "none")
        self.assertIsNone(third["search"]["applied_conditions"])
        self.assertEqual(len(third["search"]["cards"]), 7)
        self.assertEqual(
            {c["condition_status"] for c in third["search"]["cards"]},
            {"not_checked"},
        )
        for query, state, topic in (
            ("換找水質資料", first["state"], "水質"),
            ("找氣候資料", None, "氣候"),
        ):
            with self.subTest(query=query):
                fresh = self.turn(query, state=state, topic=topic)
                self.assertEqual(fresh["state"]["topic"], topic)
                self.assertIsNone(fresh["state"]["time"])
                self.assertIsNone(fresh["state"]["formats"])
                self.assertEqual(fresh["search"]["filter_scope"], "none")
                self.assertIsNone(fresh["search"]["applied_conditions"])
                self.assertCountEqual(
                    [card["dataset_id"] for card in fresh["search"]["cards"]],
                    IDS[:7],
                )


class FormatConditionAcceptanceTests(unittest.TestCase):
    """Follow-up format filters over declared metadata, CPU only.

    One entry per resource; "" is a resource without a declared format.
    """

    PROFILES = (
        ("2024", "2024", "complete", ["CSV", "PDF"]),  # A
        ("2024", "2024", "complete", ["JSON"]),  # B
        ("2024", "2024", "complete", ["JSON", ""]),  # C: incomplete
        ("2024", "2024", "complete", ["CSV", "ZIP"]),  # D
        ("2025", "2025", "complete", ["CSV", "JSON"]),  # E
        ("2025", "2025", "complete", ["CSV", "JSON", "ZIP"]),  # F
        ("2025", "2025", "complete", ["CSV", "PDF"]),  # G
    )

    def setUp(self):
        self.backend = MetadataBackend(self.PROFILES)
        self.fixture = ConversationHTTPFixture(self, self.backend)

    def turn(
        self, query: str, *, state: dict[str, Any] | None = None, **plan: Any
    ):
        self.backend.plan = {**PLAN, **plan}
        response = self.fixture.turn(query=query, state=state or {}, top_k=20)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def cards(self, value: dict[str, Any]):
        return {
            IDS.index(c["dataset_id"]): (
                c["condition_status"],
                c["condition_parts"],
            )
            for c in value["search"]["cards"]
        }

    def test_explicit_all_wording_commits_every_format(self):
        # Reported: the model read 要有 CSV 也要有 PDF as any one of them.
        value = self.turn(
            "河川資料，要有 CSV 也要有 PDF，但不要 ZIP 跟 SHP，2023 年第一季",
            topic="河川",
            roles={
                "CSV": "include",
                "PDF": "include",
                "ZIP": "exclude",
                "SHP": "exclude",
                "2023 年第一季": "include",
            },
        )
        self.assertEqual(
            (
                formats(["CSV", "PDF"], mode="all", exclude=["ZIP", "SHP"]),
                {"start": "2023-01", "end": "2023-03"},
            ),
            (value["state"]["formats"], value["state"]["time"]),
        )
        self.assertEqual(
            value["search"]["applied_conditions"]["formats"],
            value["state"]["formats"],
        )
        # The reported plan still replays to the committed state.
        self.assertEqual("all", value["plan"]["formats"]["include"]["mode"])
        for query, mode in (
            ("找河川資料，CSV 和 PDF 兩個都要", "all"),
            ("找河川資料，CSV 或 PDF 任一即可", "any"),
            ("找河川資料，CSV 和 PDF 其中一個可有可無", "any"),
            ("找有 CSV 和 PDF 的河川資料", "any"),
        ):
            with self.subTest(query=query):
                value = self.turn(
                    query,
                    topic="河川",
                    roles={"CSV": "include", "PDF": "include"},
                )
                self.assertEqual(
                    formats(["CSV", "PDF"], mode=mode),
                    value["state"]["formats"],
                )

    def test_any_all_exclude_followups_keep_and_replace_groups(self):
        year = {"time": "match", "formats": "match"}
        first = self.turn(
            "找2024年的水質資料，CSV或JSON，但整個資料集不要ZIP",
            topic="水質",
            roles={
                "2024年": "include",
                "CSV": "include",
                "JSON": "include",
                "ZIP": "exclude",
            },
        )
        self.assertEqual(
            first["state"]["formats"],
            formats(["CSV", "JSON"], exclude=["ZIP"]),
        )
        self.assertEqual(
            self.cards(first),
            {
                0: ("match", year),
                1: ("match", year),
                2: ("unknown", {"time": "match", "formats": "unknown"}),
            },
        )
        second = self.turn(
            "改成2025年，其他條件一樣",
            roles={"2025年": "include"},
            state=first["state"],
            kind="refine",
            topic=None,
        )
        self.assertEqual(second["state"]["formats"], first["state"]["formats"])
        self.assertEqual(
            self.cards(second), {4: ("match", year), 6: ("match", year)}
        )
        third = self.turn(
            "格式改為CSV和JSON都要，其他條件一樣",
            roles={"CSV": "only", "JSON": "only"},
            state=second["state"],
            kind="refine",
            topic=None,
        )
        self.assertEqual(
            third["state"]["formats"],
            formats(["CSV", "JSON"], mode="all", exclude=["ZIP"]),
        )
        self.assertEqual(third["state"]["time"], second["state"]["time"])
        self.assertEqual(self.cards(third), {4: ("match", year)})
        fourth = self.turn(
            "不用排除 ZIP 了",
            roles={"ZIP": "remove"},
            state=third["state"],
            kind="refine",
            topic=None,
        )
        self.assertEqual(
            fourth["state"]["formats"],
            formats(["CSV", "JSON"], mode="all"),
        )
        self.assertEqual(
            self.cards(fourth), {4: ("match", year), 5: ("match", year)}
        )
        conflict = self.turn(
            "也不要CSV",
            state=fourth["state"],
            kind="refine",
            topic=None,
            roles={"CSV": "exclude"},
        )
        self.assertEqual(conflict["status"], "ok")
        self.assertEqual(conflict["reason"], "none")
        expected = formats(["JSON"], exclude=["CSV"])
        self.assertEqual(
            conflict["state"], {**fourth["state"], "formats": expected}
        )
        self.assertEqual(
            expected,
            conflict["search"]["applied_conditions"]["formats"],
        )
