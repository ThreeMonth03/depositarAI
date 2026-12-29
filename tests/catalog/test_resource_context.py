"""Validate public resource cards and their CKAN landing links."""

import re
import unittest
from pathlib import Path
from urllib.parse import quote

from depositarai.catalog import metadata, resources
from tests.support.dataset_fixtures import csv_context

IDENTIFIER = "11111111-1111-4111-8111-111111111111"


class ResourceContextTests(unittest.TestCase):
    def context(self):
        return csv_context(
            "https://data.depositar.io/dataset/water",
            IDENTIFIER,
            "Water observations",
            ["pH", "eventDate"],
        )

    def test_empty_metadata_only(self):
        self.assertEqual([], resources.validate_resource_context([]))

    def test_only_inactive_files_leave_the_public_snapshot(self):
        active = {"id": "first"}
        deleted = {"id": "second", "state": "deleted"}
        package = {"resources": [active, deleted, None]}
        self.assertEqual(
            [active, None], metadata.public_package(package)["resources"]
        )
        # The metadata validator must still see malformed inputs.
        self.assertEqual(
            {"resources": "bad"}, metadata.public_package({"resources": "bad"})
        )

    def test_source_links_have_one_canonical_local_landing_shape(self):
        good = "https://data.depositar.io/dataset/%E6%B0%B4%E8%B3%AA"
        self.assertEqual(
            good + "/resource/" + IDENTIFIER,
            resources.resource_url(good, IDENTIFIER),
        )
        for url in (
            "http://data.depositar.io/dataset/water",
            "https://evil.test/dataset/water",
            "https://data.depositar.io:443/dataset/water",
            "https://data.depositar.io/dataset/water?token=x",
            "https://data.depositar.io/dataset/water#x",
            "https://data.depositar.io/dataset/..",
            "https://data.depositar.io/dataset/water/resource/" + IDENTIFIER,
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                resources.resource_url(url, IDENTIFIER)

    def test_a_dataset_has_exactly_one_public_link(self):
        for slug, path in (
            ("water", "water"),
            ("Data set/測試", "Data%20set%2F%E6%B8%AC%E8%A9%A6"),
            ("a%20b", "a%2520b"),
        ):
            link = "https://data.depositar.io/dataset/" + path
            self.assertEqual(link, resources.canonical_dataset_url(slug))
            self.assertTrue(resources.is_dataset_url(link, slug))
            self.assertFalse(resources.is_dataset_url(link, "other"))
            for wrong in (
                " " + link,
                link + "?",
                link + "#",
                link + "/",
                "HTTPS" + link.removeprefix("https"),
                "https://data.depositar.io/dataset/%77" + path[1:],
                link.replace("//", "//user@"),
                None,
            ):
                with self.subTest(link=wrong):
                    self.assertFalse(resources.is_dataset_url(wrong, slug))
                    with self.assertRaises(ValueError):
                        resources.resource_url(wrong, IDENTIFIER)

    def test_a_publisher_link_needs_a_public_slug(self):
        for slug in (None, "../other", "a/b"):
            self.assertIsNone(resources.publisher_url(slug))

    def test_only_plain_text_is_a_link(self):
        class Text(str):
            """Equal to a link, but free to behave in another way."""

        link = resources.canonical_dataset_url("water")
        self.assertFalse(resources.is_dataset_url(Text(link), "water"))

    def test_the_link_of_a_file_has_a_uuid_and_a_maximum_length(self):
        link = resources.canonical_dataset_url("water")
        upper = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
        for identifier in ("", "file", upper, IDENTIFIER + "\n"):
            with (
                self.subTest(identifier=identifier),
                self.assertRaisesRegex(ValueError, "UUID"),
            ):
                resources.resource_url(link, identifier)
        # The link of the dataset fits, but not the one of the file.
        room = resources.MAX_URL_CHARS - len(
            resources.DATASET_URL_PREFIX + "/resource/" + IDENTIFIER
        )
        exact = resources.canonical_dataset_url(
            "水" * (room // 9) + "x" * (room % 9)
        )
        self.assertEqual(
            resources.MAX_URL_CHARS,
            len(resources.resource_url(exact, IDENTIFIER)),
        )
        long = resources.canonical_dataset_url("水" * 222)
        self.assertLess(len(long), resources.MAX_URL_CHARS)
        with self.assertRaisesRegex(ValueError, "exceeds limit"):
            resources.resource_url(long, IDENTIFIER)

    def test_an_unusable_name_has_no_public_link(self):
        for slug in (
            *("", " ", ".", "..", "a@b", "ｗ", "a\n", "a\u202eb"),
            *("a" * 257, None),
        ):
            link = resources.DATASET_URL_PREFIX + quote(str(slug), safe="")
            with self.subTest(slug=slug), self.assertRaises(ValueError):
                resources.canonical_dataset_url(slug)
            self.assertFalse(resources.is_dataset_url(link, slug))
        package = {
            "private": False,
            "state": "active",
            "type": "dataset",
            "id": IDENTIFIER,
            "name": "..",
        }
        with self.assertRaises(metadata.MetadataError):
            metadata.package_identity(package, {})

    def test_contexts_are_closed_sorted_unique_json_objects(self):
        item = self.context()
        for value in (
            (item,),
            [{**item, "url": item["url"][:-1] + "2"}],
            [item, item],
            [{**item, "content_sha256": "a" * 64}],
            [{**item, "resource_id": "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"}],
            [{**item, "columns": ("pH",)}],
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resources.validate_resource_context(value)
        another = {
            **item,
            "resource_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        }
        another["url"] = resources.resource_url(
            "https://data.depositar.io/dataset/water", another["resource_id"]
        )
        with self.assertRaises(ValueError):
            resources.validate_resource_context([another, item])

    def test_the_browser_marks_a_full_pdf_excerpt_at_the_catalog_limit(self):
        page = Path("web/src/card-details.tsx").read_text()
        excerpt = page.split("function fileExcerpt(", 1)[1].split("\n}", 1)[0]
        [limit] = re.findall(r"Array\.from\(text\)\.length !== (\d+)", excerpt)
        self.assertEqual(resources.MAX_EXCERPT_CHARS, int(limit))

    def test_the_browser_uses_the_same_confirmed_csv_readings(self):
        page = Path("web/src/api/decode-replies.ts").read_text()
        layout = page.split("function validLayout(", 1)[1].split("\n}", 1)[0]
        [last] = re.findall(r"header_line <= (\d+) &&", layout)
        self.assertEqual(resources.MAX_CHECKED_LINE, int(last))
        excluded = set(re.findall(r'encoding !== "([^"]+)"', layout))
        for encoding in resources.CSV_ENCODINGS:
            settings = {
                "encoding": encoding,
                "separator": ",",
                "header_line": int(last),
                "column_count": 2,
                "certain": True,
            }
            if encoding in excluded:
                with self.assertRaisesRegex(ValueError, "unconfirmed"):
                    resources.validate_csv_read(settings)
            else:
                self.assertEqual(
                    settings, resources.validate_csv_read(settings)
                )

    def test_layout_has_one_position_for_each_visible_column(self):
        item = self.context()
        layout = {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 1,
            "column_count": 36,
            "certain": True,
            "positions": [1, 36],
        }
        item["csv_layout"] = layout
        checked = resources.validate_resource_context([item])[0]
        self.assertEqual(item, checked)
        self.assertIsNot(
            checked["csv_layout"]["positions"], layout["positions"]
        )
        for bad in (
            {"positions": [1, 1]},
            {"positions": [36, 1]},
            {"positions": [1, 37]},
            {"positions": [True, 36]},
            {"positions": [1]},
            {"input_sha256": "a" * 64},
            {"header_line": 65},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                resources.validate_resource_context(
                    [{**item, "csv_layout": {**layout, **bad}}]
                )

    def test_three_files_can_each_name_thirty_two_columns(self):
        entries = []
        for n in range(3):
            identifier = IDENTIFIER[:-1] + str(n)
            entries.append(
                {
                    **self.context(),
                    "resource_id": identifier,
                    "url": resources.resource_url(
                        resources.canonical_dataset_url("water"), identifier
                    ),
                    "columns": [f"station {i}" for i in range(32)],
                }
            )
        self.assertEqual(entries, resources.validate_resource_context(entries))

    def test_type_unicode_and_total_column_budgets_fail_closed(self):
        item = self.context()
        at_limit = [{**item, "columns": ["x" * 128] * 16}]
        checked = resources.validate_resource_context(at_limit)
        self.assertEqual(checked, at_limit)
        for changes in (
            {"name": "someone@example.test"},
            {"name": "fullwidthＡ"},
            {"name": "bad\x00text"},
            {"name": "bad\ud800text"},
            {"columns": ["x" * 129]},
            {"columns": ["x" * 128] * 17},
            {"columns": []},
            {"format": "csv"},
            {"format": "PDF", "excerpt": "Report"},
            {"format": "PDF", "columns": [], "excerpt": " "},
            {"excerpt": "row values"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                resources.validate_resource_context([{**item, **changes}])
