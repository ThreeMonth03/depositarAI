"""Check prompt projection, request bounds and ranking replies."""

import json
import unittest

from depositarai.reranker import contract


class ContractTests(unittest.TestCase):
    def test_the_model_reads_the_question_before_the_passage(self):
        self.assertEqual(
            contract.prompt("query", "doc"), "question:query \n \n passage:doc"
        )

    def test_permutation_rejects_duplicates_missing_boolean_and_extra_output(
        self,
    ):
        good = contract.rank_scores([1, 2, 2])
        self.assertEqual(contract.validate_order(good, 3), [1, 2, 0])
        for order in ([0, 0], [0], [0, True], [0, 2], ["0", 1]):
            with self.assertRaises(ValueError):
                contract.validate_order(
                    {
                        "order": order,
                        "model_revision": contract.MODEL_REVISION,
                    },
                    2,
                )
        with self.assertRaises(ValueError):
            contract.validate_order({**good, "url": "https://evil.invalid"}, 3)
        with self.assertRaises(ValueError):
            contract.validate_order({**good, "model_revision": "0" * 40}, 3)
        for scores in ([float("nan")], [True], [float("inf")]):
            with self.assertRaises(ValueError):
                contract.rank_scores(scores)

    def test_scores_match_the_order_and_older_servers_stay_valid(self):
        good = contract.rank_scores([0.123456, 3, -2.5])
        self.assertEqual([0.1235, 3.0, -2.5], good["scores"])
        self.assertEqual(
            ([1, 0, 2], [0.1235, 3.0, -2.5]),
            contract.validate_ranking(good, 3),
        )
        legacy = {"order": [1, 0], "model_revision": contract.MODEL_REVISION}
        self.assertEqual(([1, 0], None), contract.validate_ranking(legacy, 2))
        for scores in (
            None,
            [1.0],
            [1.0, 2.0, float("nan")],
            [1.0, 2.0, True],
            [1.0, 2.0, "3"],
            # Scores that imply a different order than the one reported.
            [3.0, 0.0, -1.0],
        ):
            with self.subTest(scores=scores), self.assertRaises(ValueError):
                contract.validate_ranking({**good, "scores": scores}, 3)
        # Ties keep the earlier passage first, as the server orders them.
        self.assertEqual(
            [0, 1], contract.validate_order(contract.rank_scores([1, 1]), 2)
        )
        self.assertLessEqual(
            len(json.dumps(contract.rank_scores([-123.456789] * 20))),
            contract.MAX_RESPONSE_BYTES,
        )

    def test_a_score_too_large_to_compute_with_is_refused(self):
        """A caller expects ValueError here, not OverflowError."""
        reply = {**contract.rank_scores([2, 1]), "scores": [10**400, 1]}
        with self.assertRaisesRegex(ValueError, "invalid ranking scores"):
            contract.validate_ranking(reply, 2)
        with self.assertRaisesRegex(ValueError, "invalid ranking scores"):
            contract.rank_scores([1, -(10**400)])

    def test_only_the_producer_rounds_before_ordering(self):
        raw = [1.00001, 1.00004]
        reply = contract.rank_scores(raw)
        self.assertEqual(
            ([0, 1], [1.0, 1.0]), contract.validate_ranking(reply, 2)
        )
        with self.assertRaisesRegex(ValueError, "order disagrees"):
            contract.validate_ranking({**reply, "scores": raw}, 2)
        self.assertEqual(
            [1, 0],
            contract.validate_order(
                {**reply, "scores": raw, "order": [1, 0]}, 2
            ),
        )

    def test_lock_wait_and_inference_fit_the_request_deadline(self):
        # A request admitted after the longest wait must still be answered
        # before the API's deadline, or its ranking would only waste the GPU.
        self.assertGreater(contract.LOCK_WAIT_S, 0)
        self.assertLessEqual(
            contract.LOCK_WAIT_S + contract.INFERENCE_BUDGET_S,
            contract.REQUEST_DEADLINE_S,
        )
