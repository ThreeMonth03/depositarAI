"""Use actual evidence, independent expectations and one sealed catalog."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.ollama import AnswerModelClient
from depositarai.operations.evaluation import (
    model_replay,
    planner_trials,
    quality,
    turn_roles,
)
from depositarai.operations.evaluation.planner_cases import (
    Expected,
    Group,
    Trial,
)
from depositarai.quality.evaluator import evaluate
from depositarai.trace.quality import capture
from depositarai.trace.store import TraceStore
from tests.quality.fixtures import non_search
from tests.support.model_requests import OurModel

from .fixtures import (
    CSV,
    DATASET,
    IDENTIFIER,
    OTHER,
    event,
    plan,
    sealed_bundle,
)

PDF = {"mode": "any", "include": ["PDF"], "exclude": []}


class ReplayTransport:
    pinned = False

    def __init__(self, store):
        self.store = store
        self.sent = []

    def send(self, request, **limits):
        self.sent.append(request.body)
        key = request.method, urlsplit(request.url).path, request.body
        return self.store.ask(key)


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bundle, self.manifest = sealed_bundle(self, self.base)
        self.store = TraceStore(self.base / "traces")
        self.store.append(event(manifest=self.manifest))
        self.store.append(event(2, manifest=self.manifest))
        self.assertTrue(self.store.seal(IDENTIFIER))

    def convert(self, *, exported=None, expected=None, manifest=None):
        return capture(
            exported or self.store.export(IDENTIFIER),
            expected or plan(),
            "climate",
            CatalogBundle.load(
                self.bundle, expected_manifest_sha256=manifest or self.manifest
            ),
        )

    def test_count_page_keeps_its_answer_for_evaluation(self):
        exported = self.store.export(IDENTIFIER)
        output = exported["events"][0]["output"]
        output.update(
            reason="catalog_count_page", notices=["有 1 筆資料集符合：CSV。"]
        )
        search = output["search"]
        search.update(
            ranking="catalog-selection",
            rerank_status="not_run",
            filter_scope="catalog_selection",
            rerank_replay=None,
            relevant_count=None,
        )
        search["cards"][0]["rerank_score"] = None
        expected = plan()
        turns = expected["cases"][0]["turns"]
        turns[0]["expected"]["reason"] = "catalog_count"
        for notices, issues in (
            (output["notices"], []),
            ([], ["count_answer_missing"]),
        ):
            output["notices"] = notices
            captured = self.convert(exported=exported, expected=expected)
            result = evaluate(captured)["cases"][0]["turns"][0]
            self.assertEqual("catalog_count", result["reason"])
            self.assertEqual(issues, result["issues"])

    def test_count_answers_use_the_first_notice_or_the_text_reply(self):
        from depositarai.quality.turn_check import check_turn
        from tests.quality.fixtures import turn

        text = non_search("ok", "catalog_count")
        result = text["response"]["result"]
        for answer in (
            "No dataset matches: CSV.",
            "No confirmed match: CSV.",
            "沒有資料集符合：CSV。",
            "沒有確認符合的資料集：CSV。",
            "The catalog has 1,234 datasets.",
            "目錄共有 1,234 筆資料集。",
        ):
            with self.subTest(answer=answer):
                result["message"] = answer
                report, state = check_turn(text, 1, None)
                self.assertEqual([], report["issues"])
                self.assertIsNone(state)

        page = turn(None)
        page["expected"]["reason"] = "catalog_count"
        result = page["response"]["result"]
        result["search"].update(
            ranking="catalog-selection", rerank_status="not_run"
        )
        result.update(reason="catalog_count", notices=["Missing PDF"])
        for answer in (
            "1 dataset matches: CSV.",
            "2 datasets match: CSV.",
            "有 2 筆資料集符合：CSV。",
        ):
            with self.subTest(answer=answer):
                result["followup_notice"] = answer
                report, state = check_turn(page, 1, None)
                self.assertEqual([], report["issues"])
                self.assertEqual(result["state"], state)
                del result["followup_notice"]
                result["notices"] = [answer, "Missing PDF"]
                self.assertEqual([], check_turn(page, 1, None)[0]["issues"])
                result["notices"].reverse()
                report, _ = check_turn(page, 1, None)
                self.assertIn("count_answer_missing", report["issues"])
        for answer in (
            "See 2 datasets match: CSV.",
            "1,,2 datasets match: CSV.",
            "The catalog has 1, datasets.",
            "目錄共有 1,2 筆資料集。",
            "有 2,, 筆資料集符合：CSV。",
        ):
            with self.subTest(answer=answer):
                result["notices"] = [answer]
                report, _ = check_turn(page, 1, None)
                self.assertIn("count_answer_missing", report["issues"])

    def test_answer_keys_never_reach_a_request(self):
        def run(name, key, answer):
            captured = self.convert(expected=key)
            row = captured["cases"][0]["turns"][0]
            report = evaluate(captured, key)
            trial = Trial(turn_roles.RecordedTurn(query=row["query"]), answer)
            rest = planner_trials.groups()["en"][0].trials
            group = Group("climate", (trial, rest[1], rest[2]))
            reply = json.dumps(
                {
                    "topic": "climate",
                    "kind": "new_search",
                    "roles": {"1": "include", "2": "include"},
                }
            )
            wire = OurModel(reply)
            store = model_replay.ModelReplay("https://example.invalid", wire)
            transport = ReplayTransport(store)
            planner = AnswerModelClient(transport)
            path = self.base / name
            with patch.object(
                planner_trials, "groups", return_value={"en": (group,)}
            ):
                planner_trials.main([str(path)], planner)
            score = json.loads(path.read_text().splitlines()[0])["score"]
            # Replay the complete captured row, including its answer key.
            source = self.base / "input"
            source.write_text(json.dumps(row))
            output = path.with_suffix(".jsonl")
            turn_roles.main([str(source), str(output)], planner)
            self.assertIsNone(json.loads(output.read_text())["error"])
            self.assertTrue(wire.requests)
            self.assertTrue(transport.sent)
            self.assertEqual(
                [body for _, body in wire.requests],
                list(dict.fromkeys(transport.sent)),
            )
            return report, score, transport.sent

        original = plan()
        state = SearchState.model_validate(
            {
                "topic": "climate",
                "time": {"start": "2024", "end": "2024"},
                "formats": CSV,
            }
        )
        report, score, sent = run(
            "original", original, Expected(state, "new_search")
        )
        self.assertEqual("passed", report["status"])
        self.assertEqual([], score["failures"])

        changed = copy.deepcopy(original)
        expected = changed["cases"][0]["turns"][0]["expected"]
        expected.update(
            time={"start": "1987", "end": "1987"},
            formats=PDF,
            topic_concepts=[["marker-topic"]],
            relevance_case={
                "category": "marker-category",
                "examples": [
                    {"verdict": "irrelevant", "evidence": "marker-evidence"}
                ],
            },
        )
        changed["cases"][0]["turns"][1]["expected"].update(
            retain_topic=False, topic_changed=True
        )
        other = Expected(
            state.updated({"topic": "marker-state"}),
            kind="record_question",
            rank=2,
            count_scope=SearchState(topic="marker-scope"),
            notices=("marker-notice",),
            concepts=(("marker-concept",),),
        )
        revised, changed_score, repeated = run("changed", changed, other)
        self.assertIn(
            "topic_mismatch", revised["cases"][0]["turns"][0]["issues"]
        )
        self.assertIn("topic", changed_score["failures"])
        self.assertNotEqual(report["plan_sha256"], revised["plan_sha256"])
        self.assertEqual(sent, repeated)
        self.assertNotIn(b"marker-", b"".join(repeated))

    def test_capture_preserves_the_days_of_the_turns_across_midnight(self):
        exported = self.store.export(IDENTIFIER)
        exported["events"][1]["timestamp"] = "2026-11-13T00:00:00+00:00"
        value = self.convert(exported=exported)
        self.assertEqual(value["capture_dates"], ["2026-11-12", "2026-11-13"])

    def test_capture_keeps_recall_and_fusion_without_recall_scores(self):
        recorded = event(manifest=self.manifest)
        stages = recorded["stages"]
        stages["status"].update(
            bm25="executed", vector="executed", rrf="executed"
        )
        hits = [{"dataset_id": DATASET, "score": 1.0}]
        stages["bm25"] = [{"form": 0, "candidates": hits}]
        stages["vector"] = [{"form": 1, "candidates": hits}]
        stages["rrf"] = hits
        store = TraceStore(self.base / "recall")
        store.append(recorded)
        store.append(event(2, manifest=self.manifest))
        self.assertTrue(store.seal(IDENTIFIER))
        value = self.convert(exported=store.export(IDENTIFIER))
        row = value["cases"][0]["turns"][0]["response"]["stages"]
        expected = [{"dataset_id": DATASET}]
        self.assertEqual(expected, row["bm25"][0]["candidates"])
        self.assertEqual(expected, row["vector"][0]["candidates"])
        self.assertEqual(1, row["vector"][0]["form"])
        self.assertEqual(expected, row["rrf"])
        self.assertEqual(stages["rerank"], row["rerank"])

    def test_independent_two_turn_plan_matches_sealed_metadata(self):
        value = self.convert()
        report = evaluate(value, plan())
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["summary"]["passed_turn_count"], 2)
        metadata = value["cases"][0]["turns"][0]["source_metadata"][DATASET]
        self.assertEqual(metadata["resource_formats"], ["CSV"])

    def test_each_turn_shows_whether_it_has_scores(self):
        store = TraceStore(self.base / "scores")
        for turn, score in ((1, None), (2, 3.5)):
            store.append(
                event(
                    turn,
                    identifier=OTHER,
                    manifest=self.manifest,
                    score=score,
                )
            )
        self.assertTrue(store.seal(OTHER))
        value = self.convert(exported=store.export(OTHER))
        report = evaluate(value, plan())
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["summary"]["passed_turn_count"], 2)
        search = value["cases"][0]["turns"][1]["response"]["result"]["search"]
        self.assertEqual(3.5, search["cards"][0]["rerank_score"])
        self.assertEqual(1, search["relevant_count"])
        # Turn one has no scores, so the report still lists them.
        self.assertIn("reranker_scores", report["unavailable_trace"])
        first = value["cases"][0]["turns"][0]["response"]["result"]["search"]
        first["cards"][0]["rerank_score"] = 1.5
        self.assertNotIn(
            "reranker_scores", evaluate(value, plan())["unavailable_trace"]
        )

    def test_the_catalog_and_not_the_capture_proves_each_card(self):
        bundle = CatalogBundle.load(
            self.bundle, expected_manifest_sha256=self.manifest
        )
        for change, issue in (
            ({"resource_formats": ["PDF"]}, "formats_source_mismatch"),
            ({"dataset_id": OTHER}, "source_metadata_missing"),
        ):
            value = self.convert()
            row = value["cases"][0]["turns"][0]
            [card] = row["response"]["result"]["search"]["cards"]
            [metadata] = row["source_metadata"].values()
            metadata = {**metadata, "resource_declared_formats": None}
            card.update(change)
            metadata.update(change)
            row["source_metadata"] = {card["dataset_id"]: metadata}
            report = evaluate(value, plan(), bundle=bundle)
            issues = report["cases"][0]["turns"][0]["issues"]
            self.assertIn(issue, issues)

        # A card of a refusal is reported too, though the catalog lacks it.
        row["response"] = non_search("rejected", "off_topic")["response"]
        report = evaluate(value, plan(), bundle=bundle)
        issues = report["cases"][0]["turns"][0]["issues"]
        self.assertIn("unexpected_source_metadata", issues)

    def test_another_catalog_than_the_bundle_is_no_score(self):
        value = self.convert()
        search = value["cases"][0]["turns"][1]["response"]["result"]["search"]
        search["catalog_manifest_sha256"] = "c" * 64
        path = self.base / "capture.json"
        path.write_text(json.dumps(value))
        output = io.StringIO()
        with redirect_stdout(output):
            code = quality.main(
                [
                    f"--input={path}",
                    f"--bundle={self.bundle}",
                    f"--expected-manifest-sha256={self.manifest}",
                ]
            )
        self.assertEqual(2, code)
        self.assertIn("--bundle", json.loads(output.getvalue())["error"])

    def test_sealed_trace_supplies_replay_evidence_but_needs_a_separate_review(
        self,
    ):
        store = TraceStore(self.base / "replay")
        bundle = CatalogBundle.load(
            self.bundle,
            expected_manifest_sha256=self.manifest,
            retain_display=True,
        )
        recorded = event(
            identifier=OTHER, manifest=self.manifest, bundle=bundle
        )
        store.append(recorded)
        self.assertTrue(store.seal(OTHER))
        expected = plan()
        first = expected["cases"][0]["turns"][0]
        expected["cases"][0]["turns"] = [first]
        first["expected"]["relevance_case"] = {
            "category": "cross-language",
            "examples": [
                {"verdict": "relevant", "evidence": "Climate observations"}
            ],
        }
        value = self.convert(exported=store.export(OTHER), expected=expected)
        row = value["cases"][0]["turns"][0]
        self.assertEqual(
            recorded["output"]["search"]["rerank_replay"],
            row["response"]["result"]["search"]["rerank_replay"],
        )
        report = evaluate(value, expected, bundle=bundle)
        self.assertEqual("incomplete", report["status"])
        self.assertEqual(
            1, report["relevance_summary"]["replay_available_turn_count"]
        )
        row["relevance_review"] = {
            "catalog_manifest_sha256": self.manifest,
            "judgments": {DATASET: "relevant"},
        }
        self.assertEqual(
            "passed", evaluate(value, expected, bundle=bundle)["status"]
        )
        replay = row["response"]["result"]["search"]["rerank_replay"]
        for key, invalid in (
            ("bundle_id", "f" * 64),
            ("catalog_manifest_sha256", "f" * 64),
            ("passage_version", 1),
            ("inputs", [{**replay["inputs"][0], "passage_sha256": "f" * 64}]),
            ("queries", [{"sha256": replay["queries"][0]["sha256"]}]),
        ):
            with self.subTest(field=key):
                previous, replay[key] = replay[key], invalid
                broken = evaluate(value, expected, bundle=bundle)
                self.assertEqual("incomplete", broken["status"])
                self.assertEqual(
                    0,
                    broken["relevance_summary"]["replay_available_turn_count"],
                )
                replay[key] = previous

    def test_actual_card_error_survives_adapter_and_fails_evaluator(self):
        exported = self.store.export(IDENTIFIER)
        card = exported["events"][0]["output"]["search"]["cards"][0]
        card["temporal_coverage"]["start"] = "2021"
        value = self.convert(exported=exported)
        report = evaluate(value, plan())
        self.assertEqual(report["status"], "failed")
        self.assertIn(
            "coverage_source_mismatch",
            report["cases"][0]["turns"][0]["issues"],
        )
        self.assertEqual(
            value["cases"][0]["turns"][0]["response"]["result"]["search"][
                "cards"
            ][0]["temporal_coverage"]["start"],
            "2021",
        )

    def test_mismatched_plan_query_or_bundle_is_rejected(self):
        expected = plan()
        expected["cases"][0]["turns"][0]["query"] = (
            "unrelated independent query"
        )
        with self.assertRaisesRegex(ValueError, "plan_query_mismatch"):
            self.convert(expected=expected)
        with self.assertRaises(BundleError):
            self.convert(manifest="e" * 64)
        exported = self.store.export(IDENTIFIER)
        exported["events"][1]["identities"]["catalog_manifest_sha256"] = (
            "e" * 64
        )
        with self.assertRaisesRegex(ValueError, "identity_mismatch"):
            self.convert(exported=exported)
        for field in ("parsed_conditions", "applied_conditions"):
            exported = self.store.export(IDENTIFIER)
            search = exported["events"][1]["output"]["search"]
            search[field]["time"] = None
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "identity_mismatch"),
            ):
                self.convert(exported=exported)

    def test_missing_source_revision_is_not_claimed_as_bound_evidence(self):
        exported = self.store.export(IDENTIFIER)
        for row in exported["events"]:
            row["identities"]["bff_revision"] = None
            row["unavailable_trace"].append("bff_identity")
        with self.assertRaisesRegex(ValueError, "source_identity_unavailable"):
            self.convert(exported=exported)

    def test_expected_is_never_derived_from_actual(self):
        expected = plan()
        expected["cases"][0]["turns"][1]["expected"]["formats"] = PDF
        value = self.convert(expected=expected)
        self.assertEqual(
            value["cases"][0]["turns"][1]["expected"]["formats"], PDF
        )
        self.assertEqual(evaluate(value, expected)["status"], "failed")

    def test_unsealed_gapped_or_missing_prefix_is_rejected(self):
        base = self.store.export(IDENTIFIER)
        for problem in ("unsealed", "gap", "missing", "incomplete"):
            value = copy.deepcopy(base)
            if problem == "unsealed":
                value["manifest"]["sealed"] = False
            elif problem == "gap":
                value["manifest"]["gaps"] = [
                    {"turn": 3, "status": "queue_full"}
                ]
            elif problem == "missing":
                value["events"].pop(0)
            else:
                value["events"][1]["capture"]["complete"] = False
            with (
                self.subTest(problem=problem),
                self.assertRaisesRegex(ValueError, "trace_quality_incomplete"),
            ):
                self.convert(exported=value)

    def test_a_turn_without_a_model_or_a_skipped_version_is_rejected(self):
        exported = self.store.export(IDENTIFIER)
        exported["events"][1]["identities"]["backend_revision"] = None
        with self.assertRaisesRegex(ValueError, "search_prefix_required"):
            self.convert(exported=exported)

        for number, status, version in (
            (0, "unavailable", 0),
            (0, "degraded", 1),
            (1, "ok", 1),
        ):
            exported = self.store.export(IDENTIFIER)
            row = exported["events"][number]
            row["output"].update(status=status, version=version)
            if status != "ok":
                row["state_after"] = row["state_before"]
                row["output"]["state"] = row["state_before"]
            with (
                self.subTest(status=status, version=version),
                self.assertRaisesRegex(ValueError, "search_prefix_required"),
            ):
                self.convert(exported=exported)

    def test_full_prefix_only_and_no_arbitrary_twenty_turn_split(self):
        expected = plan()
        expected["cases"][0]["turns"] = expected["cases"][0]["turns"][:1]
        self.assertEqual(
            len(self.convert(expected=expected)["cases"][0]["turns"]), 1
        )
        expected = plan()
        expected["cases"][0]["turns"] = expected["cases"][0]["turns"] * 5
        with self.assertRaises(ValueError):
            self.convert(expected=expected)

    def test_prefix_rejects_prior_state_and_changed_consent_identity(self):
        exported = self.store.export(IDENTIFIER)
        exported["events"][0]["state_before"]["topic"] = (
            "prior unconsented topic"
        )
        with self.assertRaisesRegex(ValueError, "fresh_prefix_required"):
            self.convert(exported=exported)
        for field, value in (
            ("epoch", 1),
            ("consented_at", "2026-10-02T00:00:00+00:00"),
            ("capture_config_sha256", "e" * 64),
            ("bff_revision", "f" * 40),
        ):
            exported = self.store.export(IDENTIFIER)
            second = exported["events"][1]
            target = second if field == "epoch" else second["identities"]
            if field == "consented_at":
                target = second["consent"]
            target[field] = value
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "session_identity_changed"),
            ):
                self.convert(exported=exported)
        for field in ("pending_before", "state_before"):
            exported = self.store.export(IDENTIFIER)
            second = exported["events"][1]
            if field == "pending_before":
                second[field] = "Which year?"
            else:
                for state in (
                    second[field],
                    second["state_after"],
                    second["output"]["state"],
                ):
                    state["topic"] = "another topic"
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "state_discontinuous"),
            ):
                self.convert(exported=exported)
