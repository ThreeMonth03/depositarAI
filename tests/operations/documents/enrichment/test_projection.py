"""Check how extracted columns and text reach the catalog and report."""

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from depositarai.catalog import metadata, rows
from depositarai.catalog.build import normalize
from depositarai.operations.documents import enrichment, sets
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from tests.support.profile_import import (
    DATASET,
    RESOURCE,
    ProfileImportFixture,
)


class ResourceEnrichmentTests(ProfileImportFixture):
    def test_report_counts_omitted_columns_without_storing_them(self):
        names = [f"field{i}" for i in range(1, 34)]
        result = self.profile["result"]
        result.update(
            columns=names,
            rows_observed=2,
            csv_read={
                "encoding": "utf-8",
                "separator": ";",
                "header_line": 1,
                "column_count": len(names),
                "certain": True,
                "input_sha256": result["input_sha256"],
            },
        )
        path = self.publish()
        selected = self.single_set(path)
        record = json.loads(selected.read_bytes())
        with (
            patch.object(sets, "read", return_value=(record, "a" * 64)),
            patch.object(
                enrichment,
                "_read_profile",
                return_value=(path.stem, self.profile),
            ),
        ):
            report = self.sync(
                selection=ProfileSelection(profile_set=selected)
            )
        (row,) = report["resource_profiles"]["resources"]
        self.assertEqual(RESOURCE, row["resource_id"])
        self.assertEqual(1, row["omitted_columns"])
        self.assertNotIn("field30", json.dumps(row))
        receipt = json.loads(Path(report["receipt_path"]).read_bytes())
        self.assertNotIn("omitted_columns", json.dumps(receipt))
        _, entry = self.sealed_profile(report)
        context = entry["context"]
        self.assertEqual(names[:29] + names[-3:], context["columns"])
        self.assertEqual(
            [*range(1, 30), 31, 32, 33], context["csv_layout"]["positions"]
        )
        self.assertNotIn("omitted_columns", entry)

    def test_import_binds_provenance_and_uses_headers_without_row_values(self):
        path = self.publish()
        with (
            patch(
                "depositarai.operations.documents.source.fetch",
                side_effect=AssertionError("network"),
            ),
            patch(
                "depositarai.operations.documents.extractor.extract",
                side_effect=AssertionError("parser"),
            ),
        ):
            contexts, report = self.load_set(self.single_set(path))
        entry = contexts[DATASET][0]
        self.assertEqual("uniqueColumn42", entry["index_text"])
        self.assertNotIn("secretValue", json.dumps(contexts))
        self.assertEqual(["uniqueColumn42"], entry["context"]["columns"])
        self.assertEqual(
            "https://data.depositar.io/dataset/water/resource/" + RESOURCE,
            entry["context"]["url"],
        )
        self.assertEqual(path.stem, entry["profile_sha256"])
        self.assertEqual(1, report["included_count"])

    def test_absent_header_empty_or_unusable_text_is_explicitly_skipped(self):
        for policy, columns, text in (
            ("absent", [], "secretValue"),
            ("first_record", ["<script>hidden()</script>"], "x"),
        ):
            with self.subTest(policy=policy, columns=columns):
                profile = deepcopy(self.profile)
                profile["policy"]["header_policy"] = policy
                profile["result"].update(columns=columns, text=text)
                contexts, report = self.load_set(
                    self.single_set(self.publish(profile))
                )
                self.assertEqual({}, contexts)
                self.assertEqual(1, report["skipped_count"])

    def test_column_budget_redaction_and_truncation_are_bound_to_the_index(
        self,
    ):
        self.profile["result"].update(
            columns=["abc@example.test"] + ["x" * 128] * 31 + ["last"],
            text="rows",
        )
        contexts, _ = self.load_set(self.single_set(self.publish()))
        entry = contexts[DATASET][0]
        self.assertNotIn("@", json.dumps(entry["context"]))
        self.assertLessEqual(sum(map(len, entry["context"]["columns"])), 2048)
        self.assertTrue(entry["truncated"])
        self.assertEqual(
            " ".join(entry["context"]["columns"]), entry["index_text"]
        )

    def test_empty_pdf_is_skipped_without_inferring_a_time_range(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        self.base = self.sync()
        self.profile = self.make_profile()
        self.profile["result"].update(
            status="empty_text",
            detected_mime="application/pdf",
            columns=[],
            text="",
            rows_observed=None,
            may_require_ocr=True,
        )
        contexts, report = self.load_set(self.single_set(self.publish()))
        self.assertEqual({}, contexts)
        self.assertEqual("empty_text", report["resources"][0]["reason"])

    def test_pdf_excerpt_is_bounded_and_grounded_in_normalized_index_text(
        self,
    ):
        self.rows[0]["resources"][0]["format"] = "PDF"
        self.base = self.sync()
        self.profile = self.make_profile()
        self.profile["result"].update(
            detected_mime="application/pdf",
            columns=[],
            text="<p>Water pdfToken42</p> " + "description " * 800,
            rows_observed=None,
        )
        contexts, report = self.load_set(self.single_set(self.publish()))
        entry = contexts[DATASET][0]
        self.assertEqual([], entry["context"]["columns"])
        self.assertEqual(
            entry["index_text"][:320], entry["context"]["excerpt"]
        )
        self.assertNotIn("<p>", entry["index_text"])
        self.assertEqual(1, report["included_count"])

    def pdf_profile_with_line_breaks(self):
        self.rows[0]["resources"][0]["format"] = "PDF"
        self.base = self.sync()
        profile = self.make_profile()
        profile["result"].update(
            detected_mime="application/pdf",
            columns=[],
            text="서울 大氣 데이터 "
            + "水 " * 308
            + "澎 \t\n湖\u3000縣 ，資料 PDF 2023 年",
            rows_observed=None,
        )
        return self.publish(profile)

    def test_catalog_build_repairs_pdf_text_from_an_existing_profile_set(self):
        profile = self.pdf_profile_with_line_breaks()
        selected = self.single_set(profile)
        before = (profile.read_bytes(), selected.read_bytes())
        with (
            patch.object(
                enrichment.source,
                "acquire",
                side_effect=AssertionError("resource acquisition"),
            ),
            patch.object(
                enrichment.source, "fetch", side_effect=AssertionError("fetch")
            ),
            patch.object(
                enrichment.extractor,
                "extract",
                side_effect=AssertionError("resource extraction"),
            ),
        ):
            result = self.sync(
                selection=ProfileSelection(profile_set=selected)
            )

        document, entry = self.sealed_profile(result)
        text = "서울 大氣 데이터 " + "水" * 308 + "澎湖縣,資料 PDF 2023 年"
        self.assertEqual(text, entry["index_text"])
        self.assertEqual(text[:320], entry["context"]["excerpt"])
        self.assertEqual(
            text[:320], document["resource_context"][0]["excerpt"]
        )
        self.assertIn(text, document["content"])
        self.assertNotRegex(
            document["content"], r"[\u4e00-\u9fff]\s+[\u4e00-\u9fff]"
        )
        self.assertEqual(profile.stem, entry["profile_sha256"])
        self.assertEqual(before, (profile.read_bytes(), selected.read_bytes()))

    def test_carry_forward_repairs_a_legacy_sealed_pdf_profile(self):
        profile = self.pdf_profile_with_line_breaks()
        with (
            patch.object(metadata, "join_cjk_file_text", side_effect=str),
            patch.object(normalize, "join_cjk_file_text", side_effect=str),
        ):
            legacy = self.sync(
                selection=ProfileSelection(
                    profile_set=self.single_set(profile)
                )
            )
        old_document, old_entry = self.sealed_profile(legacy)
        self.assertIn("澎 湖 縣", old_entry["index_text"])

        rebuilt = self.carry(legacy)
        document, entry = self.sealed_profile(rebuilt)
        text = "서울 大氣 데이터 " + "水" * 308 + "澎湖縣 ,資料 PDF 2023 年"
        self.assertEqual(text, entry["index_text"])
        self.assertEqual(text[:320], entry["context"]["excerpt"])
        self.assertEqual(profile.stem, entry["profile_sha256"])
        self.assertIn(text, document["content"])
        self.assertNotEqual(
            old_document["depositar_document_sha256"],
            document["depositar_document_sha256"],
        )
        self.assertEqual(
            (document, entry), self.sealed_profile(self.carry(rebuilt))
        )

    def test_control_joined_text_passes_the_strict_public_contract(self):
        for file_format in ("PDF", "CSV"):
            with self.subTest(file_format=file_format):
                self.rows[0]["resources"][0]["format"] = file_format
                self.base = self.sync(settings=SyncPolicy(force=True))
                self.profile = self.make_profile()
                self.profile["result"].update(
                    detected_mime="application/pdf"
                    if file_format == "PDF"
                    else "text/csv",
                    columns=[] if file_format == "PDF" else ["e\u200b\u0301"],
                    text="A" * 320 + "e\u200b\u0301",
                    rows_observed=None if file_format == "PDF" else 1,
                )
                validator = enrichment.provenance.validate_enrichment_resources
                with (
                    patch.object(
                        enrichment.provenance,
                        "validate_enrichment_resources",
                        wraps=validator,
                    ) as prepared,
                    patch.object(
                        rows, "validate_enrichment_resources", wraps=validator
                    ) as sealed,
                ):
                    contexts, report = self.load_set(
                        self.single_set(self.publish())
                    )
                prepared.assert_called_once_with(contexts[DATASET])
                sealed.assert_called_once_with([])
                entry = contexts[DATASET][0]
                expected = "A" * 320 + "é" if file_format == "PDF" else "é"
                self.assertEqual(entry["index_text"], expected)
                self.assertEqual(
                    entry["context"]["excerpt"],
                    "A" * 320 if file_format == "PDF" else "",
                )
                self.assertEqual(validator([entry]), [entry])
                self.assertEqual(report["included_count"], 1)
                self.assertFalse(entry["truncated"])
