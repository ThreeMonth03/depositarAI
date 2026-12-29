"""Check the selection, normalization and sealing of file profiles."""

import json
from pathlib import Path
from unittest import mock

from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog.build import (
    builder,
    normalize,
    policy,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.layout import DOCUMENTS_NAME
from depositarai.conditions import index_fields
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)
from tests.support.enrichment import RESOURCE_UUID, resource_enrichment


class CatalogBundleTests(BundleFixture):
    def test_metadata_only_bundle_has_canonical_empty_resource_context(self):
        result = builder.build_bundle(
            self.write_jsonl([_dataset()]), self.output
        )
        path = Path(result["bundle_path"])
        self.assertEqual(
            "depositar-public-metadata-v3", result["manifest"]["bundle_format"]
        )
        self.assertEqual(
            [{"schema_version": 1, "dataset_id": UUID_1, "resources": []}],
            self.read_jsonl(path / "resource-context.v1.jsonl.gz"),
        )
        bundle = CatalogBundle.load(
            path, expected_manifest_sha256=result["manifest_sha256"]
        )
        self.assertEqual((), bundle.documents[0]["resource_context"])
        self.assertEqual(
            {
                "publisher": {"Research Lab"},
                "data_type": {"CSV"},
                "language": {"en", "zh_TW"},
                "licence": {"cc-by"},
                "file_access": {"available"},
            },
            bundle.condition_values,
        )
        projected = index_fields.metadata(
            bundle.condition_metadata[UUID_1], bundle.bundle_id
        )
        self.assertEqual(["Research Lab"], projected["publisher"])
        self.assertEqual(["CSV"], projected["data_type"])
        self.assertEqual(["en", "zh_TW"], projected["language"])

    def test_csv_columns_preserve_condition_metadata(
        self,
    ):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        dataset["notes"] = "Long metadata " * 3000
        # Existing discovery metadata can consume the complete content cap.
        dataset["tags"] = [
            {"name": "tag%d " % number + "x" * 500} for number in range(128)
        ]
        entry = resource_enrichment(
            columns=["unique_station_measurement", "rainfall_mm"]
        )
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        path = Path(result["bundle_path"])
        document = self.read_jsonl(path / "fess-documents.jsonl.gz")[0]
        corpus = self.read_jsonl(path / "corpus.v2.jsonl.gz")[0]
        self.assertIn(entry["index_text"], document["content"])
        self.assertLess(
            document["content"].index("unique_station_measurement"), 100
        )
        self.assertEqual([entry["context"]], document["resource_context"])
        self.assertEqual(
            [entry],
            self.read_jsonl(path / "resource-context.v1.jsonl.gz")[0][
                "resources"
            ],
        )
        self.assertEqual(["CSV"], corpus["resource_formats"])
        self.assertEqual("2020-01-01", corpus["temporal"]["start"])
        self.assertEqual("complete", corpus["bbox"]["status"])
        loaded = CatalogBundle.load(
            path, expected_manifest_sha256=result["manifest_sha256"]
        )
        context = loaded.documents[0]["resource_context"][0]
        with self.assertRaises(TypeError):
            context["name"] = "mutated"
        self.assertIsInstance(context["columns"], tuple)

    def test_pdf_text_is_sanitized_before_indexing_and_public_excerpt(self):
        dataset = _dataset()
        dataset["resources"][0].update(id=RESOURCE_UUID, format="PDF")
        entry = resource_enrichment(
            kind="PDF",
            text="<p>沿海沉積研究 owner@example.org</p><script>hidden</script>"
            "\u202e " + "研究內容 " * 200,
        )
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        path = Path(result["bundle_path"])
        document = self.read_jsonl(path / "fess-documents.jsonl.gz")[0]
        saved = self.read_jsonl(path / "resource-context.v1.jsonl.gz")[0][
            "resources"
        ][0]
        self.assertNotIn("@", json.dumps(document, ensure_ascii=False))
        self.assertNotIn("hidden", saved["index_text"])
        self.assertNotIn("\u202e", saved["index_text"])
        self.assertIn("[email removed]", saved["index_text"])
        self.assertEqual(
            saved["index_text"][:320],
            document["resource_context"][0]["excerpt"],
        )
        self.assertIn(saved["index_text"], document["content"])
        self.assertEqual(entry["profile_sha256"], saved["profile_sha256"])
        self.assertEqual(entry["content_sha256"], saved["content_sha256"])
        self.assertIn("@", entry["index_text"])
        CatalogBundle.load(
            path, expected_manifest_sha256=result["manifest_sha256"]
        )

    def test_cjk_file_whitespace_is_removed_between_supported_characters(self):
        cases = (
            ("澎 \t\n\u3000湖 縣", "澎湖縣"),
            ("㐀 \uf900 \U00020000", "㐀\uf900\U00020000"),
            ("気 象 \nデー タ", "気象データ"),
            ("か \tカ ㄅ ㆠ", "かカㄅㆠ"),
            ("「 觀 測 、 資料 」 ，", "「觀測、資料」，"),
            (
                " PDF \t觀 測 \n2023 年 English ",
                " PDF \t觀測 \n2023 年 English ",
            ),
            ("水 \n， 英文 A 語 ５ 號 !", "水，英文 A 語 ５ 號 !"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                cleaned = catalog_metadata.join_cjk_file_text(value)
                self.assertEqual(expected, cleaned)
                self.assertEqual(
                    cleaned, catalog_metadata.join_cjk_file_text(cleaned)
                )

    def test_cjk_file_whitespace_preserves_hangul_word_boundaries(self):
        cases = (
            "서울 대기 질 데이터",
            " 서울 \t\n대기\u3000질  데이터 ",
            "서울 大氣 데이터",
            "ᄒ ᅡ",
            "ㅎ ㅏ",
            "\ua960 \ua961",
            "\ud7b0 \ud7b1",
        )
        for value in cases:
            with self.subTest(value=value):
                self.assertEqual(
                    value, catalog_metadata.join_cjk_file_text(value)
                )

    def test_resource_text_normalization_preserves_metadata_and_csv_columns(
        self,
    ):
        dataset = _dataset()
        dataset.update(
            title="水 資源",
            notes="監 測說明",
            tags=[{"name": "水 文"}],
        )
        dataset["resources"][0].update(id=RESOURCE_UUID, name="監 測檔")
        entry = resource_enrichment(columns=["水 \t位", "測\u3000站"])
        entry["context"]["name"] = "監 測檔"
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        path = Path(result["bundle_path"])
        document = self.read_jsonl(path / DOCUMENTS_NAME)[0]
        corpus = self.read_jsonl(path / "corpus.v2.jsonl.gz")[0]
        for field in ("title", "notes", "tags"):
            with self.subTest(field=field):
                expected = {
                    "title": "水 資源",
                    "notes": "監 測說明",
                    "tags": ["水 文"],
                }[field]
                self.assertEqual(expected, corpus[field])
                self.assertEqual(expected, document[field])
        self.assertEqual("監 測檔", corpus["resources"][0]["name"])
        context = document["resource_context"][0]
        self.assertEqual("監 測檔", context["name"])
        self.assertEqual(["水位", "測站"], context["columns"])
        self.assertIn("水位 測站", document["content"])

    def test_resource_selection_rejects_unknown_dataset_resource_or_format(
        self,
    ):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        source = self.write_jsonl([dataset])
        for selection in (
            {UUID_2: [resource_enrichment()]},
            {UUID_1: [resource_enrichment(resource_id=UUID_2)]},
            {UUID_1: [resource_enrichment(kind="PDF", text="body")]},
            {UUID_1: [resource_enrichment()] * 4},
        ):
            with self.subTest(selection=selection):
                with self.assertRaises(policy.BundleError):
                    builder.build_bundle(
                        source, self.output, resource_context=selection
                    )

    def test_a_profile_needs_the_exact_source_resource_id(self):
        dataset = _dataset()
        dataset["resources"][0]["id"] = f" {RESOURCE_UUID} "
        source = self.write_jsonl([dataset])
        with self.assertRaises(policy.BundleError):
            builder.build_bundle(
                source,
                self.output,
                resource_context={UUID_1: [resource_enrichment()]},
            )
        self.assertFalse(list(self.output.glob("sha256-*")))

    def test_profile_selection_order_does_not_change_bundle_identity(self):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        dataset["resources"].append({**dataset["resources"][0], "id": UUID_2})
        source = self.write_jsonl([dataset])
        entries = [
            resource_enrichment(),
            resource_enrichment(resource_id=UUID_2),
        ]
        first = builder.build_bundle(
            source, self.output, resource_context={UUID_1: entries}
        )
        second = builder.build_bundle(
            source,
            self.output,
            resource_context={UUID_1: list(reversed(entries))},
        )
        self.assertEqual(first["bundle_id"], second["bundle_id"])
        self.assertFalse(second["created"])
        rows = self.read_jsonl(
            Path(first["bundle_path"]) / "resource-context.v1.jsonl.gz"
        )
        self.assertEqual(
            [UUID_2, RESOURCE_UUID],
            [
                entry["context"]["resource_id"]
                for entry in rows[0]["resources"]
            ],
        )

    def test_profile_text_and_column_budgets_are_explicitly_recorded(self):
        dataset = _dataset()
        dataset["resources"][0]["id"] = RESOURCE_UUID
        entry = resource_enrichment(
            columns=["column%02d" % number + "x" * 120 for number in range(32)]
        )
        result = builder.build_bundle(
            self.write_jsonl([dataset]),
            self.output,
            resource_context={UUID_1: [entry]},
        )
        row = self.read_jsonl(
            Path(result["bundle_path"]) / "resource-context.v1.jsonl.gz"
        )[0]["resources"][0]
        self.assertLessEqual(sum(map(len, row["context"]["columns"])), 2048)
        self.assertTrue(row["truncated"])
        self.assertEqual(
            " ".join(row["context"]["columns"]), row["index_text"]
        )

    def test_enrichment_entry_projection_precedes_validation_and_binding(
        self,
    ):
        normalize = builder.normalize
        package = _dataset()
        package["resources"][0]["id"] = RESOURCE_UUID
        package["resources"].append(
            {**package["resources"][0], "id": UUID_2, "name": "second.csv"}
        )
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        entries = [
            resource_enrichment(columns=["Ｂ", "A"]),
            resource_enrichment(resource_id=UUID_2),
        ]
        before = json.dumps(entries, sort_keys=True)
        cleaned = normalize.resource_enrichment(corpus, entries, {})
        self.assertEqual(
            [entry["context"]["resource_id"] for entry in cleaned],
            [UUID_2, RESOURCE_UUID],
        )
        self.assertEqual(cleaned[1]["context"]["columns"], ["B", "A"])
        self.assertEqual(
            cleaned[1]["profile_sha256"], entries[0]["profile_sha256"]
        )
        self.assertIsNot(cleaned[1], entries[0])
        self.assertIsNot(cleaned[1]["context"], entries[0]["context"])
        self.assertIsNot(
            cleaned[1]["context"]["columns"],
            entries[0]["context"]["columns"],
        )
        self.assertEqual(json.dumps(entries, sort_keys=True), before)

        malformed = resource_enrichment(resource_id=UUID_1)
        malformed["truncated"] = 1
        malformed["unexpected"] = "must reach closed validation"
        del malformed["context"]["columns"]
        before = json.dumps(malformed, sort_keys=True)
        validate = normalize.provenance.validate_enrichment_resources
        with (
            mock.patch.object(
                normalize.provenance,
                "validate_enrichment_resources",
                wraps=validate,
            ) as checked,
            self.assertRaisesRegex(
                policy.BundleError, "resource enrichment is invalid:"
            ) as raised,
        ):
            normalize.resource_enrichment(corpus, [malformed], {})
        self.assertIsInstance(raised.exception.__cause__, ValueError)
        checked.assert_called_once()
        forwarded = checked.call_args.args[0][0]
        self.assertIs(type(forwarded["truncated"]), int)
        self.assertNotIn("columns", forwarded["context"])
        self.assertEqual(
            forwarded["unexpected"], "must reach closed validation"
        )
        self.assertEqual(json.dumps(malformed, sort_keys=True), before)

    def test_csv_provenance_must_match_the_file_and_the_public_layout(self):
        entry = resource_enrichment()
        facts = {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 1,
            "column_count": 2,
            "certain": False,
        }
        entry["context"]["csv_layout"] = {**facts, "positions": [1, 2]}
        entry["csv_read"] = {**facts, "input_sha256": entry["content_sha256"]}
        checked = normalize.provenance.validate_enrichment_resources([entry])
        self.assertEqual([entry], checked)
        for field, value in (("input_sha256", "d" * 64), ("header_line", 2)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                entry["csv_read"][field] = value
                normalize.provenance.validate_enrichment_resources([entry])
            entry["csv_read"] = checked[0]["csv_read"].copy()

    def test_shortened_columns_keep_their_own_bracketed_endings(self):
        columns = [
            "失業人數" + "甲" * 128 + "（千人）",
            "失業率（%）",
            "Flow " + "a" * 128 + " (m3/s)",
            "Depth " + "b" * 128 + " [cm]",
            "Station " + "c" * 128 + " (unclosed",
        ]
        info = normalize.resource_profile_content(
            "CSV", name="sample", columns=columns, text="", counters={}
        )
        people, rate, flow, depth, station = info["columns"]
        self.assertTrue(info["truncated"])
        self.assertEqual([1, 2, 3, 4, 5], info["positions"])
        self.assertEqual("失業率(%)", rate)
        self.assertTrue(people.endswith("...[truncated](千人)"))
        self.assertTrue(flow.endswith("...[truncated] (m3/s)"))
        self.assertTrue(depth.endswith("...[truncated] [cm]"))
        self.assertTrue(station.endswith("...[truncated]"))
        self.assertTrue(
            all(len(name) == 128 for name in info["columns"] if name != rate)
        )

    def test_column_limits_keep_the_far_edge_and_original_positions(self):
        names = ["x" * 128] * 34 + ["", "east", "north", "height"]
        info = normalize.resource_profile_content(
            "CSV", name="water", columns=names, text="", counters={}
        )
        self.assertEqual(names[-3:], info["columns"][-3:])
        self.assertEqual([36, 37, 38], info["positions"][-3:])
        self.assertEqual(len(info["columns"]), len(info["positions"]))
        self.assertTrue(info["truncated"])
        self.assertLessEqual(sum(map(len, info["columns"])), 2048)
        self.assertEqual(" ".join(info["columns"]), info["index_text"])

    def test_a_profile_must_describe_a_supported_file_and_list_its_columns(
        self,
    ):
        for kind, columns in (("ZIP", []), ("CSV", "station")):
            with self.assertRaises(policy.BundleError):
                normalize.resource_profile_content(
                    kind,
                    name="water",
                    columns=columns,
                    text="data",
                    counters={},
                )
        info = normalize.resource_profile_content(
            "CSV", name="water", columns=["x" * 128] * 16, text="", counters={}
        )
        self.assertFalse(info["truncated"])

    def test_sealed_columns_keep_their_literal_text_on_the_next_build(self):
        package = _dataset()
        resources = package["resources"]
        resources[0]["id"] = UUID_1
        for key in (UUID_2, RESOURCE_UUID):
            resources.append({**resources[0], "id": key})
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        entries = [
            resource_enrichment(resource_id=key, columns=["&amp;", "水 位"])
            for key in (UUID_1, UUID_2, RESOURCE_UUID)
        ]
        checked = normalize.resource_enrichment(
            corpus, entries, {}, sealed=True
        )
        self.assertEqual("&amp; 水位", checked[0]["index_text"])
        with self.assertRaises(policy.BundleError):
            normalize.resource_enrichment(corpus, {}, {})
        with self.assertRaises(policy.BundleError):
            normalize.resource_enrichment(corpus, [{"context": None}], {})
        del entries[0]["truncated"]
        with self.assertRaises(policy.BundleError):
            normalize.resource_enrichment(corpus, entries, {})
