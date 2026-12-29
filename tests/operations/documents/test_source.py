"""Check file identity and public endpoint boundaries."""

import hashlib
import unittest
from dataclasses import replace
from unittest.mock import patch

from depositarai.operations.documents import source


def resource(**updates):
    value = {
        "id": "public-resource",
        "url": "https://data.depositar.io/data.csv",
        "format": "CSV",
        "size": None,
        "last_modified": "2026-10-28T00:00:00",
    }
    value.update(updates)
    return value


class DocumentSourceTests(unittest.TestCase):
    def test_rejects_unsupported_addresses(self):
        urls = (
            "http://data.depositar.io/data.csv",
            "https://localhost/data.csv",
            "https://data.depositar.io:444/data.csv",
            "https://user@data.depositar.io/data.csv",
            "https://@data.depositar.io/data.csv",
            "https://data.depositar.io/data.csv?secret=private",
            "https://data.depositar.io/data.csv#fragment",
            "https://data.depositar.io.evil.test/data.csv",
            "https://notdata.depositar.io/data.csv",
            "https://data.depositar.io",
            "https://:@data.depositar.io/data.csv",
            "https://data.depositar.io/files/..%2Fdata.csv",
            "https://data.depositar.io/files/.%2e/data.csv",
            "https://data.depositar.io/files/a%5Cb.csv",
            "https://data.depositar.io/files/../data.csv",
            "file:///private/file.csv",
            None,
            "",
            "https://data.depositar.io/data\n.csv",
            "https://data.depositar.io/data .csv",
            "https://data.depositar.io/data\x7f.csv",
            "https://[broken/data.csv",
            "https://data.depositar.io/\ud800.csv",
            "https://data.depositar.io/" + "x" * 2023,
            "https://data.depositar.io:+443/data.csv",
            "https://data.depositar.io:\u0664\u0664\u0663/data.csv",
            "https://data.depositar.io:44x/data.csv",
            "https://data.depositar.io:99999/data.csv",
        )
        for url in urls:
            with (
                self.subTest(url=url),
                self.assertRaisesRegex(
                    source.SourceError, "^document_source_url_unsupported$"
                ),
            ):
                source.source_identity(resource(url=url))

    def test_source_must_be_under_the_configured_catalog_path(self):
        site = replace(source.SITE, address="https://example.test/data")
        with patch.object(source, "SITE", site):
            source.source_identity(resource(url=site.address + "/a.csv"))
            with self.assertRaises(source.SourceError):
                source.source_identity(resource(url=site.address + "2/a.csv"))

    def test_exact_source_limits_are_usable(self):
        prefix = "https://data.depositar.io/"
        item = resource(
            url=prefix + "x" * (2048 - len(prefix)),
            id="a b" + "x" * 125,
            format="CSV" + " " * 125,
            last_modified="x" * 128,
            size=0,
        )
        self.assertEqual(source.source_identity(item)["declared_size"], 0)

    def test_key_identity_contains_no_raw_url_or_unrelated_metadata(self):
        item = resource(url="https://data.depositar.io:443/data.csv")
        identity = source.source_identity(item)
        self.assertNotIn("url", identity)
        self.assertNotIn(item["url"], str(identity))
        changed = dict(
            item, description="updated description", dataset_id="other"
        )
        self.assertEqual(identity, source.source_identity(changed))

    def test_declared_size_and_metadata_are_bounded(self):
        for values in (
            {"size": -1},
            {"size": True},
            {"size": float("inf")},
            {"format": "ZIP"},
            {"id": ""},
            {"last_modified": []},
            {"last_modified": "a\nb"},
            {"last_modified": "\ud800"},
        ):
            with (
                self.subTest(values=values),
                self.assertRaises(source.SourceError),
            ):
                source.source_identity(resource(**values))

    def test_url_rejection_precedes_metadata_and_identity_hashing(self):
        cases = (
            (
                resource(url="https://example.test/data.csv", id="\ud800"),
                "document_source_url_unsupported",
            ),
            (
                resource(url="https://data.depositar.io/\ud800", id=""),
                "document_source_url_unsupported",
            ),
            (resource(id="\ud800"), "document_source_metadata_invalid"),
            (
                resource(last_modified="\ud800"),
                "document_source_metadata_invalid",
            ),
        )
        with patch.object(source.hashlib, "sha256") as digest:
            for item, expected in cases:
                with (
                    self.subTest(expected=expected),
                    self.assertRaises(source.SourceError) as caught,
                ):
                    source.source_identity(item)
                self.assertIs(type(caught.exception), source.SourceError)
                self.assertEqual(caught.exception.args, (expected,))
            digest.assert_not_called()

    def test_identity_preserves_original_utf8_url_and_declared_types(self):
        url = "https://DATA.DEPOSITAR.IO:443/水質.csv"
        expected_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
        for size in (None, 1, 1.5):
            with self.subTest(size=size):
                item = resource(url=url, format=" pdf ", size=size)
                identity = source.source_identity(item)
                self.assertEqual(
                    identity,
                    {
                        "resource_id": item["id"],
                        "source_url_sha256": expected_hash,
                        "format": "PDF",
                        "declared_size": size,
                        "declared_last_modified": item["last_modified"],
                    },
                )
                self.assertIs(type(identity["declared_size"]), type(size))
        self.assertNotEqual(
            expected_hash, hashlib.sha256(url.lower().encode()).hexdigest()
        )

    def test_identity_keeps_a_size_above_the_download_limit(self):
        item = resource(size=10**400)
        identity = source.source_identity(item)
        self.assertEqual(identity["declared_size"], 10**400)
        self.assertIs(type(identity["declared_size"]), int)

    def test_literal_glob_paths_keep_exact_source_identity(self):
        for path in (
            "report[final].csv",
            "report{draft.csv",
            "report{draft,final}.csv",
            "report[1-2].csv",
            "report%5Bfinal%5D.csv",
            "報告[final].csv",
        ):
            url = "https://data.depositar.io/synthetic-literal/" + path
            item = resource(url=url)
            with self.subTest(path=path):
                self.assertEqual(
                    source.source_identity(item)["source_url_sha256"],
                    hashlib.sha256(url.encode("utf-8")).hexdigest(),
                )
