"""Check how cards preserve coverage, file previews and matching columns."""

import copy

from pydantic import ValidationError

from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.schemas import (
    RetrievalRequest,
    RetrievalResponse,
)
from depositarai.api.shared.backend import BackendFailure, BackendTimeout
from depositarai.website_backend.public_models import PublicCard
from tests.api.retrieval.fixtures.ranking import RetrievalCase
from tests.support.dataset_fixtures import IDS, csv_context, report


class RetrievalTests(RetrievalCase):
    async def test_card_coverage_is_required_and_preserved_after_reranking(
        self,
    ):
        self.backend.retrieval = report("氣候", count=5)
        coverage = {"start": "2024-2", "end": None, "status": "partial"}
        self.backend.retrieval["results"][4]["temporal_coverage"] = coverage
        result = await self.search(top_k=1)
        self.assertEqual(result["cards"][0]["dataset_id"], IDS[4])
        self.assertEqual(result["cards"][0]["temporal_coverage"], coverage)
        for mutation in (None, "missing", {**coverage, "status": "complete"}):
            malformed = copy.deepcopy(result)
            if mutation == "missing":
                del malformed["cards"][0]["temporal_coverage"]
            else:
                malformed["cards"][0]["temporal_coverage"] = mutation
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(ValueError),
            ):
                RetrievalResponse.model_validate(malformed)

    async def test_period_verdict_describes_only_verified_overlap(self):
        conditions = {"time": {"start": "2015", "end": "2020"}}
        self.backend.retrieval = report("氣候", count=5, conditions=conditions)
        rows = self.backend.retrieval["results"]
        for row, (start, end) in zip(
            rows,
            [
                ("2015", "2020"),
                ("2018-03-01", "2018-03-01"),
                ("1990", "2024"),
                ("2020-12-31", "2024"),
                ("2018", None),
            ],
            strict=True,
        ):
            row["temporal_coverage"] = {
                "start": start,
                "end": end,
                "status": "complete" if end else "partial",
            }
        result = await self.search(conditions=conditions)
        self.assertEqual(
            [None, "partial", "covers", "inside", None],
            [card.get("time_relation") for card in result["cards"]],
        )
        for card in result["cards"]:
            public = PublicCard.model_validate(card).model_dump(
                exclude_unset=True
            )
            self.assertEqual(
                card.get("time_relation"), public.get("time_relation")
            )
        rows[2]["temporal_coverage"]["source"] = "title"
        rows[3]["temporal_coverage"] = {
            "start": None,
            "end": "2018",
            "status": "partial",
        }
        result = await self.search(conditions=conditions)
        self.assertEqual(
            [None, None, None, "inside", None],
            [card.get("time_relation") for card in result["cards"]],
        )

    async def test_column_phrases_use_the_search_translation(self):
        for request, literal, headers, expected in (
            (
                RetrievalRequest(
                    query="溶氧", query_en=["dissolved oxygen", "DO"]
                ),
                "找溶氧資料",
                ["oxygen", "DO", "溶氧 (mg/L)", "Dissolved oxygen [mg/L]"],
                [2, 3],
            ),
            (
                RetrievalRequest(query="water level", query_zh="水位"),
                "Which files have water level?",
                ["level", "水位(公尺)", "Water_Level [m]"],
                [1, 2],
            ),
            (
                RetrievalRequest(query="細懸浮微粒", query_en=["PM2.5"]),
                "找細懸浮微粒",
                ["PM2", "PM2.5_flag", "PM2.5 [μg/m3]"],
                [2],
            ),
            (
                RetrievalRequest(query="PM2 5"),
                "找ＰＭ２．５測量值",
                ["PM2", "PM2.5_flag", "PM2.5 [μg/m3]"],
                [2],
            ),
        ):
            with self.subTest(literal=literal):
                self.backend.calls.clear()
                self.backend.retrieval = report(request.query)
                row = self.backend.retrieval["results"][4]
                row["resource_context"] = [
                    csv_context(row["url"], IDS[6], "sample.csv", headers)
                ]
                result = await self.engine.search(
                    request, "test", hints=SearchHints(literal_query=literal)
                )
                self.assertEqual("ok", result["status"], result["warnings"])
                card = PublicCard.model_validate(result["cards"][0])
                (file,) = card.resource_context
                self.assertEqual(expected, file.matching_columns)
                self.assertEqual(headers, file.columns)

    async def test_the_reranker_reads_the_file_names_on_a_card(self):
        self.backend.retrieval = report("氣候", count=1)
        [row] = self.backend.retrieval["results"]
        row.update(notes="", presentation={"file_names": ["daily depth.csv"]})
        await self.search(top_k=1)
        self.assertIn(
            "\nResource: daily depth.csv\n",
            self.backend.calls[1][1]["passages"][0],
        )

    async def test_resource_context_survives_rerank_and_fallback(self):
        self.backend.retrieval = report("氣候", count=5)
        row = self.backend.retrieval["results"][4]
        context = {
            "resource_id": IDS[6],
            "name": "Climate report",
            "format": "PDF",
            "url": row["url"] + "/resource/" + IDS[6],
            "columns": [],
            "excerpt": "Measured temperature and precipitation.",
        }
        row["resource_context"] = [context]
        result = await self.search(top_k=1)
        self.assertEqual(result["cards"][0]["dataset_id"], IDS[4])
        self.assertEqual(result["cards"][0]["resource_context"], [context])
        self.assertIn(
            "PDF excerpt: " + context["excerpt"],
            self.backend.calls[1][1]["passages"][4],
        )
        for mutation in (
            None,
            "missing",
            [{**context, "columns": ["invented"]}],
        ):
            malformed = copy.deepcopy(result)
            if mutation == "missing":
                del malformed["cards"][0]["resource_context"]
            else:
                malformed["cards"][0]["resource_context"] = mutation
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(ValueError),
            ):
                RetrievalResponse.model_validate(malformed)
        self.backend.rerank = BackendTimeout("PRIVATE")
        fallback = await self.search(top_k=5)
        self.assertEqual(fallback["rerank_status"], "fallback")
        self.assertEqual(fallback["cards"][4]["resource_context"], [context])
        self.assertEqual(fallback["cards"][0]["resource_context"], [])

    async def test_files_of_the_year_survive_reranking_and_fallback(self):
        conditions = {"time": {"start": "2023", "end": "2023"}}
        self.backend.retrieval = report("氣候", count=5, conditions=conditions)
        row = self.backend.retrieval["results"][4]
        names = ["氣候_2021.csv", "氣候_2023.csv", "氣候_2022-2024.csv"]
        row["resource_context"] = [
            csv_context(row["url"], key, name, ["時間", "氣候"])
            for key, name in zip(IDS[4:7], names, strict=True)
        ]
        for ranking in (self.backend.rerank, BackendFailure("unavailable")):
            self.backend.rerank = ranking
            search = await self.search(conditions=conditions)
            card = next(
                item
                for item in search["cards"]
                if item["dataset_id"] == IDS[4]
            )
            public = PublicCard.model_validate(card)
            # An open page of the last version refuses previews out of order.
            self.assertEqual(
                names, [file.name for file in public.resource_context]
            )
            self.assertEqual([1], public.resource_context[1].matching_columns)
            self.assertEqual(
                names[1:], [file.name for file in public.matched_resources]
            )

    async def test_matching_columns_stay_with_their_csv(self):
        query = "河川水質 Station Temperature depth"
        self.backend.retrieval = report(query, count=5)
        row = self.backend.retrieval["results"][4]
        columns = [
            ["Station_ID", "depth (m)", "Temperature", "Water", "水質指標"],
            ["河川編號", "station", "stationary"],
            ["日期", "stationary"],
        ]
        row["resource_context"] = [
            csv_context(row["url"], identifier, name, headers)
            for identifier, name, headers in zip(
                IDS[4:7],
                ["a.csv", "b.csv", "c.csv"],
                columns,
                strict=True,
            )
        ]
        row["resource_context"][0].update(
            csv_layout={
                "encoding": "utf-8-sig",
                "separator": ",",
                "column_count": 22,
                "header_line": 4,
                "positions": [1, 2, 20, 21, 22],
                "certain": True,
            },
            one_row="Each row represents a sample.",
        )
        result = await self.engine.search(
            RetrievalRequest(query=query, top_k=1), "test"
        )
        card = RetrievalResponse.model_validate(result).cards[0]
        self.assertEqual(
            [[1, 2], [1], None],
            [entry.matching_columns for entry in card.resource_context],
        )
        self.assertEqual(
            columns, [entry.columns for entry in card.resource_context]
        )
        public = PublicCard.model_validate(card.model_dump()).model_dump(
            exclude_unset=True
        )
        self.assertEqual(
            result["cards"][0]["resource_context"], public["resource_context"]
        )
        self.assertNotIn("matching_columns", row["resource_context"][0])
        for bad in ([], [0, 1, 2, 3], [0, 0], [1, 0], [-1], [5]):
            item = copy.deepcopy(result)
            item["cards"][0]["resource_context"][0]["matching_columns"] = bad
            with self.assertRaises(ValidationError):
                RetrievalResponse.model_validate(item)
