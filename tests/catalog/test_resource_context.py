"""Validate public resource cards and private provenance without runtime
deps."""

import unittest
from copy import deepcopy
from urllib.parse import quote

from depositarai.catalog import metadata, resources

IDENTIFIER = "11111111-1111-4111-8111-111111111111"


class ResourceContextTests(unittest.TestCase):
    def context(self):
        return {
            "resource_id": IDENTIFIER,
            "name": "Water observations",
            "format": "CSV",
            "url": resources.resource_url(
                "https://data.depositar.io/dataset/water", IDENTIFIER
            ),
            "columns": ["pH", "eventDate"],
            "excerpt": "",
        }

    def entry(self):
        context = self.context()
        return {
            "context": context,
            "index_text": " ".join(context["columns"]),
            "profile_sha256": "a" * 64,
            "source_manifest_sha256": "b" * 64,
            "content_sha256": "c" * 64,
            "extractor_image_id": "sha256:" + "d" * 64,
            "extractor_source_sha256": "e" * 64,
            "acquired_at": 1,
            "truncated": False,
        }

    def test_empty_metadata_only_and_independent_mutable_copies(self):
        self.assertEqual([], resources.validate_resource_context([]))
        original = [self.entry()]
        copied = resources.validate_enrichment_resources(original)
        copied[0]["context"]["columns"].append("extra")
        self.assertEqual(
            ["pH", "eventDate"], original[0]["context"]["columns"]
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
            {"excerpt": "row values"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                resources.validate_resource_context([{**item, **changes}])

    def test_private_provenance_types_and_public_text_agreement(self):
        original = self.entry()
        for changes in (
            {"acquired_at": True},
            {"truncated": 1},
            {"profile_sha256": "a" * 63},
            {"extractor_image_id": "tag:latest"},
            {"index_text": "unrelated values"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                resources.validate_enrichment_resources(
                    [{**original, **changes}]
                )
        pdf = deepcopy(original)
        pdf["context"].update(format="PDF", columns=[], excerpt="wrong")
        with self.assertRaises(ValueError):
            resources.validate_enrichment_resources([pdf])
