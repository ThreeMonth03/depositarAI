"""Check the identity and coverage of reranker replay inputs."""

import copy

from depositarai.api.shared.rerank_replay import passage
from depositarai.reranker.contract import MODEL_DIGESTS, text_sha256
from tests.quality.fixtures import (
    ReviewFixture,
)
from tests.support.dataset_fixtures import (
    IDS,
)


class RelevanceQualityTests(ReviewFixture):
    def test_a_damaged_search_state_fails_the_review(self):
        value, _ = self.assessed_turn(
            "air-quality-english-pm25", ["relevant"], 1
        )
        value["response"]["result"]["state"] = ["rain"]
        report, row = self.evaluate_turn(value)
        self.assertEqual("failed", report["status"])
        self.assertIn("response_fields_missing", row["issues"])

    def test_missing_or_mismatched_replay_cannot_pass(self):
        for field in (
            "model_id",
            "model_revision",
            "model_sha256",
            "prompt_sha256",
            "release_id",
            "release_revision",
            "catalog_manifest_sha256",
            "bundle_id",
            "calls",
            "cache_hits",
            "inputs",
            "query",
            "wrong_card",
        ):
            with self.subTest(field=field):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant"], 1
                )
                replay = search["rerank_replay"]
                if field == "wrong_card":
                    replay["inputs"][0]["dataset_id"] = IDS[1]
                elif field == "query":
                    del replay["queries"][0]["text"]
                else:
                    del replay[field]
                report, row = self.evaluate_turn(value)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual("incomplete", report["topical_relevance"])
                self.assertEqual(1, report["summary"]["unmeasured_turn_count"])
                self.assertEqual(
                    ["reranker_replay_not_measured"], row["issues"]
                )
                self.assertEqual(
                    "not_measured",
                    row["relevance"]["reranker_replay"]["status"],
                )
                self.assertEqual(
                    1, row["relevance"]["top5"]["relevant_hit_count"]
                )

    def test_wrong_replay_version_digests_and_batch_cannot_pass(self):
        for field, replacement in (
            ("model_sha256", "e" * 64),
            ("prompt_sha256", "e" * 64),
            ("release_revision", "e" * 40),
            ("calls", [[1]]),
        ):
            with self.subTest(field=field):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant"], 1
                )
                search["rerank_replay"][field] = replacement
                report, row = self.evaluate_turn(value)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual(
                    "not_measured",
                    row["relevance"]["reranker_replay"]["status"],
                )

    def test_incomplete_or_duplicate_input_coverage_cannot_pass(self):
        for calls, hits in (
            ([], []),
            ([[0]], []),
            ([[0, 0, 1]], []),
            ([[0, 1], [1]], []),
            ([[0, 1]], [1]),
            ([[0]], [1, 1]),
        ):
            with self.subTest(calls=calls, cache_hits=hits):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant", "irrelevant"], 1
                )
                search["rerank_replay"].update(calls=calls, cache_hits=hits)
                report, row = self.evaluate_turn(value)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual(
                    "not_measured",
                    row["relevance"]["reranker_replay"]["status"],
                )

    def test_a_replay_from_before_16_bits_is_still_read(self):
        for digest in MODEL_DIGESTS.values():
            value, search = self.assessed_turn(
                "air-quality-english-pm25", ["relevant"], 1
            )
            search["rerank_replay"]["model_sha256"] = digest
            report, _ = self.evaluate_turn(value)
            self.assertEqual("passed", report["status"])

    def test_the_topic_of_the_search_can_have_chosen_the_names(self):
        value, search = self.assessed_turn(
            "air-quality-english-pm25", ["relevant"], 1
        )
        state = value["response"]["result"]["state"]
        first, second = names = [
            state["topic"] + " north.csv",
            "monthly mean pressure at each of the coastal stations.csv",
        ]
        self.bundle.display = {
            IDS[0]: {
                "resources": [
                    {"id": name, "name": name, "description": ""}
                    for name in (second, first)
                ]
            }
        }
        row = self.bundle.documents[0]
        row["notes"] = ""
        [entry] = search["rerank_replay"]["inputs"]
        entry["passage_sha256"] = text_sha256(
            passage(row | {"presentation": {"file_names": names}})
        )
        report, _ = self.evaluate_turn(value)
        self.assertEqual("passed", report["status"])
        words = state["topic"]
        for topic in ("", 5, "a\0b", None):
            with self.subTest(topic=topic):
                state["topic"] = topic
                _, row = self.evaluate_turn(value)
                self.assertEqual(
                    "not_measured",
                    row["relevance"]["reranker_replay"]["status"],
                )
        # The search also has words of the message that the topic lost.
        value["response"]["result"]["retrieval_text"] = {"query": words}
        _, row = self.evaluate_turn(value)
        self.assertEqual(
            "available", row["relevance"]["reranker_replay"]["status"]
        )

    def test_replay_accepts_explicit_partial_and_full_cache_hits(self):
        for calls, hits in (([[0]], [1]), ([], [0, 1])):
            with self.subTest(calls=calls, cache_hits=hits):
                value, search = self.assessed_turn(
                    "air-quality-english-pm25", ["relevant", "irrelevant"], 1
                )
                search["rerank_replay"].update(calls=calls, cache_hits=hits)
                report, row = self.evaluate_turn(value)
                self.assertEqual("passed", report["status"])
                self.assertEqual(
                    "available", row["relevance"]["reranker_replay"]["status"]
                )

    def test_replay_reconciles_hidden_candidates_with_the_same_turn(self):
        value, search = self.assessed_turn(
            "air-quality-english-pm25", ["relevant"], 1, candidates=IDS[:3]
        )
        replay = search["rerank_replay"]
        replay["calls"] = [[0], [1, 2]]
        report, row = self.evaluate_turn(value)
        self.assertEqual("passed", report["status"])
        self.assertEqual(
            "available", row["relevance"]["reranker_replay"]["status"]
        )

        inputs = [
            *replay["inputs"],
            {**replay["inputs"][0], "dataset_id": IDS[3]},
        ]
        for case, indices, calls, missing in (
            ("whole batch omitted", (0,), [[0]], "rerank_candidate_coverage"),
            (
                "one candidate omitted",
                (0, 1),
                [[0], [1]],
                "rerank_candidate_coverage",
            ),
            (
                "extra candidate",
                (0, 1, 2, 3),
                [[0], [1, 2, 3]],
                "rerank_candidate_coverage",
            ),
            (
                "candidate replaced at the same count",
                (0, 1, 3),
                [[0], [1, 2]],
                "rerank_candidate_coverage",
            ),
            (
                "no complete list",
                (0, 1, 2),
                [[0], [1, 2]],
                "rerank_candidates",
            ),
        ):
            with self.subTest(case=case):
                broken = copy.deepcopy(value)
                reply = broken["response"]
                reply["result"]["search"]["rerank_replay"].update(
                    inputs=[inputs[index] for index in indices], calls=calls
                )
                if case == "no complete list":
                    del reply["stages"]["rerank"]
                report, row = self.evaluate_turn(broken)
                self.assertEqual("incomplete", report["status"])
                self.assertEqual(
                    {"status": "not_measured", "missing": [missing]},
                    row["relevance"]["reranker_replay"],
                )
