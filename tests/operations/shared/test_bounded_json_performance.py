"""Run with pytest tests/integration -m performance."""

import json
import time
import unittest

import pytest

from search.operations.shared import bounded_json
from tests.operations.shared.test_bounded_json import reference

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dedicated,
    pytest.mark.performance,
]


class PredecodePerformanceTests(unittest.TestCase):
    def test_vector_sized_response_is_fast(self):
        rows = [
            {"_source": {"content": "x" * 200, "vector": [0.1234567] * 1024}}
            for _ in range(50)
        ]
        raw = json.dumps({"hits": {"hits": rows}}).encode()
        self.assertTrue(reference(raw))
        started = time.monotonic()
        bounded_json.predecode(raw)
        # The byte scan took seconds per megabyte; generous bound for CI.
        self.assertLess(time.monotonic() - started, 0.5)
