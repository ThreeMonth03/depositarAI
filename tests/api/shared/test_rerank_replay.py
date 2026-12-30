"""Check what the reranker reads of a dataset."""

import unittest
from types import SimpleNamespace

from depositarai.api.retrieval.replay import rebuild_replay
from depositarai.api.retrieval.results import card_fields
from depositarai.api.shared.rerank_replay import (
    ReplayCoverageError,
    passage,
    validate_replay,
)
from depositarai.reranker.contract import MAX_PASSAGE_CHARS, text_sha256
from tests.support.catalog_bundle import UUID_1, _dataset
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
        "title": "title",
        "notes": "_" * 12 + " metadata " * 2000,
        "tags": [],
        "organization_title": "org",
        "resource_formats": ["PDF"],
        "resource_context": resources,
    }


class ReplayTests(unittest.TestCase):
    def setUp(self):
        first = {**_pdf_card("River"), "dataset_id": DATASET}
        second = {**_pdf_card("Lake"), "dataset_id": "lake"}
        self.bundle = SimpleNamespace(
            bundle_id="a" * 64,
            manifest_sha256=MANIFEST,
            documents=[first, second],
            condition_metadata={DATASET: {}, "lake": {}},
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

    def rebuild(self, **changes):
        return rebuild_replay(
            self.record | changes,
            [DATASET],
            self.bundle,
            REVISION,
            stages=self.stages,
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
        fields = card_fields(
            row,
            built.bundle.condition_metadata[UUID_1],
            built.bundle.display[UUID_1],
            wanted_formats={"CSV"},
            interval=None,
        )
        self.assertEqual(("XLSX",), row["resource_formats"])
        self.assertEqual(["CSV"], fields["resource_formats"])
        text = passage({**row, **fields})
        record = replay("rain", built.bundle.manifest_sha256, built.bundle)
        record["inputs"][0]["passage_sha256"] = text_sha256(text)
        self.stages["rerank"] = [{"dataset_id": UUID_1}]
        inputs, _ = rebuild_replay(
            record, [UUID_1], built.bundle, REVISION, stages=self.stages
        )
        self.assertEqual([("rain", text)], inputs)

    def test_a_replay_must_match_the_recorded_catalog_and_model(self):
        for field, value in (
            ("model_id", "other"),
            ("model_revision", "f" * 40),
            ("passage_version", 2),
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
