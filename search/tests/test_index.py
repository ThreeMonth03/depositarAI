"""Native read boundary; no live server, models or Haystack required."""

import copy
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import patch

from search import eligibility
from search.api.retrieval import index
from search.api.shared import backend
from search.api.shared.stages import capture_stages
from search.api.retrieval.results import ValidatedSearch
from search.catalog import embedding
from search.catalog.build import builder
from search.catalog.bundle import CatalogBundle
from search.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
)
from search.planning import index_filters
from search.tests.fixtures import IDS, CONDITIONS, report
from search.tests.fixtures import condition_document, formats
from search.tests.language_fixture import language_bundle, language_report
from search.planning.conditions import classify_parts
from search.planning.predicates import project
from search.tests.sealed_catalog_fixture import evaluate

INDEX = "fess.20260917120000"


class IndexBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.doc = {
            "dataset_id": IDS[0],
            "url": "https://data.depositar.io/dataset/a",
            "role": ["Rdepositar_search"],
            "label": ["catalog"],
            "virtual_host": ["catalog"],
            "resource_context": [],
        }
        self.bundle = SimpleNamespace(
            documents=[self.doc],
            bundle_id="a" * 64,
            manifest_sha256="b" * 64,
            expected_inventory_entries=[(self.doc["url"], "a" * 64, "c" * 64)],
            condition_metadata={IDS[0]: condition_document("2025", "2025")},
        )
        self.source = {
            **self.doc,
            "depositar_document_sha256": "c" * 64,
            index_filters.FIELD: index_filters.metadata(
                self.bundle.condition_metadata[IDS[0]], "a" * 64
            ),
        }
        self.response = {
            "timed_out": False,
            "_shards": {"total": 5, "successful": 5, "failed": 0},
            "hits": {
                "hits": [
                    {
                        "_index": "fess.20260917120000",
                        "_score": 1.0,
                        "_source": self.source,
                    }
                ]
            },
        }

    def check_hits(self, response):
        return index.validate_hits(
            response, self.bundle, "fess.20260917120000", CONDITIONS, set()
        )

    def test_valid_native_hit_and_unknown_are_retained(self):
        self.assertEqual(self.check_hits(self.response), [(IDS[0], 1.0)])
        self.bundle.condition_metadata[IDS[0]] = condition_document(None, None)
        self.source[index_filters.FIELD] = index_filters.metadata(
            self.bundle.condition_metadata[IDS[0]], "a" * 64
        )
        self.assertEqual(len(self.check_hits(self.response)), 1)

    def test_trace_observes_prefilter_disagreement_without_returning_hit(self):
        self.bundle.condition_metadata[IDS[0]] = condition_document(
            "1995", "1995"
        )
        self.source[index_filters.FIELD] = index_filters.metadata(
            self.bundle.condition_metadata[IDS[0]], "a" * 64
        )
        with capture_stages(True) as trace, self.assertRaises(ValueError):
            self.check_hits(self.response)
        stages = trace.turn_data()
        self.assertEqual({IDS[0]: "outside"}, stages["index_filter"])
        self.assertEqual("index_filter", stages["first_recall_failure"])
        self.assertEqual("failed", stages["status"]["index_filter"])

    def test_partial_results_are_errors_even_with_valid_hits(self):
        for key, value in (
            ("timed_out", True),
            ("terminated_early", True),
            ("_shards", {"total": 5, "successful": 4, "failed": 1}),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check_hits({**self.response, key: value})

    def test_hit_identity_projection_and_acl_drift_are_rejected(self):
        for field, value in (
            ("url", "https://evil.invalid"),
            ("role", ["admin"]),
            ("depositar_document_sha256", "0" * 64),
            ("resource_context", None),
            (index_filters.FIELD, {}),
        ):
            changed = copy.deepcopy(self.response)
            changed["hits"]["hits"][0]["_source"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check_hits(changed)

    def test_resource_context_must_match_sealed_document(
        self,
    ):
        context = {
            "resource_id": IDS[1],
            "name": "Water measurements",
            "format": "CSV",
            "url": self.doc["url"] + "/resource/" + IDS[1],
            "columns": ["station", "temperature"],
            "excerpt": "",
        }
        self.doc["resource_context"] = [context]
        for value in ([], [{**context, "columns": ["invented"]}], None):
            changed = copy.deepcopy(self.response)
            changed["hits"]["hits"][0]["_source"]["resource_context"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.check_hits(changed)
        changed = copy.deepcopy(self.response)
        del changed["hits"]["hits"][0]["_source"]["resource_context"]
        with self.assertRaises(ValueError):
            self.check_hits(changed)
        self.source["resource_context"] = [copy.deepcopy(context)]
        self.assertEqual(self.check_hits(self.response), [(IDS[0], 1.0)])

    def test_native_query_requests_sealed_resource_context(
        self,
    ):
        client = index.IndexClient.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.binding = {"index": "fess.20260917120000"}
        client.origin = "https://opensearch-search:9200"
        client.transport = object()
        client.withdrawn = frozenset()
        with (
            patch.object(index, "read_secret", return_value="fixture"),
            patch.object(
                client, "json_request", return_value=self.response
            ) as send,
        ):
            self.assertEqual(
                client.retrieve("氣候", CONDITIONS, "lexical", None),
                [(IDS[0], 1.0)],
            )
        self.assertIn("resource_context", send.call_args.args[2]["_source"])

    def test_wrong_physical_index_duplicates_and_nonfinite_scores_rejected(
        self,
    ):
        for field, value in (
            ("_index", "fess.other"),
            ("_score", float("nan")),
        ):
            changed = copy.deepcopy(self.response)
            changed["hits"]["hits"][0][field] = value
            with self.assertRaises(ValueError):
                self.check_hits(changed)
        changed = copy.deepcopy(self.response)
        changed["hits"]["hits"] *= 2
        with self.assertRaises(ValueError):
            self.check_hits(changed)

    def test_known_outside_fails_instead_of_being_silently_dropped(self):
        self.bundle.condition_metadata[IDS[0]] = condition_document(
            "2000", "2000"
        )
        self.source[index_filters.FIELD] = index_filters.metadata(
            self.bundle.condition_metadata[IDS[0]], "a" * 64
        )
        with self.assertRaises(ValueError):
            self.check_hits(self.response)

    def test_report_binds_query_manifest_conditions_and_backend(self):
        value = report("氣候", conditions=CONDITIONS)
        self.assertEqual(
            len(
                ValidatedSearch.from_report(
                    "氣候",
                    value,
                    conditions=CONDITIONS,
                    manifest_sha256="b" * 64,
                    maximum=20,
                ).rows
            ),
            5,
        )
        for field, replacement in (
            ("conditions", {}),
            ("manifest_sha256", "a" * 64),
            ("ranking", "fess-rrf"),
            ("query_sha256", "0" * 64),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                ValidatedSearch.from_report(
                    "氣候",
                    {**value, field: replacement},
                    conditions=CONDITIONS,
                    manifest_sha256="b" * 64,
                    maximum=20,
                )

    def test_report_count_duplicates_and_provenance_rejected(self):
        value = report("氣候", conditions=CONDITIONS)
        with self.assertRaises(ValueError):
            ValidatedSearch.from_report(
                "氣候",
                value,
                conditions=CONDITIONS,
                manifest_sha256="b" * 64,
                maximum=1,
            )
        for rows in (
            [value["results"][0]] * 2,
            [
                {**row, "searchers": ["default"]}
                for row in report("氣候")["results"]
            ],
            list(reversed(value["results"])),
        ):
            with self.assertRaises(ValueError):
                ValidatedSearch.from_report(
                    "氣候",
                    {**value, "results": rows},
                    conditions=CONDITIONS,
                    manifest_sha256="b" * 64,
                    maximum=20,
                )

    def test_binding_is_bounded_owned_file_not_user_chosen_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "binding"
            value = {
                "index": "fess.20260917120000",
                "manifest_sha256": "b" * 64,
                "bundle_id": "a" * 64,
                "projection_schema": index_filters.VERSION,
            }
            path.write_text(json.dumps(value))
            path.chmod(0o600)
            self.assertEqual(index.load_binding(path, self.bundle), value)
            for physical in ("fess.search", "*", "fess.20260917120000/_bulk"):
                path.write_text(json.dumps({**value, "index": physical}))
                with self.assertRaises(ValueError):
                    index.load_binding(path, self.bundle)
            path.write_text("x" * 4097)
            with self.assertRaises(ValueError):
                index.load_binding(path, self.bundle)

    def test_invalid_alternates_cannot_reach_network(self):
        payload = {
            "query": "air quality",
            "top_k": 5,
            "conditions": {},
            "withdrawn": [],
        }
        with patch.object(index, "IndexClient") as client:
            for alternates in (
                "空氣品質",
                ["空氣品質"] * 2,
                ["空氣品質", "PM2 5", "AQI", "air pollution"],
                ["PM2.5"],
                ["air quality"],
                [1],
                [""],
                ["空氣\u200b品質"],
            ):
                with (
                    self.subTest(alternates=alternates),
                    self.assertRaises(ValueError),
                ):
                    index.search({**payload, "alternates": alternates}, None)
            client.assert_not_called()
        self.assertEqual(
            ["空氣品質", "PM2 5"],
            index.alternate_queries(["空氣品質", "PM2 5"], "air quality"),
        )

    def test_invalid_payload_cannot_reach_network(self):
        with patch.object(index, "IndexClient") as client:
            for payload in (
                {},
                {"query": "氣候", "top_k": True, "conditions": CONDITIONS},
                {
                    "query": "氣候",
                    "top_k": 5,
                    "conditions": {"bbox": [0, 0, 1, 1]},
                },
            ):
                with self.assertRaises(ValueError):
                    index.search(payload, None)
            client.assert_not_called()

    def test_embedding_identity_cpu_and_no_truncation(self):
        client = index.IndexClient.__new__(index.IndexClient)
        client.embedding_transport = object()
        client.embedding_origin = "http://172.18.0.2:11434"
        tags = {
            "models": [
                {"name": embedding.MODEL, "digest": embedding.MODEL_DIGEST}
            ]
        }
        vectors = [[1.0] * 768, [0.5] * 768]
        with patch.object(
            client,
            "json_request",
            side_effect=[
                tags,
                {"model": embedding.MODEL, "embeddings": vectors},
            ],
        ) as send:
            # Embed each distinct prompt once and keep all ranking forms.
            results = client.embed(["水質", "water quality", "  水質 "])
            self.assertEqual([vectors[0], vectors[1], vectors[0]], results)
            self.assertIsNot(results[0], results[2])
            payload = send.call_args.args[2]
            self.assertEqual(
                [
                    "task: search result | query: 水質",
                    "task: search result | query: water quality",
                ],
                payload["input"],
            )
            self.assertIs(payload["truncate"], False)
            self.assertEqual(payload["options"]["num_gpu"], 0)
        with patch.object(
            client,
            "json_request",
            side_effect=[
                tags,
                {"model": embedding.MODEL, "embeddings": vectors[:1]},
            ],
        ):
            with self.assertRaises(ValueError):
                client.embed(["水質", "water quality"])
        with patch.object(
            client, "json_request", return_value={"models": []}
        ) as send:
            with self.assertRaises(ValueError):
                client.embed(["水質"])
            self.assertEqual(send.call_count, 1)

    def test_embedding_transport_uses_the_remaining_retrieval_deadline(self):
        client = index.IndexClient.__new__(index.IndexClient)
        client.embedding_origin = "http://embedding.example.test"
        clock = [0.0]
        bounds = []

        def send(request, *, timeout, max_bytes):
            bounds.append(timeout)
            self.assertEqual(2 * 1024**2, max_bytes)
            if request.url.endswith("/api/tags"):
                clock[0] += 2.5
                value = {
                    "models": [
                        {
                            "name": embedding.MODEL,
                            "digest": embedding.MODEL_DIGEST,
                        }
                    ]
                }
            else:
                value = {"model": embedding.MODEL, "embeddings": [[1.0] * 768]}
            return SimpleNamespace(
                status=200, url=request.url, body=json.dumps(value).encode()
            )

        client.embedding_transport = SimpleNamespace(send=send)
        with patch.object(
            backend, "time", SimpleNamespace(monotonic=lambda: clock[0])
        ):
            deadline = backend.CallDeadline(3)
            self.assertEqual(
                [[1.0] * 768], deadline.run(client.embed, ["水質"])
            )
            self.assertEqual([3, 0.5], bounds)
            bounds.clear()
            with self.assertRaises(backend.BackendTimeout):
                backend.CallDeadline(2).run(client.embed, ["水質"])
            self.assertEqual([2], bounds)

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
            retrieve_with_embedding=lambda *_args: (fused, branches)
        )
        client = SimpleNamespace(by_id=by_id)
        with (
            patch.object(index, "IndexClient", return_value=client),
            patch.dict(
                sys.modules, {"search.api.retrieval.pipeline": pipeline}
            ),
        ):
            result = index.search(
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


class WithdrawnRecallTests(unittest.TestCase):
    """Both recall branches exclude withdrawn datasets in the index query.

    A stand-in OpenSearch applies each request's own filters to forty
    ranked documents and returns the best ``size`` that pass, as an
    efficient kNN filter and the outer filter do.
    """

    def setUp(self):
        documents, metadata, self.indexed = [], {}, []
        for number in range(1, 41):
            identifier = f"00000000-0000-4000-8000-{number:012d}"
            url = f"https://data.depositar.io/dataset/ranked-{number}"
            documents.append(
                {
                    "dataset_id": identifier,
                    "url": url,
                    "role": [CATALOG_SEARCH_ROLE],
                    "label": [CATALOG_LABEL],
                    "virtual_host": [CATALOG_VIRTUAL_HOST],
                    "resource_context": [],
                }
            )
            metadata[identifier] = condition_document("2025", "2025")
            projected = index_filters.metadata(metadata[identifier], "a" * 64)
            fields = {
                index_filters.FIELD + "." + key: value
                for key, value in projected.items()
            }
            source = {
                **documents[-1],
                "depositar_document_sha256": "c" * 64,
                index_filters.FIELD: projected,
            }
            flat = {
                "url": url,
                "role": CATALOG_SEARCH_ROLE,
                "label": CATALOG_LABEL,
                "virtual_host": CATALOG_VIRTUAL_HOST,
                **fields,
            }
            self.indexed.append((flat, source))
        self.bundle = SimpleNamespace(
            documents=documents,
            bundle_id="a" * 64,
            manifest_sha256="b" * 64,
            expected_inventory_entries=[
                (row["url"], "a" * 64, "c" * 64) for row in documents
            ],
            condition_metadata=metadata,
        )
        self.ids = [row["dataset_id"] for row in documents]

    def opensearch(self, _transport, _url, body, *, authorization):
        outer = body["query"]["bool"]["filter"][0]
        nested = body["query"]["bool"]["must"][0].get("nested")
        inner = (
            nested["query"]["knn"][index_filters.VECTOR_FIELD]["filter"]
            if nested
            else outer
        )
        passed = [
            source
            for flat, source in self.indexed
            if evaluate(inner, flat) and evaluate(outer, flat)
        ]
        return self.response(passed[: body["size"]])

    @staticmethod
    def response(sources):
        return {
            "timed_out": False,
            "_shards": {"total": 1, "successful": 1, "failed": 0},
            "hits": {
                "hits": [
                    {"_index": INDEX, "_score": 1.0 / rank, "_source": source}
                    for rank, source in enumerate(sources, 1)
                ]
            },
        }

    def client(self, withdrawn):
        client = index.IndexClient.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.binding = {"index": INDEX}
        client.origin = "https://opensearch-search:9200"
        client.transport = object()
        client.withdrawn = frozenset(withdrawn)
        return client

    def recall(self, client, branch):
        vector = [0.1] * 768 if branch == "vector" else None
        with (
            patch.object(index, "read_secret", return_value="fixture"),
            patch.object(client, "json_request", side_effect=self.opensearch),
        ):
            hits = client.retrieve("氣候", {}, branch, vector)
        return [identifier for identifier, _ in hits]

    def test_withdrawn_top_documents_leave_every_slot_to_eligible_ones(self):
        # The twenty best-ranked documents fill a whole request.
        client = self.client(self.ids[:20])
        for branch in ("lexical", "vector"):
            with self.subTest(branch=branch):
                self.assertEqual(self.ids[20:], self.recall(client, branch))

    def test_ids_outside_the_bundle_change_nothing(self):
        stranger = "00000000-0000-4000-8000-999999999999"
        for withdrawn in ((), (stranger,)):
            with self.subTest(withdrawn=withdrawn):
                self.assertEqual(
                    self.ids[:20],
                    self.recall(self.client(withdrawn), "lexical"),
                )

    def test_a_withdrawn_hit_fails_instead_of_being_dropped(self):
        response = self.response([source for _, source in self.indexed[:3]])
        with self.assertRaises(ValueError):
            index.validate_hits(
                response, self.bundle, INDEX, {}, frozenset(self.ids[1:2])
            )
        self.assertEqual(
            self.ids[:3],
            [
                identifier
                for identifier, _ in index.validate_hits(
                    response, self.bundle, INDEX, {}, frozenset()
                )
            ],
        )

    def test_a_full_withdrawal_list_fits_one_worker_request(self):
        withdrawn = [
            f"00000000-0000-4000-8000-{n:012d}"
            for n in range(eligibility.MAX_DATASETS)
        ]
        encoded = backend._bounded(
            {
                "query": "氣候",
                "top_k": 20,
                "conditions": {},
                "withdrawn": withdrawn,
            }
        )
        self.assertLess(len(encoded), backend.MAX_WORKER_BYTES)
        self.assertEqual(
            eligibility.MAX_DATASETS, len(index.withdrawn_ids(withdrawn))
        )

    def test_search_passes_valid_withdrawn_ids_to_the_index_client(self):
        payload = {
            "query": "氣候",
            "top_k": 5,
            "conditions": {},
            "withdrawn": [self.ids[1], self.ids[0]],
        }
        settings = SimpleNamespace(
            bundle_path=Path("/catalog"), manifest_sha256="b" * 64
        )
        with (
            patch.object(index, "sealed_bundle", return_value=self.bundle),
            patch.object(
                index, "IndexClient", side_effect=RuntimeError
            ) as client,
        ):
            with self.assertRaises(RuntimeError):
                index.search(payload, settings)
            client.assert_called_once_with(
                self.bundle, frozenset(self.ids[:2])
            )
            client.reset_mock()
            for withdrawn in (
                None,
                (self.ids[0],),
                [self.ids[0]] * 2,
                [self.ids[0][:-1] + "A"],
                [1],
                ["00000000-0000-4000-8000-%012d" % n for n in range(10001)],
            ):
                with (
                    self.subTest(withdrawn=str(withdrawn)[:60]),
                    self.assertRaises(ValueError),
                ):
                    index.search({**payload, "withdrawn": withdrawn}, settings)
            with self.assertRaises(ValueError):
                index.search(
                    {k: v for k, v in payload.items() if k != "withdrawn"},
                    settings,
                )
            client.assert_not_called()


class LanguageIndexTests(unittest.TestCase):
    def test_cards_keep_published_and_inferred_language_separate(self):
        built = language_bundle()
        self.addCleanup(built.close)
        payload = {
            "query": "水質資料",
            "top_k": 8,
            "conditions": {},
            "withdrawn": [],
        }
        found = ValidatedSearch.from_report(
            payload["query"],
            language_report(built, payload),
            conditions={},
            manifest_sha256=built.manifest_sha256,
            maximum=8,
        )
        self.assertEqual(
            [
                (None, "zho"),
                (["zho"], None),
                (["eng", "nld"], None),
                (None, None),
                (None, "eng"),
                (None, None),
                (None, None),
                (None, None),
            ],
            [
                (card.get("language"), card.get("inferred_language"))
                for card in found.cards()
            ],
        )

    def test_built_language_projection_and_api_cards(self):
        built = language_bundle()
        self.addCleanup(built.close)
        rows = built.bundle.condition_metadata
        chinese, declared, override, unknown, english, *mixed = rows
        self.assertEqual(
            ["zho", None, None, None, "eng", None, None, None],
            [row.get("inferred_language") for row in rows.values()],
        )
        self.assertEqual(
            {"zho", "eng", "nld"}, built.bundle.condition_values["language"]
        )
        for key, expected in (
            (declared, b'["zho"]'),
            (override, b'["eng","nld"]'),
        ):
            projected = index_filters.metadata(
                rows[key], built.bundle.bundle_id
            )
            self.assertEqual(
                expected,
                json.dumps(
                    projected["language"], separators=(",", ":")
                ).encode(),
            )
            self.assertIsNone(projected["inferred_language"])
        self.assertEqual([], project(rows[chinese])["language"])

        conditions = {"language": formats(["zho"], exclude=["nld"])}
        payload = {
            "query": "水質資料",
            "top_k": 8,
            "conditions": conditions,
            "withdrawn": [],
        }
        value = language_report(built, payload)
        found = ValidatedSearch.from_report(
            payload["query"],
            value,
            conditions=conditions,
            manifest_sha256=built.manifest_sha256,
            maximum=8,
        )
        self.assertEqual(
            [chinese, declared, unknown, *mixed],
            [row["dataset_id"] for row in found.rows],
        )
        for i, row in enumerate(found.cards()):
            parts = classify_parts(
                project(rows[row["dataset_id"]]), conditions
            )
            state = "match" if i < 2 else "unknown"
            self.assertEqual({"language": state}, parts)
            self.assertEqual(
                "zho" if i == 0 else None, row.get("inferred_language")
            )

        payload["conditions"] = {"language": formats(exclude=["zho"])}
        rows = language_report(built, payload)["results"]
        self.assertEqual(
            [override, unknown, english, *mixed],
            [row["dataset_id"] for row in rows],
        )


@unittest.skipUnless(
    importlib.util.find_spec("haystack"), "Pinned pipeline dependency"
)
class IndexPipelineTests(unittest.TestCase):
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
            calls = []

            class Client:
                by_id = {row["dataset_id"]: row}

                def embed(self, queries):
                    self.queries = queries
                    return [[1.0] * 768 for _ in queries]

                def retrieve(self, query, received_conditions, branch, vector):
                    calls.append((query, received_conditions, branch, vector))
                    return [(row["dataset_id"], 1.0)]

            with (
                self.subTest(conditions=conditions),
                patch.object(index, "sealed_bundle", return_value=bundle),
                patch.object(index, "IndexClient", return_value=Client()),
            ):
                result = index.search(
                    {
                        "query": "氣候",
                        "top_k": 1,
                        "conditions": conditions,
                        "withdrawn": [],
                    },
                    SimpleNamespace(
                        bundle_path=Path("/catalog"), manifest_sha256="b" * 64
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
                self.assertEqual(
                    [("氣候", "lexical"), ("氣候", "vector")],
                    [(call[0], call[2]) for call in calls],
                )
                self.assertTrue(all(call[1] == conditions for call in calls))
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
        calls = []

        class Client:
            def embed(self, queries):
                calls.append(("embed", tuple(queries)))
                return [[float(i)] * 768 for i in range(len(queries))]

            def retrieve(self, query, conditions, branch, vector):
                calls.append((query, branch, vector and vector[0]))
                if query == "空氣品質" and branch == "lexical":
                    return [(rows[1]["dataset_id"], 3.0)]
                return (
                    []
                    if query == "空氣品質"
                    else [(rows[0]["dataset_id"], 1.0)]
                )

        client = Client()
        client.by_id = by_id
        with (
            patch.object(index, "sealed_bundle", return_value=bundle),
            patch.object(index, "IndexClient", return_value=client),
        ):
            result = index.search(
                {
                    "query": "air quality",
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
                ("air quality", "lexical", None),
                ("air quality", "vector", 0.0),
                ("空氣品質", "lexical", None),
                ("空氣品質", "vector", 1.0),
            ],
            calls,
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
