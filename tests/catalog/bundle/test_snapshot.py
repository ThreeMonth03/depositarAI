"""Check snapshot admission, record limits and strict JSON decoding."""

import gzip
import hashlib
import json
from pathlib import Path
from unittest import mock

from depositarai.catalog import metadata as catalog_metadata
from depositarai.catalog import sealed
from depositarai.catalog.build import (
    builder,
    codec,
    policy,
    snapshot,
)
from depositarai.catalog.errors import BundleError
from tests.support.catalog_bundle import (
    UUID_1,
    UUID_2,
    BundleFixture,
    _dataset,
)


class CatalogBundleTests(BundleFixture):
    def test_an_oversized_list_is_refused_before_its_items_are_read(self):
        limit = catalog_metadata.ARRAY_LIMITS["tags"]
        for count, message in (
            (limit, "must be strings or objects"),
            (limit + 1, "exceeds its item limit"),
        ):
            with (
                self.subTest(count=count),
                self.assertRaisesRegex(
                    catalog_metadata.MetadataError, message
                ),
            ):
                catalog_metadata.normalize_package(
                    dict(_dataset(), tags=[5] * count), {}
                )

    def test_dataset_slug_rejects_every_at_sign_form(self):
        for index, slug in enumerate(
            (
                "alice@localhost",
                "alice@例子.測試",
                "alice@[127.0.0.1]",
                "alice＠example.org",
            ),
            1,
        ):
            with self.subTest(slug=slug):
                source = self.write_jsonl(
                    [
                        _dataset(
                            identifier="00000000-0000-4000-8000-%012d" % index,
                            slug=slug,
                        )
                    ],
                    name="slug-%d.jsonl" % index,
                )
                with self.assertRaisesRegex(policy.BundleError, "at-sign"):
                    builder.build_bundle(source, self.output)

    def test_rejects_non_public_inactive_and_non_dataset_records(self):
        changes = (
            ("private", True),
            ("state", "deleted"),
            ("state", "draft"),
            ("type", "showcase"),
        )
        for index, (key, value) in enumerate(changes):
            with self.subTest(key=key):
                package = _dataset()
                package[key] = value
                source = self.write_jsonl(
                    [package], "selection-%d.jsonl" % index
                )
                with self.assertRaises(policy.BundleError):
                    builder.build_bundle(source, self.output)

    def test_rejects_duplicate_uuid_and_duplicate_normalized_url(self):
        source = self.write_jsonl(
            [_dataset(UUID_1, "one"), _dataset(UUID_1, "two")],
            "duplicate-id.jsonl",
        )
        with self.assertRaisesRegex(
            policy.BundleError, "duplicate dataset UUID"
        ):
            builder.build_bundle(source, self.output)

        source = self.write_jsonl(
            [_dataset(UUID_1, "same"), _dataset(UUID_2, "ｓａｍｅ")],
            "duplicate-url.jsonl",
        )
        with self.assertRaisesRegex(
            policy.BundleError, "duplicate normalized dataset URL"
        ):
            builder.build_bundle(source, self.output)

    def test_invalid_deflate_is_a_catalog_error_at_both_readers(self):
        path = self.base / "broken.jsonl.gz"
        raw = bytearray(gzip.compress(b"{}\n"))
        raw[10] = 0x07  # Reserved DEFLATE block type.
        path.write_bytes(raw)
        path.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "gzip"):
            snapshot.load_source(str(path))
        descriptor = {
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "records": 1,
            "expanded_bytes": 3,
        }
        with self.assertRaisesRegex(BundleError, "gzip"):
            sealed.read_artifact(path, descriptor)

    def test_rejects_gzip_expansion_bomb(self):
        source = self.base / "bomb.jsonl.gz"
        with gzip.open(source, "wb", compresslevel=9) as stream:
            stream.write(b" " * 4096)
        source.chmod(0o600)
        with mock.patch.object(policy, "MAX_EXPANDED_BYTES", 1024):
            with self.assertRaisesRegex(policy.BundleError, "expanded-size"):
                builder.build_bundle(source, self.output)

    def test_rejects_compressed_input_over_limit(self):
        source = self.write_jsonl([_dataset()], "too-large.jsonl")
        with mock.patch.object(policy, "MAX_COMPRESSED_BYTES", 16):
            with self.assertRaisesRegex(policy.BundleError, "compressed-size"):
                builder.build_bundle(source, self.output)

    def test_a_snapshot_can_fill_each_limit_exactly(self):
        source = self.write_jsonl([_dataset()])
        size = source.stat().st_size
        with mock.patch.multiple(
            policy,
            MAX_ROWS=1,
            MAX_LINE_BYTES=size,
            MAX_COMPRESSED_BYTES=size,
            MAX_EXPANDED_BYTES=size,
        ):
            self.assertEqual([_dataset()], snapshot.load_source(str(source)))

    def test_an_empty_or_non_object_snapshot_cannot_replace_a_catalog(self):
        source = self.write_jsonl([])
        for data in (b"", b"\n", b"[]\n"):
            source.write_bytes(data)
            with self.assertRaises(policy.BundleError):
                snapshot.load_source(str(source))

    def test_json_limits_include_the_last_digit_and_level(self):
        depth = policy.MAX_NESTING
        codec.strict_json(b"[" * depth + b"]" * depth)
        for number in (b"1" * 128, b"0." + b"1" * 126):
            codec.strict_json(number)
            with self.assertRaises(policy.BundleError):
                codec.strict_json(number + b"1")
        with self.assertRaises(policy.BundleError):
            codec.strict_json(b'["\\ud800"]')

    def test_rejects_overlong_line(self):
        package = _dataset()
        package["notes"] = "x" * 1024
        source = self.write_jsonl([package], "long-line.jsonl")
        with mock.patch.object(policy, "MAX_LINE_BYTES", 128):
            with self.assertRaisesRegex(policy.BundleError, "line-size"):
                builder.build_bundle(source, self.output)

    def test_rejects_row_and_array_caps_and_oversized_slug(self):
        source = self.write_jsonl(
            [_dataset(UUID_1), _dataset(UUID_2)], "rows.jsonl"
        )
        with mock.patch.object(policy, "MAX_ROWS", 1):
            with self.assertRaisesRegex(policy.BundleError, "row limit"):
                builder.build_bundle(source, self.output)

        package = _dataset()
        package["keywords"] = ["keyword-%d" % index for index in range(129)]
        source = self.write_jsonl([package], "array-cap.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "keywords exceeds"):
            builder.build_bundle(source, self.output)

        package = _dataset(slug="s" * 257)
        source = self.write_jsonl([package], "slug-cap.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "name exceeds"):
            builder.build_bundle(source, self.output)

    def test_nesting_counts_only_brackets_outside_strings(self):
        value = {"quoted": '"]}}[[[\\' * 100, "next": ["\\", '"']}
        raw = json.dumps(value).encode()
        self.assertEqual(value, codec.strict_json(raw))
        with self.assertRaisesRegex(policy.BundleError, "nesting"):
            codec.strict_json(b"[" * policy.MAX_NESTING + raw)
        with self.assertRaisesRegex(policy.BundleError, "scalar"):
            codec.strict_json(b'{"\\ud800":1}')

    def test_rejects_excessive_json_nesting(self):
        package = _dataset()
        nested = "value"
        for _ in range(policy.MAX_NESTING + 1):
            nested = [nested]
        package["ignored"] = nested
        source = self.write_jsonl([package], "nested.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "nesting"):
            builder.build_bundle(source, self.output)

    def test_rejects_invalid_utf8_and_duplicate_json_keys(self):
        invalid = self.base / "invalid.jsonl"
        invalid.write_bytes(b'{"bad":"\xff"}\n')
        invalid.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "UTF-8"):
            builder.build_bundle(invalid, self.output)

        duplicate = self.base / "duplicate-key.jsonl"
        duplicate.write_bytes(
            ('{"id":"%s","id":"%s"}\n' % (UUID_1, UUID_2)).encode("ascii")
        )
        duplicate.chmod(0o600)
        with self.assertRaisesRegex(
            policy.BundleError, "duplicate JSON object key"
        ):
            builder.build_bundle(duplicate, self.output)

        broken = self.base / "broken.jsonl"
        broken.write_bytes(b'{"id":}\n')
        broken.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "not strict JSON"):
            builder.build_bundle(broken, self.output)

    def test_rejects_surrogates_and_nonfinite_numeric_results(self):
        template = (
            '{"id":"%s","name":"safe","title":%s,"private":false,'
            '"state":"active","type":"dataset","resources":[],"ignored":%s}\n'
        )
        surrogate = self.base / "surrogate.jsonl"
        surrogate.write_bytes(
            (template % (UUID_1, '"\\ud800"', "0")).encode("ascii")
        )
        surrogate.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "Unicode scalar"):
            builder.build_bundle(surrogate, self.output)

        overflow = self.base / "overflow.jsonl"
        overflow.write_bytes(
            (template % (UUID_1, '"safe"', "1e9999")).encode("ascii")
        )
        overflow.chmod(0o600)
        with self.assertRaisesRegex(policy.BundleError, "non-finite JSON"):
            builder.build_bundle(overflow, self.output)

    def test_resource_limit_and_duplicate_ids(self):
        package = _dataset()
        package["resources"] = [
            {"id": "resource-%d" % index, "url": "https://example/%d" % index}
            for index in range(catalog_metadata.MAX_RESOURCES + 1)
        ]
        source = self.write_jsonl([package], "resources.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "resource limit"):
            builder.build_bundle(source, self.output)

        package["resources"].pop()
        package["start_time"] = None
        source = self.write_jsonl([package], "at-limit.jsonl")
        result = builder.build_bundle(source, self.output)
        corpus = self.read_jsonl(
            Path(result["bundle_path"]) / "corpus.v2.jsonl.gz"
        )[0]
        self.assertEqual(
            len(corpus["resources"]), catalog_metadata.MAX_RESOURCES
        )
        self.assertEqual(corpus["temporal"]["status"], "partial")
        self.assertEqual(corpus["temporal"]["end"], package["end_time"])

        package["resources"][-1]["id"] = package["resources"][0]["id"]
        source = self.write_jsonl([package], "duplicate-file.jsonl")
        with self.assertRaisesRegex(policy.BundleError, "duplicate resource"):
            builder.build_bundle(source, self.output)

    def test_dataset_identity_precedes_late_fields_and_preserves_years(self):
        package = _dataset()
        package.update(private=True, id="not-a-uuid", resources={})
        counters = {}
        with (
            mock.patch.object(catalog_metadata.uuid, "UUID") as parse,
            self.assertRaisesRegex(policy.BundleError, "private=false"),
        ):
            catalog_metadata.normalize_package(package, counters)
        parse.assert_not_called()
        self.assertEqual(counters, {})

        package = _dataset()
        package.update(
            name="<b>２０２４-data</b>", resources={}, organization=False
        )
        counters = {}
        with self.assertRaisesRegex(
            policy.BundleError, "resources must be an array"
        ):
            catalog_metadata.normalize_package(package, counters)
        self.assertEqual(
            list(counters.items()),
            [("html_fields_cleaned", 1), ("normalized_fields", 1)],
        )

        package = _dataset()
        package.update(
            start_time="２０２０",
            end_time="２０２４",
            created_time="2021",
            metadata_created="2001",
            metadata_modified="2025",
        )
        before = json.dumps(package, sort_keys=True)
        _, _, corpus = catalog_metadata.normalize_package(package, {})
        self.assertEqual(
            corpus["temporal"],
            {
                "status": "complete",
                "start": "2020",
                "end": "2024",
                "created": "2021",
            },
        )
        self.assertEqual(corpus["metadata_created"], "2001")
        self.assertEqual(corpus["metadata_modified"], "2025")
        self.assertEqual(json.dumps(package, sort_keys=True), before)
