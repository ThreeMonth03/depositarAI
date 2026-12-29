"""Check which catalog dates and file years reach a card."""

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.api.retrieval import index, pipeline
from depositarai.api.retrieval.results import ValidatedSearch
from depositarai.catalog.build import builder
from depositarai.catalog.bundle import CatalogBundle
from depositarai.conditions.query import validate_conditions
from tests.api.retrieval.fixtures.index import IndexCase
from tests.support.dataset_fixtures import IDS
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


class IndexBoundaryTests(IndexCase):
    def test_a_catalog_selection_keeps_the_same_filename_evidence(self):
        from depositarai.api.retrieval.results import catalog_card

        raw = _record(1, "stations")
        raw.update(start_time="2019", end_time="2025")
        raw["resources"][0]["name"] = "stations_2018_2024_2026.csv"
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        bundle = fixture.bundle
        key = raw["id"]
        interval = validate_conditions(
            {"time": {"start": "2026", "end": "2026"}}
        )["time"]
        card = catalog_card(
            bundle.by_id[key],
            bundle.condition_metadata[key],
            1,
            display=bundle.display.get(key),
            interval=interval,
        )
        self.assertEqual([2026], card["presentation"]["filename_years"])

    def test_only_requested_file_years_outside_coverage_reach_the_card(self):
        raw = _record(1, "stations")
        raw.update(start_time="2019", end_time="2025")
        raw["resources"][0]["name"] = "stations_2018_2024_2026.csv"
        raw["resources"][0]["url"] = "https://example.test/stations.csv"
        fixture = SealedCatalogFixture([raw])
        self.addCleanup(fixture.close)
        settings = index.Settings(
            "development", fixture.manifest_sha256, fixture.path, Path("key")
        )
        identifier = raw["id"]
        metadata = fixture.bundle.condition_metadata[identifier]
        hit = SimpleNamespace(id=identifier, score=1.0)
        keys = set()
        with (
            patch.object(
                index,
                "IndexClient",
                return_value=Mock(by_id=fixture.bundle.by_id),
            ),
            patch.object(
                pipeline,
                "retrieve_with_embedding",
                return_value=([hit], {"lexical": [identifier]}, False),
            ),
        ):
            for year, state, years in (
                ("2026", "unknown", [2026]),
                ("2024", "match", None),
                ("2018", "unknown", [2018]),
            ):
                conditions = {"time": {"start": year, "end": year}}
                parts = index.condition_parts(
                    identifier, metadata, conditions, None
                )
                self.assertEqual(state, parts["time"])
                result = index.retrieve_from_index(
                    {
                        "query": "測站",
                        "top_k": 1,
                        "conditions": conditions,
                        "withdrawn": [],
                    },
                    settings,
                )
                card = ValidatedSearch.from_report(
                    "測站",
                    result,
                    conditions=conditions,
                    manifest_sha256=fixture.manifest_sha256,
                    maximum=1,
                ).cards()[0]
                self.assertEqual("2025", card["temporal_coverage"]["end"])
                self.assertEqual(
                    years, card["presentation"].get("filename_years")
                )
                keys.add(card["presentation"]["duplicate_key"])
        self.assertEqual(1, len(keys))

    def test_cards_use_sealed_coverage_without_index_or_query_date_inference(
        self,
    ):
        # Declared dates win even over a title naming a period; a title
        # period stands in only when no date is declared.
        coverage = (
            ("2020", "2025", "2030 年氣候資料", "complete"),
            ("2024-2", "2024-02-29", "2030 年氣候資料", "complete"),
            ("2024", None, "114年5月氣候資料", "partial"),
            (None, None, "氣候資料", "absent"),
            ("2024-02-30", "2024", "2030 年氣候資料", "invalid"),
        )
        titled = (
            ("鳥類監測-114年5月", ("2025-05", "2025-05")),
            ("(108~109年度)氣候資料", ("2019", "2020")),
        )
        dated = [(start, end, title) for start, end, title, _ in coverage]
        dated += [(None, None, title) for title, _ in titled]
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        source = base / "datasets.jsonl"
        records = [
            {
                "id": IDS[number],
                "name": f"coverage-{number}",
                "private": False,
                "state": "active",
                "type": "dataset",
                "title": title,
                "start_time": start,
                "end_time": end,
                "created_time": "2010",
                "metadata_created": "2026-01-01T00:00:00",
                "metadata_modified": "2026-01-02T00:00:00",
            }
            for number, (start, end, title) in enumerate(dated)
        ]
        source.write_text(
            "".join(json.dumps(record) + "\n" for record in records)
        )
        source.chmod(0o600)
        output = base / "bundles"
        output.mkdir(mode=0o700)
        built = builder.build_bundle(source, output)
        bundle_path = Path(built["bundle_path"])
        for artifact in bundle_path.iterdir():
            self.addCleanup(artifact.chmod, 0o600)
        self.addCleanup(bundle_path.chmod, 0o700)
        bundle = CatalogBundle.load(
            bundle_path, expected_manifest_sha256=built["manifest_sha256"]
        )
        by_id = {row["dataset_id"]: row for row in bundle.documents}
        self.assertTrue(
            all("temporal_coverage" not in row for row in by_id.values())
        )
        fused = [
            SimpleNamespace(id=identifier, score=1 / rank)
            for rank, identifier in enumerate(by_id, 1)
        ]
        branches = {name: set(by_id) for name in ("lexical", "vector")}
        pipeline = SimpleNamespace(
            retrieve_with_embedding=lambda *_args, **kwargs: (
                fused,
                branches,
                True,
            )
        )
        client = SimpleNamespace(by_id=by_id)
        with (
            patch.object(index, "IndexClient", return_value=client),
            patch.dict(
                sys.modules, {"depositarai.api.retrieval.pipeline": pipeline}
            ),
        ):
            result = index.retrieve_from_index(
                {
                    "query": "找 2040 年氣候",
                    "top_k": len(records),
                    "conditions": {},
                    "withdrawn": [],
                },
                SimpleNamespace(
                    bundle_path=bundle_path,
                    manifest_sha256=built["manifest_sha256"],
                ),
            )
        self.assertIs(result["vector_fallback"], True)
        cards = ValidatedSearch.from_report(
            "找 2040 年氣候",
            result,
            conditions={},
            manifest_sha256=built["manifest_sha256"],
            maximum=len(records),
        ).cards()
        expected = [
            {
                "start": start,
                "end": end,
                "status": status,
                "source": "metadata",
            }
            for start, end, _, status in coverage
        ] + [
            {
                "start": start,
                "end": end,
                "status": "complete",
                "source": "title",
            }
            for _, (start, end) in titled
        ]
        by_card = {card["dataset_id"]: card for card in cards}
        for number, coverage_shown in enumerate(expected):
            card = by_card[IDS[number]]
            self.assertEqual(card["temporal_coverage"], coverage_shown)
            self.assertEqual(card["metadata_modified"], "2026-01-02T00:00:00")
