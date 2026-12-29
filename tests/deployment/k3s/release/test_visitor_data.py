"""Each release records which data of visitors the site keeps, and how long."""

import json
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from depositarai.operations import cli

from .stand_in_commands import (
    REVISION,
    FakeCommands,
    ReleaseFixture,
)


class VisitorDataTests(ReleaseFixture):
    def test_release_records_only_the_page_settings(self):
        _, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        [line] = [line for line in out.splitlines() if "visitor_data" in line]
        self.assertNotIn("private", line)
        record = json.loads(line)["visitor_data"]
        self.assertEqual(REVISION, record["commit"])
        self.assertEqual(3, record["retention_days"])
        self.assertFalse(record["features"]["public_entry"])
        # Somebody can ask later who got the questions of that day.
        self.assertEqual(
            {"answer": "Example Models", "scope": None}, record["ai_services"]
        )
        self.assertEqual(
            {
                "addresses": True,
                "raw_questions": True,
                "monitoring": {
                    "questions_days": 365,
                    "access_days": 180,
                    "metrics_days": 395,
                    "countries": False,
                },
            },
            record["records"],
        )

    def test_unknown_days_are_not_a_claim_of_no_monitoring(self):
        _, code, out, err = self.run_release("no-monitoring-file")
        self.assertEqual(0, code, err)
        [line] = [line for line in out.splitlines() if "visitor_data" in line]
        self.assertNotIn(
            "monitoring", json.loads(line)["visitor_data"]["records"]
        )

    def test_monitoring_alone_can_record_a_change(self):
        fake = FakeCommands("helm-first")
        out = StringIO()
        with patch.object(subprocess, "run", fake.run), redirect_stdout(out):
            status = cli.main(["visitor-data", "--record", "fixture"])
        self.assertEqual(0, status)
        row = json.loads(out.getvalue())["visitor_data"]
        self.assertEqual(REVISION, row["commit"])
        self.assertEqual(365, row["records"]["monitoring"]["questions_days"])

    def test_broken_history_cannot_silently_reuse_the_old_days(self):
        for line in (
            "{",
            '{"visitor_data":{"at":"2027-01-19","unknown":true}}',
        ):
            with (
                patch.object(sys, "stdin", StringIO(line)),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(1, cli.main(["visitor-data", "2027-01-20"]))

    def test_history_includes_the_start_and_each_change_on_the_day(self):
        _, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        [line] = [line for line in out.splitlines() if "visitor_data" in line]
        entry = json.loads(line)["visitor_data"]
        history = StringIO()
        for day, days in [(18, 200), (19, 365), (20, 7), (20, 1), (21, 30)]:
            entry["at"] = f"2027-01-{day}T12:00:00+00:00"
            entry["records"]["monitoring"]["questions_days"] = days
            print(json.dumps({"visitor_data": entry}), file=history)
        for day, expected in [(17, []), (20, [365, 7, 1]), (22, [30])]:
            history.seek(0)
            result = StringIO()
            with patch.object(sys, "stdin", history), redirect_stdout(result):
                status = cli.main(["visitor-data", f"2027-01-{day}"])
            self.assertEqual(status, int(not expected))
            self.assertEqual(
                expected,
                [
                    json.loads(row)["records"]["monitoring"]["questions_days"]
                    for row in result.getvalue().splitlines()
                ],
            )
