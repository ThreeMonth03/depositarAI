"""Each release records which data of visitors the site keeps, and how long."""

import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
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
        self.assertEqual("fixture", row["namespace"])
        self.assertEqual(365, row["records"]["monitoring"]["questions_days"])

    def show(self, day, rows, namespace="fixture"):
        """Return the exit status, the lines and the notes for this day."""
        lines = [
            row if row == "{" else json.dumps({"visitor_data": row})
            for row in rows
        ]
        with (
            patch.object(sys, "stdin", StringIO("\n".join(lines))),
            patch.dict(os.environ, SITE_NAMESPACE=namespace),
            redirect_stdout(StringIO()) as out,
            redirect_stderr(StringIO()) as err,
        ):
            status = cli.main(["visitor-data", f"2027-01-{day}"])
        shown = [json.loads(row) for row in out.getvalue().splitlines()]
        return status, shown, err.getvalue()

    def test_broken_history_cannot_silently_reuse_the_old_days(self):
        unknown = {"at": "2027-01-19", "unknown": True, "namespace": "fixture"}
        nothing = {**unknown, "at": "2027-01-19T12:00:00+00:00"}
        empty = {**nothing, "commit": None}
        for rows in (["{"], [[]], [unknown], [nothing], [empty]):
            status, _, err = self.show(20, rows)
            self.assertEqual(1, status)
            self.assertEqual("Missing or unreadable history\n", err)

    def test_history_includes_the_start_and_each_change_on_the_day(self):
        _, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        [line] = [line for line in out.splitlines() if "visitor_data" in line]
        entry = json.loads(line)["visitor_data"]
        rows = [
            {**entry, "at": f"2027-01-{day}T12:00:00+00:00", "test": days}
            for day, days in [(18, 200), (19, 365), (20, 7), (20, 1), (21, 30)]
        ]
        for day, expected, note in [
            (17, [], "Missing"),
            # Nobody wrote down what was in force before noon.
            (18, [200], "No line is from before this day"),
            (20, [365, 7, 1], ""),
            (22, [30], ""),
        ]:
            status, shown, err = self.show(day, rows)
            self.assertEqual(status, int(bool(note)))
            self.assertEqual(expected, [row["test"] for row in shown])
            self.assertTrue(err.startswith(note) and bool(err) == bool(note))

    def test_history_of_two_sites_on_one_machine(self):
        def row(day, commit, **site):
            at = f"2027-01-{day}T12:00:00+00:00"
            return {"commit": commit, "at": at, **site}

        ours = row(18, "a", namespace="fixture")
        theirs = row(19, "b", namespace="other")
        self.assertEqual((0, [ours], ""), self.show(20, [ours, theirs]))
        status, shown, _ = self.show(20, [ours, theirs], "other")
        self.assertEqual((0, [theirs]), (status, shown))
        # Until this version, a line didn't say which site wrote it.
        older = row(19, "c")
        status, shown, err = self.show(20, [ours, older])
        self.assertEqual((1, [older]), (status, shown))
        self.assertIn("A line doesn't name its site.", err)
        for damaged in ({"namespace": None}, {"namespace": ""}):
            status, shown, _ = self.show(20, [ours, older | damaged])
            self.assertEqual((1, [older | damaged]), (status, shown))

    def test_the_time_decides_and_not_the_order_of_the_lines(self):
        def row(at, commit):
            return {"commit": commit, "at": at, "namespace": "fixture"}

        old = row("2027-01-18T12:00:00+00:00", "a")
        # This is still the evening of the 19th in UTC.
        new = row("2027-01-20T04:00:00+08:00", "b")
        for rows in ([old, new], [new, old]):
            self.assertEqual((0, [new], ""), self.show(20, rows))
        for at in ("2027-01-19", "2027-01-19T12:00:00", "", None, 5):
            status, shown, err = self.show(20, [old, row(at, "b")])
            self.assertEqual((1, []), (status, shown))
            self.assertEqual("Missing or unreadable history\n", err)

    def test_the_history_needs_the_name_of_the_site(self):
        with (
            patch.dict(os.environ, SITE_NAMESPACE=""),
            redirect_stderr(StringIO()) as err,
            self.assertRaises(SystemExit) as stopped,
        ):
            cli.main(["visitor-data", "2027-01-20"])
        self.assertEqual(1, stopped.exception.code)
        self.assertEqual("Export SITE_NAMESPACE first.\n", err.getvalue())
