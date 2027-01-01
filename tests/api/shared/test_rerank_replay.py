"""Check what the reranker reads of a dataset."""

import unittest
from collections.abc import Mapping, Sequence
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

from depositarai.api.retrieval.replay import rebuild_replay
from depositarai.api.retrieval.results import card_fields
from depositarai.api.shared.rerank_replay import (
    PASSAGE_VERSION,
    ReplayCoverageError,
    passage,
    validate_replay,
)
from depositarai.reranker.contract import MAX_PASSAGE_CHARS, text_sha256
from tests.support.catalog_bundle import UUID_1, _dataset
from tests.support.dataset_fixtures import (
    condition_document,
    csv_context,
    result,
)
from tests.support.enrichment import RESOURCE_UUID, resource_enrichment
from tests.support.sealed_catalog_fixture import SealedCatalogFixture
from tests.trace.fixtures import DATASET, MANIFEST, REVISION, replay


def _pdf_card(*excerpts: str):
    resources = []
    for number, excerpt in enumerate(excerpts, 1):
        identifier = f"00000000-0000-0000-0000-{number:012d}"
        resources.append(
            {
                "resource_id": identifier,
                "name": "Report " + "_" * 12 + f" {number}",
                "format": "PDF",
                "url": (
                    "https://data.depositar.io/dataset/a/resource/"
                    + identifier
                ),
                "columns": [],
                "excerpt": excerpt,
            }
        )
    return {
        **result(1, 1.0),
        "title": "title",
        "notes": "_" * 12 + " metadata " * 2000,
        "tags": [],
        "organization_title": "org",
        "resource_formats": ["PDF"],
        "resource_context": resources,
    }


def _card(
    row: Mapping[str, Any],
    names: Sequence[str],
    *,
    topic: str = "",
    description: str = "",
    **display: str,
):
    """Give a catalog row what the search adds to it."""
    files = [
        {"id": str(i), "name": name, "description": description}
        for i, name in enumerate(names)
    ]
    fields = card_fields(
        row,
        condition_document(),
        {"resources": files, **display},
        wanted_formats=None,
        interval=None,
        topic=topic,
    )
    return {**row, **fields}


class ReplayTests(unittest.TestCase):
    def setUp(self):
        first = {**_pdf_card("River"), "dataset_id": DATASET}
        second = {**_pdf_card("Lake"), "dataset_id": "lake"}
        self.bundle = SimpleNamespace(
            bundle_id="a" * 64,
            manifest_sha256=MANIFEST,
            documents=[first, second],
            condition_metadata={
                DATASET: condition_document(),
                "lake": condition_document(),
            },
            display={},
        )
        self.record = replay("river", MANIFEST, self.bundle)
        self.record["queries"].append(
            {"text": "湖泊", "sha256": text_sha256("湖泊")}
        )
        self.record["inputs"].append(
            {
                "dataset_id": "lake",
                "query_index": 1,
                "passage_sha256": text_sha256(passage(second)),
            }
        )
        self.record["calls"] = [[1], [0]]
        self.stages = {
            "status": {"rerank": "executed"},
            "rerank": [{"dataset_id": DATASET}, {"dataset_id": "lake"}],
        }

    def rebuild(self, topic: str | None = None, **changes: Any):
        return rebuild_replay(
            self.record | changes,
            [DATASET],
            self.bundle,
            REVISION,
            stages=self.stages,
            topic=topic,
        )

    def test_each_batch_keeps_its_question_and_passages(self):
        inputs, calls = self.rebuild()
        river, lake = map(passage, self.bundle.documents)
        self.assertEqual([("river", river), ("湖泊", lake)], inputs)
        self.assertEqual(
            [
                {"query": "湖泊", "passages": [lake]},
                {"query": "river", "passages": [river]},
            ],
            calls,
        )
        self.assertEqual(
            self.record,
            validate_replay(self.record, [DATASET], REVISION, MANIFEST),
        )

    def test_a_passage_has_the_format_that_the_card_showed(self):
        source = _dataset()
        source["resources"][0].update(
            id=RESOURCE_UUID,
            url="https://example.test/rain.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet",
        )
        built = SealedCatalogFixture(
            [source], files={UUID_1: [resource_enrichment()]}
        )
        self.addCleanup(built.close)
        row = built.bundle.documents[0]
        self.assertEqual(("CSV",), row["resource_formats"])
        # A catalog of recipe 6 still has the other format.
        row = {**row, "resource_formats": ("XLSX",)}
        bundle = replace(built.bundle, documents=(row,))
        fields = card_fields(
            row,
            bundle.condition_metadata[UUID_1],
            bundle.display[UUID_1],
            wanted_formats={"CSV"},
            interval=None,
        )
        self.assertEqual(["CSV"], fields["resource_formats"])
        text = passage({**row, **fields})
        record = replay("rain", bundle.manifest_sha256, bundle)
        record["inputs"][0]["passage_sha256"] = text_sha256(text)
        self.stages["rerank"] = [{"dataset_id": UUID_1}]
        inputs, _ = rebuild_replay(
            record,
            [UUID_1],
            bundle,
            REVISION,
            stages=self.stages,
            topic=None,
        )
        self.assertEqual([("rain", text)], inputs)

    def test_a_replay_must_match_the_recorded_catalog_and_model(self):
        for field, value in (
            ("model_id", "other"),
            ("model_revision", "f" * 40),
            ("bundle_id", "b" * 64),
            ("catalog_manifest_sha256", "c" * 64),
            ("prompt_sha256", "d" * 64),
            ("model_sha256", "e" * 64),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.rebuild(**{field: value})
        self.bundle.documents.pop()
        with self.assertRaisesRegex(ValueError, "catalog_dataset"):
            self.rebuild()
        self.bundle.documents[0]["title"] = "Changed"
        self.stages["rerank"].pop()
        with self.assertRaisesRegex(ValueError, "passage_sha256"):
            self.rebuild(
                inputs=self.record["inputs"][:1],
                queries=self.record["queries"][:1],
                calls=[[0]],
            )

    def test_another_version_is_kept_but_not_rebuilt(self):
        # During a release, the website and the API can differ.
        for version in (PASSAGE_VERSION - 1, PASSAGE_VERSION + 1):
            other = self.record | {"passage_version": version}
            self.assertEqual(
                other, validate_replay(other, [DATASET], REVISION, MANIFEST)
            )
            with self.assertRaisesRegex(ValueError, "^passage_version$"):
                self.rebuild(passage_version=version)

    def test_the_topic_or_a_ranking_query_or_neither_chose_the_names(self):
        names = [
            "daily depth.csv",
            "weekly river flow.csv",
            "湖泊水溫.csv",
            "monthly mean air pressure.csv",
        ]
        row = self.bundle.documents[0]
        row.update(title="Survey", notes="", resource_context=[])
        files = [
            {"id": name, "name": name, "description": ""} for name in names
        ]
        first, second = self.record["inputs"]
        for hint, name in (
            ("湖泊", "湖泊水溫.csv"),
            ("river", "weekly river flow.csv"),
            ("", "monthly mean air pressure.csv"),
        ):
            with self.subTest(hint=hint):
                text = passage(_card(row, names, topic=hint))
                self.assertIn(f"\nResource: {name} · ", text)
                entries = [
                    first | {"passage_sha256": text_sha256(text)},
                    second,
                ]
                self.bundle.display = {DATASET: {"resources": files}}
                # The search joins the characters of this topic, too.
                inputs, _ = self.rebuild("湖 泊", inputs=entries)
                self.assertEqual(("river", text), inputs[0])
                # The translation can choose names even for the first batch.
                if hint == "湖泊":
                    inputs, _ = self.rebuild("rain", inputs=entries)
                    self.assertEqual(("river", text), inputs[0])
                self.bundle.display = {}
                with self.assertRaisesRegex(ValueError, "passage_sha256"):
                    self.rebuild("湖 泊", inputs=entries)

    def test_incomplete_evidence_is_distinct_from_bad_data(self):
        first, second = self.record["inputs"]
        for changes in (
            {"inputs": [], "calls": []},
            {"inputs": [first], "calls": [[0]]},
        ):
            with self.assertRaises(ReplayCoverageError):
                self.rebuild(**changes)
        with self.assertRaises(ReplayCoverageError):
            validate_replay(self.record, ["other"], REVISION, MANIFEST)
        with self.assertRaises(ReplayCoverageError):
            validate_replay(
                self.record | {"inputs": [first], "calls": [[0]]},
                [DATASET],
                REVISION,
                MANIFEST,
            )
        for inputs in (
            [first, None],
            [first, {**second, "query_index": 2}],
            [first, {**second, "extra": "data"}],
            [first, {**second, "dataset_id": DATASET}],
        ):
            with self.assertRaises(ValueError) as caught:
                self.rebuild(inputs=inputs)
            self.assertNotIsInstance(caught.exception, ReplayCoverageError)
        with self.assertRaisesRegex(ValueError, "dataset ID"):
            self.rebuild(inputs=[first, {**second, "dataset_id": 2}])

    def test_the_website_rejects_corrupt_evidence_before_rebuilding(self):
        first, second = self.record["queries"]
        for changes in (
            {"queries": [first, {"sha256": second["sha256"]}]},
            {"queries": [first, {**second, "text": "other"}]},
            {"queries": [first, first]},
            {"release_id": "other"},
            {"model_sha256": "z" * 64},
            {"prompt_sha256": "z" * 64},
            {"catalog_manifest_sha256": "d" * 64},
            {"extra": "data"},
            {"calls": [[0, 1]]},
            {"release_revision": "z" * 40},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_replay(self.record | changes, [], REVISION, MANIFEST)
        short = self.record | {"release_revision": "a" * 39}
        with self.assertRaises(ValueError):
            validate_replay(short, [], short["release_revision"], MANIFEST)

    def test_a_catalog_cannot_be_replaced_by_one_with_the_same_passages(self):
        self.bundle.bundle_id = "b" * 64
        with self.assertRaisesRegex(ValueError, "catalog_identity"):
            self.rebuild()
        self.bundle.bundle_id = self.record["bundle_id"]
        self.bundle.manifest_sha256 = "c" * 64
        with self.assertRaisesRegex(ValueError, "catalog_identity"):
            self.rebuild()


class PassageTests(unittest.TestCase):
    def test_a_dataset_with_only_a_title_shows_two_file_names(self):
        row = {**result(1, 1.0), "title": "River", "notes": "River"}
        names = [
            "data.csv",
            "River_2019_water_temperature.csv",
            "daily depth",
            "level 2020",
        ]
        self.assertEqual(
            "Title: River\n"
            "Resource: 2019_water_temperature.csv · daily depth\n"
            "Formats: CSV, PDF\n"
            "Tags: 氣候, 臺灣\n"
            "Organization: 研究機構 1\n"
            "Description: River",
            passage(_card(row, names)),
        )

    def test_the_names_on_a_card_stand_before_its_preview(self):
        row = {**result(1, 1.0), "title": "River", "notes": ""}
        # The card shows no address, so it names the file instead.
        row["resource_context"] = [
            csv_context(row["url"], RESOURCE_UUID, "a", ["www.example.test"])
        ]
        self.assertIn(
            "Title: River\n"
            "Resource: daily depth.csv\n"
            "Resource: a (CSV)\n"
            "CSV columns: www.example.test\n",
            passage(_card(row, ["daily depth.csv"])),
        )

    def test_a_dataset_with_other_text_keeps_its_passage(self):
        text = "Monthly water levels."
        plain = {**result(1, 1.0), "title": "River", "notes": ""}
        table = csv_context(plain["url"], RESOURCE_UUID, "a", ["level"])
        for fields, shown in (
            ({"notes": text}, {}),
            ({}, {"remarks": text}),
            ({}, {"process_step": text}),
            ({}, {"description": text}),
            ({"resource_context": [table]}, {}),
            ({"resource_context": _pdf_card(text)["resource_context"]}, {}),
        ):
            with self.subTest(fields=fields, shown=shown):
                row = plain | fields
                card = _card(row, ["daily depth.csv"], **shown)
                self.assertEqual(passage(row), passage(card))

    def test_the_reranker_reads_these_fields_of_a_dataset(self):
        card = {
            "title": "title",
            "notes": "n" * 20000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["PDF"],
            "resource_context": [],
        }
        self.assertEqual(
            passage(card),
            (
                "Title: title\n"
                "Formats: PDF\n"
                "Tags: tag\n"
                "Organization: org\n"
                "Description: " + "n" * 20000
            )[:8192],
        )

    def test_grounded_resource_content_precedes_long_metadata_notes(self):
        card = {
            "title": "title",
            "notes": "metadata " * 4000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["CSV", "PDF"],
            "resource_context": [
                {
                    "resource_id": "00000000-0000-0000-0000-000000000001",
                    "name": "Observation table",
                    "format": "CSV",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000001"
                    ),
                    "columns": ["station", "water temperature"],
                    "excerpt": "",
                },
                {
                    "resource_id": "00000000-0000-0000-0000-000000000002",
                    "name": "Observation report",
                    "format": "PDF",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000002"
                    ),
                    "columns": [],
                    "excerpt": "Measured coastal water temperature.",
                },
            ],
        }
        text = passage(card)
        self.assertEqual(len(text), MAX_PASSAGE_CHARS)
        self.assertLess(text.index("CSV columns:"), text.index("Description:"))
        self.assertLess(text.index("PDF excerpt:"), text.index("Description:"))
        self.assertIn("station, water temperature", text)
        self.assertIn("Measured coastal water temperature.", text)
        self.assertNotIn("https://", text)
        self.assertNotIn("00000000-", text)
