"""Keep operator exports private and stdout free of captured payloads."""

import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path

import pytest

from search.api.shared.stages import StageTrace
from search.catalog.bundle import CatalogBundle
from search.reranker.contract import text_sha256
from search.trace.cli import main
from search.trace.limits import TraceLimits
from search.trace.store import TraceStore

from . import fixtures
from .fixtures import (
    DATASET,
    IDENTIFIER,
    event,
    event_v4,
    event_v5,
    event_v6,
    overview_update,
    plan,
    sealed_bundle,
)

pytestmark = [pytest.mark.web, pytest.mark.web_common, pytest.mark.web_trace]

UNDISPLAYED = "00000000-0000-4000-8000-000000000002"


class CLITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "traces"
        self.store = TraceStore(self.root)

    def run_cli(self, command, *arguments):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main([command, "--root", str(self.root), *arguments])
        value = json.loads(output.getvalue())
        self.assertNotIn("climate 2024 CSV", output.getvalue())
        self.assertNotIn("Climate observations", output.getvalue())
        return code, value

    def test_replay_reports_earliest_failure_and_honestly_lists_missing_turns(
        self,
    ):
        first, second = event_v5(1), fixtures.event_v7(2)
        first["stages"]["status"].update(Read="failed", rerank="failed")
        self.store.append(first)
        self.store.append(second)
        trace = StageTrace()
        trace.overview_input([None, None])
        trace.overview_candidate([1], "unsupported_time")
        trace.overview_candidate([1], "metadata_fallback")
        update = overview_update(second)
        stage = trace.overview_data([DATASET], "ok")
        self.assertEqual("all_removed", stage["reason"])
        update["overview_update"] = stage
        self.assertEqual("captured", self.store.attach_overview(update))
        self.store.gap(IDENTIFIER, 3, "queue_full")
        self.store.append(event(4))
        fifth = dict(fixtures.event_v7(), turn=5, request_id="5" * 32)
        self.store.append(fifth)
        self.assertEqual(
            "captured", self.store.attach_overview(overview_update(fifth))
        )
        destination = self.base / "export"
        code, _ = self.run_cli(
            "export", "--session", IDENTIFIER, "--output", str(destination)
        )
        self.assertEqual(0, code)
        exported = json.loads((destination / "turn-002.json").read_bytes())
        self.assertEqual(7, exported["trace_version"])
        self.assertEqual(stage, exported["overview"])
        rows = self._replay_rows(
            "--root", str(self.root), "--session", IDENTIFIER
        )
        self.assertEqual(rows, self._replay_rows("--export", str(destination)))
        self.assertIn("| 1 | planning | — | trace |", rows)
        self.assertIn(
            "| 2 | none recorded | some overview candidates | trace |", rows
        )
        self.assertIn("| 3 | unknown | turn event | trace |", rows)
        self.assertIn("| 4 | unknown | turn stages, overview | trace |", rows)
        self.assertIn("| 5 | overview | — | trace |", rows)
        self.assertNotIn("資料", rows)
        self.assertNotIn(IDENTIFIER, rows)

    def _replay_rows(self, *options):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["replay", *options])
        self.assertEqual(0, code)
        return output.getvalue()

    def test_quality_reads_legacy_and_current_overviews_in_one_session(self):
        bundle, manifest = sealed_bundle(self, self.base)
        self.store.append(fixtures.event_v6(manifest=manifest))
        second = fixtures.event_v7(2, manifest=manifest)
        self.store.append(second)
        self.assertEqual(
            "captured", self.store.attach_overview(overview_update(second))
        )
        self.assertTrue(self.store.seal(IDENTIFIER))
        expected = self.base / "plan.json"
        expected.write_text(json.dumps(plan()))
        expected.chmod(0o600)
        destination = self.base / "quality"
        code, summary = self.run_cli(
            "quality",
            "--session",
            IDENTIFIER,
            "--output",
            str(destination),
            "--plan",
            str(expected),
            "--case",
            "climate",
            "--bundle",
            str(bundle),
            "--manifest",
            manifest,
        )
        self.assertEqual(0, code, summary)
        report = json.loads((destination / "report.json").read_bytes())
        self.assertEqual(2, report["summary"]["passed_turn_count"])

    def test_replay_continues_past_missing_stage_evidence_in_each_source(self):
        for turn in range(1, 8):
            value = event_v4() if turn == 5 else event_v5()
            if turn == 7:
                value["stages"]["status"].update(
                    bm25="unmeasured", vector="unmeasured"
                )
            self.store.append(
                dict(value, turn=turn, request_id=f"{turn:032x}")
            )
        destination = self.base / "export"
        self.assertEqual(
            0,
            self.run_cli(
                "export", "--session", IDENTIFIER, "--output", str(destination)
            )[0],
        )
        for directory in (self.root / IDENTIFIER, destination):
            self._remove_observations(directory)
        direct = self._replay_rows(
            "--root", str(self.root), "--session", IDENTIFIER
        )
        self.assertEqual(
            direct, self._replay_rows("--export", str(destination))
        )
        self.assertIn("| 1 | unknown | turn stages | trace |", direct)
        self.assertIn("| 2 | unknown | turn stages | trace |", direct)
        self.assertIn("| 3 | unknown | overview | trace |", direct)
        self.assertIn(
            "| 4 | unknown | turn stages, overview | trace |", direct
        )
        self.assertIn(
            "| 5 | unknown | turn stages, overview | trace |", direct
        )
        self.assertIn("| 6 | none recorded | — | trace |", direct)
        self.assertIn("| 7 | unknown | bm25, vector | trace |", direct)

    def _remove_observations(self, directory):
        for turn in range(1, 5):
            path = directory / f"turn-{turn:03d}.json"
            value = json.loads(path.read_bytes())
            if turn == 1:
                del value["stages"]["rerank"]
            elif turn == 2:
                del value["stages"]["status"]["bm25"]
            elif turn == 3:
                value["overview"].update(
                    status="failed", reason="evidence_unavailable"
                )
            else:
                value["stages"] = None
                del value["overview"]
            path.write_text(json.dumps(value))

    def test_replay_export_counts_actual_file_bytes_against_session_limit(
        self,
    ):
        for turn in (1, 2):
            self.store.append(event_v5(turn))
        destination = self.base / "export"
        code, _ = self.run_cli(
            "export", "--session", IDENTIFIER, "--output", str(destination)
        )
        self.assertEqual(0, code)
        records = list(destination.iterdir())
        size = sum(path.stat().st_size for path in records)
        config = self.base / "limits.json"
        config.write_text(json.dumps({"max_session_bytes": size}))
        config.chmod(0o600)
        args = ["--export", str(destination), "--limits", str(config)]
        self.assertIn("| 2 |", self._replay_rows(*args))
        with (destination / "turn-002.json").open("ab") as event_file:
            event_file.write(b" ")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(2, main(["replay", *args]))
        self.assertEqual(
            "trace_operation_failed", json.loads(output.getvalue())["error"]
        )

    def test_inspect_then_export_twenty_turns_to_private_new_directory(self):
        for turn in range(1, 21):
            self.store.append(event(turn))
        self.store.seal(IDENTIFIER)
        code, value = self.run_cli("inspect", "--session", IDENTIFIER)
        self.assertEqual(code, 0)
        self.assertEqual(value["sessions"][0]["turns"], 20)
        destination = self.base / "export"
        code, value = self.run_cli(
            "export", "--session", IDENTIFIER, "--output", str(destination)
        )
        self.assertEqual(code, 0, value)
        self.assertTrue(value["complete"])
        exported = json.loads((destination / "manifest.json").read_bytes())
        self.assertEqual(
            value["expires_at"], exported["manifest"]["expires_at"]
        )
        self.assertEqual(len(exported["event_files"]), 20)
        self.assertEqual(len(list(destination.iterdir())), 21)
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o700)
        for name in exported["event_files"]:
            path = destination / name
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertIn("input", json.loads(path.read_bytes()))

    def test_raw_unsealed_export_is_honestly_incomplete(self):
        self.store.append(event())
        code, value = self.run_cli(
            "export",
            "--session",
            IDENTIFIER,
            "--output",
            str(self.base / "export"),
        )
        self.assertEqual(code, 0, value)
        self.assertFalse(value["complete"])

    def test_unknown_input_and_colliding_output_get_fixed_diagnostic(self):
        code, value = self.run_cli("delete", "--session", "../secret-sentinel")
        self.assertEqual(code, 2)
        self.assertEqual(
            value, {"status": "unavailable", "error": "trace_operation_failed"}
        )
        self.store.append(event())
        destination = self.base / "export"
        destination.mkdir(mode=0o700)
        sentinel = destination / "foreign"
        sentinel.write_text("preserve")
        code, value = self.run_cli(
            "export", "--session", IDENTIFIER, "--output", str(destination)
        )
        self.assertEqual(code, 2)
        self.assertEqual(sentinel.read_text(), "preserve")

    def test_delete_and_expiry_prune_are_local_id_bound(self):
        self.store.append(event())
        code, value = self.run_cli("delete", "--session", IDENTIFIER)
        self.assertEqual((code, value["removed"]), (0, True))
        expired = TraceStore(
            self.root,
            replace(TraceLimits(), ttl_seconds=1),
            clock=lambda: 1000,
        )
        expired.append(event())
        code, value = self.run_cli("prune")
        self.assertEqual((code, value["removed"]), (0, 1))

    def test_private_config_is_bounded_and_unknown_fields_do_not_leak(self):
        path = self.base / "limits.json"
        path.write_text(json.dumps({"max_turns": 21}))
        path.chmod(0o600)
        code, value = self.run_cli("inspect", "--limits", str(path))
        self.assertEqual(code, 0, value)
        path.write_text(json.dumps({"secret-sentinel": "never print"}))
        code, value = self.run_cli("inspect", "--limits", str(path))
        self.assertEqual(code, 2)
        self.assertEqual(value["error"], "trace_operation_failed")

    def test_quality_uses_independent_plan_matching_bundle_and_private_output(
        self,
    ):
        bundle, manifest = sealed_bundle(self, self.base)
        self.store.append(event(manifest=manifest))
        self.store.append(event(2, manifest=manifest))
        self.store.seal(IDENTIFIER)
        destination = self.base / "quality"
        arguments = self._quality_arguments(bundle, manifest, plan())
        code, value = self.run_cli("quality", *arguments)
        self.assertEqual((code, value["quality"]), (0, "passed"))
        self.assertEqual(
            value["expires_at"],
            self.store.inspect(IDENTIFIER)[0]["expires_at"],
        )
        report = json.loads((destination / "report.json").read_bytes())
        self.assertEqual(report["summary"]["passed_turn_count"], 2)
        self.assertEqual(
            stat.S_IMODE((destination / "capture.json").stat().st_mode), 0o600
        )
        arguments[-1] = "e" * 64
        code, value = self.run_cli("quality", *arguments)
        self.assertEqual(code, 2)
        self.assertEqual(value["error"], "trace_operation_failed")

    def _quality_arguments(self, bundle, manifest, plan_value):
        expected = self.base / "plan.json"
        expected.write_text(json.dumps(plan_value))
        expected.chmod(0o600)
        return [
            "--session",
            IDENTIFIER,
            "--output",
            str(self.base / "quality"),
            "--plan",
            str(expected),
            "--case",
            "climate",
            "--bundle",
            str(bundle),
            "--manifest",
            manifest,
        ]

    def test_quality_marks_v4_replay_without_full_candidate_evidence(self):
        path, manifest, bundle, first = self._quality_replay_fixture(event_v4)
        second = event_v4(2, manifest=manifest, bundle=bundle)
        second["output"]["search"]["rerank_replay"] = None
        self.store.append(first)
        self.store.append(second)
        self.assertTrue(self.store.seal(IDENTIFIER))

        report = self._quality_report(path, manifest)
        self._assert_only_first_replay_unmeasured(report, "rerank_candidates")

    def test_quality_marks_v5_replay_without_full_candidate_evidence(self):
        path, manifest, bundle, first = self._quality_replay_fixture(event_v5)
        second = event_v5(2, manifest=manifest, bundle=bundle)
        second["stages"]["status"]["rerank"] = "executed"
        second["stages"]["rerank"] = [{"dataset_id": DATASET, "score": 4.5}]
        self.store.append(first)
        self.store.append(second)
        self.assertTrue(self.store.seal(IDENTIFIER))

        report = self._quality_report(path, manifest)
        self._assert_only_first_replay_unmeasured(report, "rerank_candidates")

    def test_quality_marks_only_turn_missing_a_displayed_replay_input(self):
        path, manifest, bundle, first = self._quality_replay_fixture()
        replay = self._add_undisplayed_input(first)
        self._seal_quality_turns(first, manifest, bundle)

        del replay["inputs"][0]
        replay["calls"] = [[0]]
        self._check_unmeasured_turn(first, path, manifest)

    def test_quality_marks_only_turn_missing_its_entire_replay_batch(self):
        path, manifest, bundle, first = self._quality_replay_fixture()
        self._seal_quality_turns(first, manifest, bundle)

        first["output"]["search"]["rerank_replay"].update(inputs=[], calls=[])
        self._check_unmeasured_turn(first, path, manifest)

    def test_quality_marks_only_turn_missing_a_querys_entire_replay_batch(
        self,
    ):
        path, manifest, bundle, first = self._quality_replay_fixture()
        replay = self._add_undisplayed_input(first)
        query = first["input"]["query"]
        replay["queries"].append({"text": query, "sha256": text_sha256(query)})
        replay["inputs"][1]["query_index"] = 1
        replay["calls"] = [[0], [1]]
        self._seal_quality_turns(first, manifest, bundle)

        replay["inputs"].pop()
        replay["calls"].pop()
        self._check_unmeasured_turn(
            first, path, manifest, error="unused reranker replay query"
        )

    def test_quality_marks_v6_replay_without_stages(self):
        self._check_v6_missing_rerank_stage()

    def test_quality_marks_v6_replay_without_rerank_stage_status(self):
        self._check_v6_missing_rerank_stage(missing_status=True)

    def test_quality_marks_v6_null_replay_without_stages(self):
        self._check_v6_missing_rerank_stage(null_replay=True)

    def test_quality_marks_v6_null_replay_without_rerank_stage_status(self):
        self._check_v6_missing_rerank_stage(
            missing_status=True, null_replay=True
        )

    def _check_v6_missing_rerank_stage(
        self, *, missing_status=False, null_replay=False
    ):
        path, manifest, bundle, first = self._quality_replay_fixture()
        self._seal_quality_turns(first, manifest, bundle)
        if null_replay:
            first["output"]["search"]["rerank_replay"] = None
        if missing_status:
            del first["stages"]["status"]["rerank"]
            error = "missing stage status"
        else:
            del first["stages"]
            error = "Field required"

        report = self._check_damaged_replay(first, path, manifest, error=error)
        self._assert_only_first_replay_unmeasured(report, "rerank_candidates")

    def test_quality_passes_v6_null_replay_with_complete_stages(self):
        path, manifest, bundle, first = self._quality_replay_fixture()
        first["output"]["search"]["rerank_replay"] = None
        self._seal_quality_turns(first, manifest, bundle)

        report = self._quality_report(path, manifest, quality="passed")
        self.assertEqual(2, report["summary"]["passed_turn_count"])
        self.assertEqual(0, report["summary"]["unmeasured_turn_count"])

    def test_quality_passes_two_complete_v6_replays(self):
        path, manifest, bundle, first = self._quality_replay_fixture()
        self._seal_quality_turns(first, manifest, bundle)

        report = self._quality_report(path, manifest, quality="passed")
        self.assertEqual(2, report["summary"]["passed_turn_count"])
        self.assertEqual(0, report["summary"]["unmeasured_turn_count"])

    def _quality_replay_fixture(self, make_event=event_v6):
        path, manifest = sealed_bundle(self, self.base)
        bundle = CatalogBundle.load(path, expected_manifest_sha256=manifest)
        first = make_event(manifest=manifest, bundle=bundle)
        return path, manifest, bundle, first

    @staticmethod
    def _add_undisplayed_input(first):
        replay = first["output"]["search"]["rerank_replay"]
        replay["inputs"].append(
            dict(replay["inputs"][0], dataset_id=UNDISPLAYED)
        )
        replay["calls"] = [[0, 1]]
        first["stages"]["rerank"].append(
            {"dataset_id": UNDISPLAYED, "score": -3.0}
        )
        return replay

    def _seal_quality_turns(self, first, manifest, bundle):
        self.store.append(first)
        self.store.append(event_v6(2, manifest=manifest, bundle=bundle))
        self.assertTrue(self.store.seal(IDENTIFIER))

    def _check_damaged_replay(
        self,
        first,
        path,
        manifest,
        *,
        error="invalid reranker replay coverage",
        expected=None,
    ):
        with self.assertRaisesRegex(ValueError, error):
            self.store.append(first)
        stored = self.root / IDENTIFIER / "turn-001.json"
        stored.write_text(json.dumps(first))
        return self._quality_report(path, manifest, expected=expected)

    def _quality_report(
        self, path, manifest, *, expected=None, quality="incomplete"
    ):
        args = self._quality_arguments(path, manifest, expected or plan())
        code, summary = self.run_cli("quality", *args)
        self.assertEqual(0, code, summary)
        self.assertEqual(quality, summary["quality"])
        report_path = self.base / "quality" / "report.json"
        report = json.loads(report_path.read_bytes())
        self.assertEqual(
            report["summary"]["unmeasured_turn_count"],
            summary["unmeasured_turn_count"],
        )
        return report

    def _check_unmeasured_turn(
        self,
        first,
        path,
        manifest,
        *,
        error="invalid reranker replay coverage",
    ):
        report = self._check_damaged_replay(first, path, manifest, error=error)
        self._assert_only_first_replay_unmeasured(
            report, "rerank_candidate_coverage"
        )

    def _assert_only_first_replay_unmeasured(self, report, missing):
        self.assertEqual(1, report["summary"]["unmeasured_turn_count"])
        self.assertEqual(1, report["summary"]["passed_turn_count"])
        affected, intact = report["cases"][0]["turns"]
        self.assertEqual(["reranker_replay_not_measured"], affected["issues"])
        self.assertEqual(
            {
                "status": "not_measured",
                "missing": [missing],
            },
            affected["reranker_replay"],
        )
        self.assertEqual([], intact["issues"])

    def test_quality_marks_only_turn_missing_replay_for_a_relevance_plan(
        self,
    ):
        path, manifest, bundle, first = self._quality_replay_fixture()
        replay = self._add_undisplayed_input(first)
        self._seal_quality_turns(first, manifest, bundle)
        del replay["inputs"][0]
        replay["calls"] = [[0]]
        expected = plan()
        for turn in expected["cases"][0]["turns"]:
            turn["expected"]["relevance_case"] = {
                "category": "cross-language",
                "examples": [
                    {"verdict": "relevant", "evidence": "Climate observations"}
                ],
            }

        report = self._check_damaged_replay(
            first, path, manifest, expected=expected
        )
        affected, intact = report["cases"][0]["turns"]
        self.assertEqual(
            {
                "status": "not_measured",
                "missing": ["rerank_candidate_coverage"],
            },
            affected["relevance"]["reranker_replay"],
        )
        self.assertEqual(
            {"status": "available", "missing": []},
            intact["relevance"]["reranker_replay"],
        )

    def test_quality_rejects_undisplayed_overview_id_without_candidates(self):
        bundle, manifest = sealed_bundle(self, self.base)
        first = event_v6(manifest=manifest)
        self.store.append(first)
        self.store.append(event_v6(2, manifest=manifest))
        self.assertTrue(self.store.seal(IDENTIFIER))
        first["overview"]["dataset_ids"] = [UNDISPLAYED]
        del first["overview"]["candidates"]
        stored = self.root / IDENTIFIER / "turn-001.json"
        stored.write_text(json.dumps(first))

        args = self._quality_arguments(bundle, manifest, plan())
        code, result = self.run_cli("quality", *args)
        self.assertEqual(2, code, result)
        self.assertEqual("trace_operation_failed", result["error"])
        self.assertFalse((self.base / "quality").exists())
