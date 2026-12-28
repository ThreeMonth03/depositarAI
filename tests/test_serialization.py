"""Wire JSON has one strict reader and one canonical form, independent of API
settings."""

import unittest
from types import MappingProxyType

from depositarai import scope_classifier
from depositarai.catalog import codec as catalog_codec
from depositarai.catalog.build import codec as build_codec
from depositarai.catalog.build.policy import BundleError
from depositarai.catalog.errors import ProtocolError
from depositarai.serialization import (
    canonical_json,
    compact_json,
    mutable_json,
    strict_json,
)


class CanonicalJSONTests(unittest.TestCase):
    def test_sealed_records_can_be_encoded_and_edited_independently(self):
        record = MappingProxyType({"rows": ({"values": [1]},)})
        copy = mutable_json(record)
        self.assertEqual(compact_json(copy), b'{"rows":[{"values":[1]}]}')
        copy["rows"][0]["values"].append(2)
        self.assertEqual(record["rows"][0]["values"], [1])

    def test_form_behind_stored_digests_never_changes(self):
        for value, expected in (
            (
                {"主題": "水", "a": [1, 2.50, None]},
                '{"a":[1,2.5,null],"主題":"水"}',
            ),
            ({"b": {"d": True, "c": "é"}}, '{"b":{"c":"é","d":true}}'),
            ('"\\\n\u2028</', '"\\"\\\\\\n\u2028</"'),
        ):
            with self.subTest(value=value):
                self.assertEqual(expected.encode(), compact_json(value))
                self.assertEqual(
                    expected.encode() + b"\n", canonical_json(value)
                )

    def test_callers_report_a_value_without_json_form_as_their_own_error(self):
        for encode, error in (
            (
                scope_classifier._canonical_json,
                scope_classifier.OllamaInputError,
            ),
            (catalog_codec._canonical_json, ProtocolError),
            (build_codec.canonical_json, BundleError),
        ):
            for value in (float("nan"), float("inf"), "\ud800", {1, 2}):
                with (
                    self.subTest(encode=encode, value=value),
                    self.assertRaises(error),
                ):
                    encode(value)


class StrictJSONTests(unittest.TestCase):
    def test_duplicate_keys_are_rejected_at_every_object_depth(self):
        for raw in (b'{"x":1,"x":2}', b'{"outer":{"x":1,"x":2}}'):
            with (
                self.subTest(raw=raw),
                self.assertRaisesRegex(ValueError, "duplicate"),
            ):
                strict_json(raw)

    def test_nonfinite_constants_are_rejected(self):
        for raw in (b"NaN", b"Infinity", b"-Infinity", b'{"x":NaN}'):
            with (
                self.subTest(raw=raw),
                self.assertRaisesRegex(ValueError, "number"),
            ):
                strict_json(raw)

    def test_invalid_utf8_and_invalid_json_are_rejected(self):
        for raw in (b'"\xff"', b"{", b"{} trailing", b"\xef\xbb\xbf{}"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                strict_json(raw)
