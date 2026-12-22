"""The fast predecoder accepts and rejects exactly what a byte scan does."""

from __future__ import annotations

import json
import random
import sys
import unittest

import pytest

from search.operations.shared import bounded_json

pytestmark = pytest.mark.unit


def _quoted_step(byte, escaped):
    """Return (still quoted, escaped) after one byte inside a string."""
    if escaped:
        return True, False
    if byte == 92:
        return True, True
    return byte != 34, False


def reference(raw):
    """The original byte-by-byte scan, kept as the specification."""
    quoted, escaped, depth, number = False, False, 0, 0
    for byte in raw:
        if quoted:
            quoted, escaped = _quoted_step(byte, escaped)
            continue
        if byte in (34, 91, 123, 93, 125):
            quoted = byte == 34
            depth += {91: 1, 123: 1, 93: -1, 125: -1}.get(byte, 0)
            number = 0
            if not 0 <= depth <= bounded_json.MAX_DEPTH:
                return False
        elif byte in b"-+0123456789.eE":
            number += 1
            if number > bounded_json.MAX_NUMBER_BYTES:
                return False
        else:
            number = 0
    return True


def accepted(raw):
    try:
        bounded_json.predecode(raw)
    except bounded_json.BoundsError:
        return False
    return True


def interpreted_lines(operation):
    """Count the Python lines that the scanner runs, whatever the load."""
    lines = 0

    def trace(frame, event, _):
        nonlocal lines
        lines += event == "line" and frame.f_globals is vars(bounded_json)
        return trace

    previous = sys.gettrace()
    sys.settrace(trace)
    try:
        operation()
    finally:
        sys.settrace(previous)
    return lines


class DecodedDepthTests(unittest.TestCase):
    def test_float_vector_avoids_python_loop_per_coordinate(self):
        vector = [0.25] * 768
        rows = {"rows": [vector]}
        self.assertEqual(3, bounded_json.decoded_depth(rows))
        lines = interpreted_lines(lambda: bounded_json.decoded_depth(rows))
        self.assertLess(lines, len(vector))

    def test_wide_arrays_check_every_float_and_recurse_for_mixed_values(self):
        for coordinate in (float("inf"), float("-inf"), float("nan")):
            for prefix in ([0.25] * 767, [0.25] * 766 + [1]):
                with self.subTest(coordinate=coordinate, mixed=1 in prefix):
                    with self.assertRaises(bounded_json.BoundsError):
                        bounded_json.decoded_depth(prefix + [coordinate])
        nested = [0.25] * 767 + [{"coordinates": [0.25] * 768}]
        self.assertEqual(3, bounded_json.decoded_depth(nested))
        for _ in range(bounded_json.MAX_DEPTH - 2):
            nested = [nested]
        self.assertEqual(
            bounded_json.MAX_DEPTH + 1, bounded_json.decoded_depth(nested)
        )

    def test_full_walk_rejects_nonfinite_coordinates_and_caps_depth(self):
        self.assertEqual(2, bounded_json.decoded_depth({"vector": [0.25, 1]}))
        for coordinate in (float("inf"), float("-inf"), float("nan")):
            with self.subTest(coordinate=coordinate):
                with self.assertRaises(bounded_json.BoundsError):
                    bounded_json.decoded_depth({"vector": [0.25, coordinate]})
        nested = []
        for _ in range(bounded_json.MAX_DEPTH + 5):
            nested = [nested]
        self.assertEqual(
            bounded_json.MAX_DEPTH + 1, bounded_json.decoded_depth(nested)
        )


class PredecodeTests(unittest.TestCase):
    def test_vectors_avoid_a_python_loop_per_coordinate(self):
        rows = [
            {"content": "x" * 200, "vector": [0.1234567] * 1024}
            for _ in range(5)
        ]
        raw = json.dumps({"hits": {"hits": rows}}).encode()
        self.assertTrue(reference(raw))
        lines = interpreted_lines(lambda: bounded_json.predecode(raw))
        self.assertLess(lines, 1024)

    def test_fixed_cases_match_the_byte_scan(self):
        limit = bounded_json.MAX_NUMBER_BYTES
        depth = bounded_json.MAX_DEPTH
        for raw in (
            b"",
            b"{}",
            b"]",
            b"}{",
            b"[" * depth + b"]" * depth,
            b"[" * (depth + 1) + b"]" * (depth + 1),
            b'["' + b"[" * 100 + b'"]',
            b"[" + b"1" * limit + b"]",
            b"[" + b"1" * (limit + 1) + b"]",
            b'["' + b"1" * 500 + b'"]',
            b'[1"x"' + b"2" * limit + b"]",
            b"[" + b"1" * 40 + b'"' + b'"' + b"2" * 40 + b"]",
            b'"unterminated [[[',
            b'"escaped \\" quote" ]',
            b'"ends with backslash\\',
            b'"\\\\" ]',
            b'"\\\\\\" ]"',
            b"1e5" * 30,
            '["é中" , 1]'.encode(),
            b"\xff\xfe[]",
        ):
            with self.subTest(raw=raw[:40]):
                self.assertEqual(reference(raw), accepted(raw))

    def test_random_inputs_match_the_byte_scan(self):
        alphabet = b'[]{}"\\\\-+0123456789.eE ,:xa\n\xc3\xa9'
        generator = random.Random(20261205)
        for _ in range(4000):
            length = generator.randrange(0, 160)
            raw = bytes(generator.choice(alphabet) for _ in range(length))
            if generator.random() < 0.2:
                raw = b"1" * generator.randrange(60, 70) + raw
            if generator.random() < 0.2:
                raw = b"[" * generator.randrange(60, 70) + raw
            with self.subTest(raw=raw):
                self.assertEqual(reference(raw), accepted(raw))

    def test_non_bytes_are_rejected(self):
        for value in ("[]", bytearray(b"[]"), None):
            with self.subTest(value=value):
                with self.assertRaises(bounded_json.BoundsError):
                    bounded_json.predecode(value)


if __name__ == "__main__":
    unittest.main()
