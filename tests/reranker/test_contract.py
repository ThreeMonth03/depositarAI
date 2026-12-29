"""Check prompt projection, request bounds and ranking replies."""

import json
import unittest

from depositarai.reranker import contract


class ContractTests(unittest.TestCase):
    def test_prompt_and_metadata_projection(self):
        self.assertEqual(
            contract.prompt("query", "doc"), "question:query \n \n passage:doc"
        )
        card = {
            "title": "title",
            "notes": "n" * 20000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["PDF"],
            "resource_context": [],
        }
        self.assertEqual(
            contract.passage(card),
            (
                "Title: title\n"
                "Formats: PDF\n"
                "Tags: tag\n"
                "Organization: org\n"
                "Description: " + "n" * 20000
            )[:8192],
        )

    def test_grounded_resource_content_precedes_long_metadata_notes(self):
        card = {
            "title": "title",
            "notes": "metadata " * 4000,
            "tags": ["tag"],
            "organization_title": "org",
            "resource_formats": ["CSV", "PDF"],
            "resource_context": [
                {
                    "resource_id": "00000000-0000-0000-0000-000000000001",
                    "name": "Observation table",
                    "format": "CSV",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000001"
                    ),
                    "columns": ["station", "water temperature"],
                    "excerpt": "",
                },
                {
                    "resource_id": "00000000-0000-0000-0000-000000000002",
                    "name": "Observation report",
                    "format": "PDF",
                    "url": (
                        "https://data.depositar.io/dataset/a/resource/00000000-0000-0000-0000-000000000002"
                    ),
                    "columns": [],
                    "excerpt": "Measured coastal water temperature.",
                },
            ],
        }
        passage = contract.passage(card)
        self.assertEqual(len(passage), contract.MAX_PASSAGE_CHARS)
        self.assertLess(
            passage.index("CSV columns:"), passage.index("Description:")
        )
        self.assertLess(
            passage.index("PDF excerpt:"), passage.index("Description:")
        )
        self.assertIn("station, water temperature", passage)
        self.assertIn("Measured coastal water temperature.", passage)
        self.assertNotIn("https://", passage)
        self.assertNotIn("00000000-", passage)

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

    def test_lock_wait_and_inference_fit_the_request_deadline(self):
        # A request admitted after the longest wait must still be answered
        # before the API's deadline, or its ranking would only waste the GPU.
        self.assertGreater(contract.LOCK_WAIT_S, 0)
        self.assertLessEqual(
            contract.LOCK_WAIT_S + contract.INFERENCE_BUDGET_S,
            contract.REQUEST_DEADLINE_S,
        )
