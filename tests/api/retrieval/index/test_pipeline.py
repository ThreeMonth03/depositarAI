"""Check how the index combines the two forms of recall."""

import unittest
from datetime import date
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.api.retrieval import index, pipeline
from depositarai.api.retrieval.results import ValidatedSearch
from tests.support.dataset_fixtures import (
    CONDITIONS,
    IDS,
    condition_document,
    evidence_document,
    formats,
    report,
    resource,
)
from tests.support.recall_fixture import RecordingIndex


class IndexPipelineTests(unittest.TestCase):
    def test_the_worker_refuses_a_reply_for_a_different_catalog(self):
        settings = SimpleNamespace(manifest_sha256="b" * 64)
        bundle = SimpleNamespace(
            manifest_sha256="a" * 64, condition_metadata={}
        )
        with (
            patch.object(index, "sealed_bundle", return_value=bundle),
            patch.object(index, "IndexClient"),
            patch.object(
                pipeline,
                "retrieve_with_embedding",
                return_value=([], {}, False),
            ),
            self.assertRaises(ValueError),
        ):
            index.retrieve_from_index(
                {
                    "query": "water",
                    "top_k": 1,
                    "conditions": {},
                    "withdrawn": [],
                },
                settings,
            )

    def test_empty_time_format_and_combined_searches_use_the_same_pipeline(
        self,
    ):
        row = report("氣候", count=1)["results"][0]
        context = {
            "resource_id": IDS[1],
            "name": "Observations",
            "format": "CSV",
            "url": row["url"] + "/resource/" + IDS[1],
            "columns": ["temperature", "precipitation"],
            "excerpt": "",
        }
        row["resource_context"] = (
            MappingProxyType(
                {**context, "columns": tuple(context["columns"])}
            ),
        )
        for field in ("tags", "groups", "resource_formats"):
            row[field] = tuple(row[field])
        row = MappingProxyType(row)
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={
                row["dataset_id"]: condition_document("2020", "2025")
            },
        )
        for conditions in (
            {},
            CONDITIONS,
            {"formats": formats(["CSV"])},
            {**CONDITIONS, "formats": formats(["CSV"], exclude=["ZIP"])},
        ):
            client = RecordingIndex(
                [row], lambda query, branch: [row["dataset_id"]]
            )

            with (
                self.subTest(conditions=conditions),
                patch.object(index, "sealed_bundle", return_value=bundle),
                patch.object(
                    index, "catalog_display_metadata", return_value={}
                ),
                patch.object(index, "IndexClient", return_value=client),
            ):
                result = index.retrieve_from_index(
                    {
                        "query": "氣候",
                        "top_k": 1,
                        "conditions": conditions,
                        "withdrawn": [],
                    },
                    index.Settings(
                        "development", "b" * 64, Path("/catalog"), Path("key")
                    ),
                )
                found = ValidatedSearch.from_report(
                    "氣候",
                    result,
                    conditions=conditions,
                    manifest_sha256="b" * 64,
                    maximum=1,
                )
                self.assertEqual(
                    [row["dataset_id"]], [r["dataset_id"] for r in found.rows]
                )
                self.assertCountEqual(
                    [
                        ("embed", ("氣候",)),
                        ("lexical", "氣候", conditions),
                        ("vector", "氣候", conditions, 0.0),
                    ],
                    client.calls,
                )
                self.assertEqual(
                    ["opensearch-bm25", "opensearch-knn"],
                    found.rows[0]["searchers"],
                )
                self.assertEqual(
                    found.cards()[0]["resource_context"], [context]
                )
                observed = result["results"][0]
                for field in ("tags", "groups", "resource_formats"):
                    self.assertIs(type(observed[field]), list)
                    self.assertEqual(observed[field], list(row[field]))
                    observed[field].append("changed after retrieval")
                    self.assertEqual(tuple(observed[field][:-1]), row[field])
                observed["resource_context"][0]["columns"].clear()
                self.assertEqual(
                    row["resource_context"][0]["columns"],
                    tuple(context["columns"]),
                )
                self.assertEqual(
                    found.cards()[0]["resource_context"], [context]
                )

    def test_alternates_search_both_branches_and_add_their_hits(self):
        # The Chinese row is found only by the Chinese form's keywords.
        rows = report("air quality", count=2)["results"]
        rows[1].update(title="空氣品質監測", notes="測站逐時空氣品質。")
        for value in rows:
            value["resource_context"] = ()
        by_id = {
            value["dataset_id"]: MappingProxyType(value) for value in rows
        }
        bundle = SimpleNamespace(
            manifest_sha256="b" * 64,
            condition_metadata={key: condition_document() for key in by_id},
        )

        def hits(query, branch):
            if query == "空氣品質":
                return [rows[1]["dataset_id"]] if branch == "lexical" else []
            return [rows[0]["dataset_id"]]

        client = RecordingIndex(rows, hits)
        with (
            patch.object(index, "sealed_bundle", return_value=bundle),
            patch.object(index, "catalog_display_metadata", return_value={}),
            patch.object(index, "IndexClient", return_value=client),
        ):
            result = index.retrieve_from_index(
                {
                    "query": "air☀️quality",
                    "top_k": 20,
                    "conditions": {},
                    "withdrawn": [],
                    "alternates": ["空氣品質"],
                },
                SimpleNamespace(
                    bundle_path=Path("/catalog"), manifest_sha256="b" * 64
                ),
            )
        self.assertCountEqual(
            [
                ("embed", ("air quality", "空氣品質")),
                ("lexical", "air quality", {}),
                ("vector", "air quality", {}, 0.0),
                ("lexical", "空氣品質", {}),
                ("vector", "空氣品質", {}, 1.0),
            ],
            client.calls,
        )
        # The envelope still identifies the user's own query.
        found = ValidatedSearch.from_report(
            "air quality",
            result,
            conditions={},
            manifest_sha256="b" * 64,
            maximum=20,
        )
        self.assertEqual(
            [rows[0]["dataset_id"], rows[1]["dataset_id"]],
            [value["dataset_id"] for value in found.rows],
        )
        self.assertEqual(
            [["opensearch-bm25", "opensearch-knn"], ["opensearch-bm25"]],
            [value["searchers"] for value in found.rows],
        )


def test_the_search_gets_the_datasets_that_its_filters_need(monkeypatch):
    """The formats we worked out, and the periods that only a title names."""
    rows = report("空拍", count=4)["results"]
    pictures, tables, titled, dated = (row["dataset_id"] for row in rows)
    bundle = SimpleNamespace(
        documents=rows,
        manifest_sha256="b" * 64,
        condition_metadata={
            pictures: evidence_document(resource(declared="PNG")),
            tables: evidence_document(resource(declared="CSV")),
            titled: condition_document(title=("2024", "2024")),
            dated: condition_document("2024", "2024", title=("2024", "2024")),
        },
    )
    sent = []

    class Client(index.IndexClient):
        def __init__(self, bundle, _excluded):
            self.by_id = {row["dataset_id"]: row for row in bundle.documents}

    def recall(client, *_, **kwargs):
        sent.append((client.format_keys, client.title_periods))
        return [], {}, False

    monkeypatch.setattr(index, "IndexClient", Client)
    monkeypatch.setattr(index, "sealed_bundle", lambda _: bundle)
    monkeypatch.setattr(pipeline, "retrieve_with_embedding", recall)
    settings = Mock(manifest_sha256="b" * 64)
    payload = {"query": "空拍", "top_k": 5, "withdrawn": []}
    for wanted in (
        {},
        {"formats": formats(["PNG"], exclude=["CSV"])},
        CONDITIONS,
    ):
        index.retrieve_from_index({**payload, "conditions": wanted}, settings)
    assert sent[:2] == [(None, None), ({"PNG": [pictures]}, None)]
    assert sent[2][0] is None
    assert sent[2][1] == {
        titled: (date(2024, 1, 1).toordinal(), date(2024, 12, 31).toordinal())
    }
