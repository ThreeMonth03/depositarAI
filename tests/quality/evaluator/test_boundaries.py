"""Check issue order and committed state at early returns."""

import unittest

from depositarai.quality import evaluator
from tests.quality.fixtures import turn


class QualityBoundaryTests(unittest.TestCase):
    def test_early_returns_preserve_exact_committed_state(self):
        previous = {"topic": "earlier", "time": None, "formats": None}
        missing = turn(None)
        missing["response"].pop("result")
        unavailable = turn(None)
        unavailable["response"]["result"]["search"]["status"] = "unavailable"
        invalid_cards = turn(None)
        invalid_cards["response"]["result"]["search"]["cards"] = {}
        for value, code, observed in (
            (missing, "response_fields_missing", False),
            (unavailable, "search_not_ok", False),
            (invalid_cards, "cards_invalid", True),
        ):
            with self.subTest(code=code):
                report, state = evaluator.check_turn(value, 1, previous)
                self.assertEqual(report["issues"], [code])
                expected = (
                    value["response"]["result"]["state"]
                    if observed
                    else previous
                )
                self.assertIs(state, expected)

    def test_state_issue_order_precedes_search_early_return(self):
        value = turn(None, version=2, retain_topic=True)
        value["response"]["version"] = 9
        result = value["response"]["result"]
        result.update(revision="invalid")
        result["state"].update(
            topic="",
            time={"start": "invalid", "end": None},
            unapplied_time={"text": "農曆正月"},
        )
        result["search"]["status"] = "unavailable"
        report, state = evaluator.check_turn(value, 2, None)
        self.assertEqual(
            report["issues"],
            [
                "topic_missing",
                "topic_not_retained",
                "session_version_mismatch",
                "state_conditions_invalid",
                "unapplied_time_not_evaluated",
                "revision_invalid",
                "search_not_ok",
            ],
        )
        self.assertIsNone(state)
