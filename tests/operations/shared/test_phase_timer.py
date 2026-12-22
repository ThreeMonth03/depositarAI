"""Phase timings appear only in printed reports, never in sealed records."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import pytest

from search.operations.shared import phase_timer

pytestmark = pytest.mark.unit


class PhaseTimerTests(unittest.TestCase):
    def test_phases_accumulate_count_and_inclusive_duration(self):
        clock = iter([0.0, 1.0, 1.5, 4.0, 10.0, 10.25])
        with (
            patch.object(phase_timer.time, "monotonic", lambda: next(clock)),
            phase_timer.recording() as timings,
        ):
            with phase_timer.phase("outer"):
                with phase_timer.phase("inner"):
                    pass
            with phase_timer.phase("inner"):
                pass
        self.assertEqual(
            {
                "outer": {"count": 1, "ms": 4000},
                "inner": {"count": 2, "ms": 750},
            },
            timings,
        )

    def test_outside_a_recording_phases_are_free_and_transparent(self):
        @phase_timer.timed("work")
        def work(value, *, scale):
            """Original documentation."""
            return value * scale

        self.assertEqual(6, work(2, scale=3))
        self.assertEqual("work", work.__name__)
        self.assertEqual("Original documentation.", work.__doc__)
        with phase_timer.recording() as timings:
            with self.assertRaises(ZeroDivisionError):
                with phase_timer.phase("failed"):
                    raise ZeroDivisionError
            work(1, scale=1)
        self.assertEqual({"failed", "work"}, set(timings))
        with phase_timer.recording() as nested:
            work(1, scale=1)
        self.assertEqual(1, timings["work"]["count"])
        self.assertEqual(1, nested["work"]["count"])

    def test_generators_must_time_the_work_inside_them(self):
        # A call returns a generator before any of its work has run.
        def generator():
            yield

        with self.assertRaises(TypeError):
            phase_timer.timed("work")(generator)


if __name__ == "__main__":
    unittest.main()
