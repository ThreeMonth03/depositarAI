"""Replay a sanitized GitHub search response and verify local blame."""

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.ci import fix_forward_rate as rate
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.integration

FIXTURE = repository_root() / "tests/fixtures/fix-forward-search.json"


class FixForwardTests(unittest.TestCase):
    def test_report_escapes_unicode_other_categories_and_separators(self):
        timestamp = rate.utc_time("2026-01-08")
        title = (
            "Résumé | <title> \x01\x85\u200b\u202e\u2028\u2029\U000e0061"
            "\ud800\ue000\u0378"
        )
        pr = rate.PullRequest(42, title, timestamp, "1" * 40, set(), True)
        output = io.StringIO()
        with redirect_stdout(output):
            rate.print_report([pr], [rate.Match(pr, "Recorded", [])])
        self.assertIn(
            r"Résumé \| &lt;title&gt; \u0001\u0085\u200b\u202e\u2028\u2029"
            r"\udb40\udc61\ud800\ue000\u0378",
            output.getvalue(),
        )

    def test_window_report_and_recorded_precedence(self):
        output = io.StringIO()
        with (
            patch.object(rate, "run", return_value=FIXTURE.read_bytes()) as gh,
            patch.object(rate, "blamed_commits") as blame,
            redirect_stdout(output),
        ):
            blame.return_value = {"1" * 40, "2" * 40}
            self.assertEqual(
                0,
                rate.main(
                    [
                        "--repo",
                        "example/project",
                        "--start",
                        "2026-01-08",
                        "--end",
                        "2026-01-15",
                        "--list-merged",
                    ]
                ),
            )
        self.assertEqual(
            "2026-01-01T00:00:00Z..2026-01-15T00:00:00Z",
            gh.call_args.args[-1].split("merged:")[1],
        )
        self.assertEqual(
            [("5" * 40,), ("6" * 40,)], [c.args for c in blame.call_args_list]
        )
        report, listing = output.getvalue().split("| All merged PRs |")
        self.assertIn("| 4 | 1 | 2 | 75.00% |", report)
        self.assertIn("#1 Add formats<br>#2 Add date filter |", report)
        self.assertIn("| Recorded | #3 Fix date filter |", report)
        self.assertIn(
            "| Heuristic | #5 Keep CSV format | #2 Add date filter |", report
        )
        self.assertNotIn("#4", report)
        self.assertIn("| #4 Restore filters |", listing)
        self.assertNotIn("| #7", listing)

    def test_partial_search_cannot_produce_a_rate(self):
        pages = json.loads(FIXTURE.read_bytes())
        with self.assertRaisesRegex(ValueError, "search incomplete"):
            rate.pull_requests(pages[:1])

    def test_blame_uses_only_old_lines_and_follows_rename_preimage(self):
        with tempfile.TemporaryDirectory(prefix="fix-forward-test-") as temp:
            repo = Path(temp)

            def git(*args):
                return subprocess.check_output(["git", "-C", temp, *args])

            def commit(message):
                git("add", "--all")
                git(
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@depositarai.test",
                    "-c",
                    "commit.gpgSign=false",
                    "commit",
                    "-qm",
                    message,
                )
                return git("rev-parse", "HEAD").decode().strip()

            git("init", "-q")
            old = repo / "old\tfile.txt"
            context = "stable text for rename similarity\n" * 12
            old.write_text(context + "initial\n", encoding="utf-8")
            commit("Initialize fixture")
            old.write_text(context + "regression\n", encoding="utf-8")
            regression = commit("Introduce a regression")
            new = repo / "new file.txt"
            old.rename(new)
            new.write_text(
                "insertion\n" + context + "corrected\n", encoding="utf-8"
            )
            fix = commit("Repair and move fixture")
            with patch.object(
                rate, "run", side_effect=lambda _, *args: git(*args)
            ):
                self.assertEqual({regression}, rate.blamed_commits(fix))
