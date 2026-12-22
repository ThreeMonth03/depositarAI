"""Exercise scheduling metrics and GitHub reads without network access."""

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.ci import ci_schedule_report as schedule

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).with_name("fixtures") / "ci-schedule.json"


class FakeClock:
    now = 100

    def __init__(self):
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay


class GetOnly:
    def __init__(self, responses):
        self.requests = []
        self.responses = iter(responses)

    def __call__(self, method, endpoint):
        if method != "GET":
            raise AssertionError(f"unexpected GitHub write method {method}")
        self.requests.append(endpoint)
        return next(self.responses)


def page(key, rows, *, more=False, count=None):
    headers = (
        {"link": '<https://example.test/page>; rel="next"'} if more else {}
    )
    return 200, headers, {"total_count": count or len(rows), key: rows}


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.snapshot = json.loads(FIXTURE.read_text())

    def test_totals_and_rounding(self):
        result = schedule.report(self.snapshot)
        expected = {
            "runs": 6,
            "jobs": 11,
            "runner_minutes": 4,
            "cancelled_runs": 1,
            "cancelled_jobs": 2,
            "cancelled_minutes": 1,
            "cancelled_percent": 24.1,
            "queue_samples": 9,
            "queue_median_seconds": 5,
            "queue_p90_seconds": 15,
            "runs_per_branch": {"topic": 6},
        }
        self.assertEqual({key: result[key] for key in expected}, expected)
        job = self.snapshot["jobs"]["100"][0]
        job["completed_at"] = "2026-01-01T00:01:33Z"
        self.assertEqual(schedule.totals([], [job])["runner_minutes"], 1)
        other = self.snapshot["jobs"]["200"][1]
        other["created_at"] = "2026-01-01T00:10:02Z"
        self.assertEqual(
            schedule.totals([], [job, other])["queue_median_seconds"], 3
        )
        self.assertEqual(schedule.ratio(1, 16), 6.3)

    def test_draft_intervals_managed_runs_and_ready_lane_failures(self):
        result = schedule.report(self.snapshot)
        self.assertEqual(result["draft_started_repository_jobs"], 3)
        self.assertEqual(result["jobs_with_unknown_pr"], 0)
        self.assertEqual(result["ready_repository_runs"], 1)
        failures = result["ready_failures"]
        self.assertEqual(failures["container"]["jobs"], 1)
        self.assertEqual(failures["container"]["run_failure_percent"], 100.0)
        self.assertEqual(failures["non-container"]["job_failure_percent"], 0.0)
        self.assertEqual(failures["unclassified"]["jobs_failed"], 1)

    def test_missing_pr_link_is_visible(self):
        self.snapshot["pull_requests"] = []
        result = schedule.report(self.snapshot)
        self.assertEqual(result["draft_started_repository_jobs"], 0)
        self.assertEqual(result["jobs_with_unknown_pr"], 8)
        self.assertIsNone(
            result["ready_failures"]["container"]["run_failure_percent"]
        )

    def test_capture_merges_pages_and_uses_only_get(self):
        run = self.snapshot["runs"][0]
        first, second, third = self.snapshot["jobs"]["100"]
        pull = self.snapshot["pull_requests"][0]["pull"]
        adapter = GetOnly(
            [
                (200, {}, pull),
                page("workflow_runs", [run], more=True),
                page("workflow_runs", [run]),
                (200, {}, self.snapshot["pull_requests"][0]["timeline"]),
                page("jobs", [first, second], more=True),
                page("jobs", [second, third]),
            ]
        )
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            raw = Path(directory) / "raw.json"
            result = Path(directory) / "report.json"
            cli = ["report", "--snapshot", str(raw), "--json", str(result)]
            live = cli + ["--repo", "sample/repository", "--pr", "1"]
            reader = schedule.Reader(adapter=adapter)
            with (
                patch("sys.argv", live),
                patch.object(schedule, "Reader", return_value=reader),
            ):
                self.assertEqual(schedule.main(), 0)
            snapshot = json.loads(raw.read_text())
            captured_report = result.read_bytes()
            with (
                patch("sys.argv", [*cli, "--offline"]),
                patch.object(
                    schedule, "Reader", side_effect=AssertionError("offline")
                ),
            ):
                self.assertEqual(schedule.main(), 0)
            self.assertEqual(result.read_bytes(), captured_report)
        self.assertEqual(len(snapshot["runs"]), 1)
        self.assertEqual(snapshot["jobs"]["100"], [first, second, third])
        queries = [parse_qs(urlsplit(url).query) for url in adapter.requests]
        self.assertEqual(queries[2]["page"], ["2"])
        self.assertEqual(queries[5]["page"], ["2"])
        self.assertEqual(queries[5]["filter"], ["all"])

    def test_window_splits_without_a_boundary_gap(self):
        run = self.snapshot["runs"][0]
        adapter = GetOnly(
            [
                page("workflow_runs", [], count=1000),
                page("workflow_runs", [run]),
                page("workflow_runs", []),
            ]
        )
        reader = schedule.Reader(adapter=adapter)
        self.assertEqual(
            list(schedule.runs_in(reader, "repos/sample/r", 0, 2)), [run]
        )
        windows = [
            parse_qs(urlsplit(url).query)["created"][0]
            for url in adapter.requests[1:]
        ]
        self.assertEqual(
            windows,
            [
                "1970-01-01T00:00:00Z..1970-01-01T00:00:00Z",
                "1970-01-01T00:00:01Z..1970-01-01T00:00:01Z",
            ],
        )

    def test_quota_backoff_retry_and_request_cap(self):
        clock = FakeClock()
        adapter = GetOnly(
            [
                (
                    200,
                    {
                        "x-ratelimit-remaining": "10",
                        "x-ratelimit-reset": "110",
                    },
                    [],
                ),
                (429, {"retry-after": "5"}, {}),
                (200, {}, []),
            ]
        )
        reader = schedule.Reader(limit=3, adapter=adapter, clock=clock)
        reader.get("repos/sample/repository/pulls")
        self.assertEqual(clock.sleeps, [])
        reader.get("repos/sample/repository/issues/1/timeline")
        with self.assertRaisesRegex(ValueError, "request cap"):
            reader.get("repos/sample/repository/actions/runs")
        self.assertEqual(clock.sleeps, [11, 5])
        self.assertEqual(len(adapter.requests), 3)

    def test_gh_adapter_refuses_writes(self):
        with patch.object(schedule.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "only reads"):
                schedule.gh_get("POST", "repos/sample/repository/issues")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
