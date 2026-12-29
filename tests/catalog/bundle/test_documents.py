"""Check how the builder cleans and bounds searchable documents."""

import json
import stat
from pathlib import Path
from unittest import mock

from depositarai.catalog import layout
from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog import policy as catalog_policy
from depositarai.catalog.build import (
    builder,
    normalize,
    policy,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.document import validate_document
from depositarai.catalog.errors import BundleError
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)


class CatalogBundleTests(BundleFixture):
    def test_builds_rich_corpus_and_allowlisted_fess_document(self):
        package = _dataset(slug="Ｄata set/測試")
        package["title"] = "<b>Ｔitle</b>\u202e"
        package["notes"] = (
            "<p>Contact\nowner@example.org</p><script>do not index</script>"
        )
        package["resources"][0]["description"] = (
            "Ask helper@example.net for details"
        )
        source = self.write_jsonl(
            [package], name="datasets.jsonl.gz", compressed=True
        )

        result = builder.build_bundle(source, self.output)

        self.assertTrue(result["created"])
        bundle = Path(result["bundle_path"])
        self.assertEqual(stat.S_IMODE(bundle.stat().st_mode), 0o500)
        corpus = self.read_jsonl(bundle / "corpus.v2.jsonl.gz")[0]
        fess = self.read_jsonl(bundle / "fess-documents.jsonl.gz")[0]
        raw = self.read_jsonl(bundle / "source.jsonl.gz")[0]

        self.assertEqual(corpus["schema_version"], 2)
        self.assertEqual(corpus["name"], "Data set/測試")
        self.assertEqual(
            corpus["url"],
            "https://data.depositar.io/dataset/Data%20set%2F%E6%B8%AC%E8%A9%A6",
        )
        self.assertEqual(corpus["title"], "Title")
        self.assertEqual(corpus["notes"], "Contact owner@example.org")
        self.assertEqual(corpus["bbox"]["status"], "complete")
        self.assertEqual(corpus["temporal"]["status"], "complete")
        self.assertEqual(corpus["resources"][0]["last_modified"], "2022-01-02")
        self.assertEqual(corpus["keywords"], ["rainfall", "temperature"])
        self.assertEqual(corpus["language"], ["en", "zh_TW"])
        self.assertEqual(corpus["data_type"], ["CSV"])
        self.assertEqual(
            corpus["license_title"], "Creative Commons Attribution"
        )
        self.assertEqual(raw["spatial"], package["spatial"])

        self.assertEqual(set(fess), EXPECTED_FESS_FIELDS)
        self.assertEqual(layout.FESS_FIELD_ALLOWLIST, EXPECTED_FESS_FIELDS)
        self.assertEqual(fess["role"], [catalog_policy.CATALOG_SEARCH_ROLE])
        self.assertEqual(fess["boost"], 1.0)
        self.assertEqual(
            fess["virtual_host"], [catalog_policy.CATALOG_VIRTUAL_HOST]
        )
        self.assertEqual(fess["label"], [catalog_policy.CATALOG_LABEL])
        for searchable_metadata in (
            "Data set/測試",
            "Title",
            "Research Lab",
            "rainfall",
            "CSV",
            "Contact [email removed]",
        ):
            self.assertIn(searchable_metadata, fess["content"])
        self.assertTrue(fess["content"].strip())
        serialized_fess = json.dumps(fess, ensure_ascii=False)
        self.assertNotIn("owner@example.org", serialized_fess)
        self.assertNotIn("helper@example.net", serialized_fess)
        self.assertNotIn(package["resources"][0]["url"], serialized_fess)
        self.assertNotIn("do not index", serialized_fess)
        self.assertNotIn("spatial", serialized_fess)
        self.assertGreater(
            result["manifest"]["normalization_counters"][
                "bidi_characters_removed"
            ],
            0,
        )

    def test_placeholder_tags_are_removed_only_from_search_text(self):
        package = _dataset()
        package["tags"] = ["DATA", "82", "2022", "rain", "PM2.5", "資料"]
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        document = normalize.fess_document(corpus, {})
        self.assertEqual(
            {"DATA", "82", "2022", "rain", "PM2.5", "資料"},
            set(document["tags"]),
        )
        self.assertEqual(set(corpus["tags"]), set(document["tags"]))
        for key in ("content", "important_content"):
            text = document[key].split()
            self.assertIn("2022", text)
            self.assertIn("PM2.5", text)
            for placeholder in ("DATA", "82", "資料"):
                self.assertNotIn(placeholder, text)

    def test_names_that_differ_only_in_case_count_once(self):
        package = _dataset()
        emails = ["a@example.org", "b@example.org"]
        package["tags"] = ["water", "Rain", *emails, "Straße", "STRASSE"]
        package["tags"].append({"name": "WATER"})
        counters: dict[str, int] = {}
        _, _, corpus = catalog_metadata.normalize_package(package, counters)
        self.assertEqual([*emails, "Rain", "STRASSE", "WATER"], corpus["tags"])
        self.assertEqual(2, counters["duplicate_list_items_removed"])
        document = normalize.fess_document(corpus, counters)
        self.assertEqual(
            ["[email removed]", "Rain", "STRASSE", "WATER"], document["tags"]
        )
        self.assertEqual(
            1, counters["fess_duplicate_list_items_removed_after_redaction"]
        )

    def test_suppressed_html_cannot_be_reopened_by_a_mismatched_close_tag(
        self,
    ):
        package = _dataset()
        package["notes"] = (
            "visible <noscript></style>HIDDEN-ONE</noscript> tail "
            "<script><noscript></script>HIDDEN-TWO</noscript> end"
        )
        source = self.write_jsonl([package])
        result = builder.build_bundle(source, self.output)
        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )[0]
        self.assertIn("visible", corpus["notes"])
        self.assertIn("tail", corpus["notes"])
        self.assertNotIn("HIDDEN-ONE", corpus["notes"])
        self.assertNotIn("HIDDEN-TWO", corpus["notes"])
        self.assertNotIn("end", corpus["notes"])

    def test_nested_script_close_cannot_reopen_outer_suppression(self):
        rows = [_dataset(), _dataset(UUID_2, "dataset-two")]
        for row, tag in zip(rows, ("noscript", "style"), strict=True):
            row["notes"] = (
                f"before <{tag}><script></{tag}></script>HIDDEN</{tag}> "
                "VISIBLE"
            )
        result = builder.build_bundle(self.write_jsonl(rows), self.output)
        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )
        notes = {row["dataset_id"]: row["notes"] for row in corpus}
        for row in rows:
            with self.subTest(source=row["notes"]):
                text = notes[row["id"]]
                self.assertIn("before", text)
                self.assertIn("VISIBLE", text)
                self.assertNotIn("HIDDEN", text)

    def test_fess_email_scrub_is_conservative_bounded_and_loader_compatible(
        self,
    ):
        package = _dataset()
        package["title"] = "owner@example.org聯絡"
        package["notes"] = " ".join(
            [
                "alice@localhost",
                "alice@例子.測試",
                "alice@[127.0.0.1]",
                '"alice"@example.org',
            ]
            + ["a@b.co"] * 4_000
        )
        package["organization"]["title"] = "contact@example.org"
        package["tags"] = [
            {"name": "alpha@example.org"},
            {"name": "beta@example.org"},
        ]
        source = self.write_jsonl([package])
        result = builder.build_bundle(source, self.output)
        bundle = Path(result["bundle_path"])
        fess = self.read_jsonl(bundle / "fess-documents.jsonl.gz")[0]
        serialized = json.dumps(fess, ensure_ascii=False)
        self.assertNotIn("@", serialized)
        self.assertIn("[email removed]", fess["notes"])
        self.assertLessEqual(
            len(fess["notes"]), catalog_metadata.STRING_LIMITS["notes"]
        )
        self.assertEqual(["[email removed]"], fess["tags"])
        loaded = CatalogBundle.load(
            bundle, expected_manifest_sha256=result["manifest_sha256"]
        )
        self.assertEqual(1, len(loaded.documents))

    def test_a_document_needs_the_link_of_its_own_dataset(self):
        source = self.write_jsonl([_dataset(UUID_1, "one")])
        built = builder.build_bundle(source, self.output)
        document = self.read_jsonl(
            Path(built["bundle_path"]) / "fess-documents.jsonl.gz"
        )[0]
        self.assertEqual(document, validate_document(document))
        for url in (document["url"] + "?", document["url"][:-3] + "two"):
            with (
                self.subTest(url=url),
                self.assertRaisesRegex(BundleError, "URL is outside"),
            ):
                validate_document({**document, "url": url})

    def test_text_phase_preserves_counters_and_exception_boundaries(self):
        counters = {}
        value = " <b>２０２４</b>&nbsp;Ａ\u202e	B "
        cleaned = catalog_metadata._clean_text(
            value, "title", counters, "title"
        )
        self.assertEqual(cleaned, "2024 A B")
        self.assertEqual(
            list(counters.items()),
            [
                ("html_fields_cleaned", 1),
                ("control_characters_removed", 1),
                ("bidi_characters_removed", 1),
                ("normalized_fields", 1),
            ],
        )

        with mock.patch.object(catalog_metadata, "_TextExtractor") as parser:
            self.assertEqual(
                "plain text",
                catalog_metadata._clean_text(
                    "plain  text", "title", {}, "title"
                ),
            )
            parser.assert_not_called()

        for title, expected in (
            ("＜script＞alert(1)＜/script＞ Rain", "Rain"),
            ("&amp;lt;b&amp;gt; Rain", "<b> Rain"),
        ):
            with self.subTest(title=title):
                self.assertEqual(
                    catalog_metadata._clean_text(title, "title", {}, "title"),
                    expected,
                )

        parser_failure = RuntimeError("synthetic parser close failure")
        counters = {}
        with (
            mock.patch.object(
                catalog_metadata._TextExtractor,
                "close",
                side_effect=parser_failure,
            ),
            self.assertRaisesRegex(
                policy.BundleError, "title contains malformed HTML"
            ) as raised,
        ):
            catalog_metadata._clean_text(
                "<b>plain</b>", "title", counters, "title"
            )
        self.assertIs(raised.exception.__cause__, parser_failure)
        self.assertEqual(counters, {})

        counter_failure = ValueError("synthetic Unicode counter failure")
        with (
            mock.patch.object(
                catalog_metadata, "_increment", side_effect=counter_failure
            ),
            self.assertRaises(ValueError) as raised,
        ):
            catalog_metadata._clean_text("\u202e", "title", {}, "title")
        self.assertIs(raised.exception, counter_failure)

    def test_a_whole_word_at_the_work_limit_is_kept(self):
        with mock.patch.object(normalize, "_MAX_JOIN_CHARS", 5):
            self.assertEqual(
                "river",
                normalize._bounded_join(["river"], "title", {}, "clipped"),
            )

    def test_control_removal_preserves_unicode_normalization(self):
        import unicodedata

        cases = (
            ("e\u200b\u0301", "é", "control_characters_removed"),
            ("e\x00\u0301", "é", "control_characters_removed"),
            ("e\u202e\u0301", "é", "bidi_characters_removed"),
            ("e&#8203;&#769;", "é", "control_characters_removed"),
            ("\u1100\u200b\u1161", "가", "control_characters_removed"),
        )
        for value, expected, counter in cases:
            with self.subTest(value=value):
                counters = {}
                cleaned = catalog_metadata._clean_text(
                    value, "title", counters, "synthetic title"
                )
                self.assertEqual(
                    unicodedata.normalize("NFKC", cleaned), cleaned
                )
                self.assertEqual(cleaned, expected)
                self.assertEqual(counters[counter], 1)
                self.assertEqual(counters["normalized_fields"], 1)
                self.assertEqual(
                    catalog_metadata._clean_text(
                        cleaned, "title", {}, "synthetic title"
                    ),
                    cleaned,
                )

    def test_final_unicode_normalization_precedes_character_limits(self):
        limit = catalog_metadata.STRING_LIMITS["resource_context_name"]
        marker = "...[truncated]"
        for count in (limit, limit + 1):
            with self.subTest(count=count):
                counters = {}
                cleaned = catalog_metadata._clean_text(
                    "e\u200b\u0301" * count,
                    "resource_context_name",
                    counters,
                    "synthetic resource name",
                )
                expected = "é" * count
                if count > limit:
                    expected = expected[: limit - len(marker)] + marker
                self.assertEqual(cleaned, expected)
                self.assertEqual(
                    counters.get("truncated_fields", 0), int(count > limit)
                )
                self.assertEqual(counters["control_characters_removed"], count)
        counters = {}
        self.assertEqual(
            catalog_metadata._clean_text(
                "e\n\u0301", "title", counters, "synthetic title"
            ),
            "e \u0301",
        )
        self.assertEqual(
            counters,
            {"control_characters_removed": 1, "normalized_fields": 1},
        )


EXPECTED_FESS_FIELDS = {
    "url",
    "title",
    "important_content",
    "content",
    "mimetype",
    "filetype",
    "label",
    "lang",
    "role",
    "boost",
    "virtual_host",
    "dataset_id",
    "name",
    "notes",
    "organization_id",
    "organization_name",
    "organization_title",
    "tags",
    "groups",
    "resource_formats",
    "license_id",
    "license_title",
    "metadata_created",
    "metadata_modified",
    "resource_count",
    "resource_context",
}
