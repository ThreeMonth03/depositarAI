"""Fixtures for pip-audit coverage and temporary risk acceptance."""

import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from unittest import mock

from scripts.ci.source import exception_list, python_audit

ADVISORY = "PYSEC-2099-123"
PIN = ("demo", "1.0")
FINDINGS = {(*PIN, ADVISORY): ({"CVE-2099-1234"}, {"1.1"})}
KEYS = FINDINGS.keys()


def acceptance(**overrides):
    return {
        "owner": "repo-maintainer",
        "reason": "Version upgrade pending compatibility tests.",
        "reviewed": "2026-12-10",
        "expires": "2026-12-24",
        "packages": [
            {"name": PIN[0], "version": PIN[1], "advisories": [ADVISORY]}
        ],
        **overrides,
    }


class AuditCoverageTests(unittest.TestCase):
    def test_two_versions_are_required_and_duplicate_advisories_merge(self):
        first = {"id": ADVISORY, "aliases": [], "fix_versions": []}
        second = {
            "id": ADVISORY,
            "aliases": ["CVE-2099-1234"],
            "fix_versions": ["1.1"],
        }
        report = {
            "dependencies": [
                {"name": "demo", "version": "1.0", "vulns": [first, second]},
                {"name": "demo", "version": "1.1", "vulns": []},
            ]
        }
        self.assertEqual(
            python_audit.audit_findings(report, {PIN, ("demo", "1.1")}),
            FINDINGS,
        )
        report["dependencies"].pop()
        with self.assertRaisesRegex(ValueError, "Lock coverage mismatch"):
            python_audit.audit_findings(report, {PIN, ("demo", "1.1")})

    def test_empty_and_extra_scans_cannot_prove_coverage(self):
        row = {"name": "demo", "version": "1.0", "vulns": []}
        for rows, expected in (
            ([], set()),
            ([row, {**row, "version": "2.0"}], {PIN}),
        ):
            with self.assertRaisesRegex(ValueError, "coverage mismatch"):
                python_audit.audit_findings({"dependencies": rows}, expected)

    def test_skipped_pin_is_an_error(self):
        report = {"dependencies": [{"name": "demo", "skip_reason": "missing"}]}
        with self.assertRaisesRegex(ValueError, "pip-audit skipped demo"):
            python_audit.audit_findings(report, {PIN})


def active(group, event="pull_request"):
    with (
        tempfile.TemporaryDirectory() as folder,
        mock.patch.dict("os.environ", GITHUB_EVENT_NAME=event),
    ):
        path = Path(folder, "accepted.json")
        path.write_text(json.dumps([group]))
        return python_audit.active_acceptances(path, FINDINGS)


class AcceptanceTests(unittest.TestCase):
    def test_new_finding_blocks_and_exact_reviewed_acceptance_passes(self):
        output = StringIO()
        with redirect_stdout(output):
            self.assertTrue(python_audit.report_gate(FINDINGS, set(), 1))
            self.assertFalse(
                python_audit.report_gate(FINDINGS, active(acceptance()), 1)
            )
        self.assertIn("fixes: 1.1 | blocking", output.getvalue())
        self.assertIn("fixes: 1.1 | accepted", output.getvalue())

    def test_review_lasts_thirty_days_and_expires_on_the_named_day(self):
        group = acceptance(reviewed="2026-01-01", expires="2026-01-31")
        for day, expected in ((30, KEYS), (31, set())):
            with (
                mock.patch.object(
                    exception_list, "today", return_value=date(2026, 1, day)
                ),
                redirect_stderr(StringIO()),
            ):
                self.assertEqual(active(group, "schedule"), expected)

    def test_a_finding_cannot_be_accepted_twice(self):
        group = acceptance()
        group["packages"] *= 2
        with self.assertRaisesRegex(ValueError, "repeats"):
            active(group)

    def test_an_expired_acceptance_blocks_on_main(self):
        expired = acceptance(reviewed="2020-01-01", expires="2020-01-20")
        for event, accepted in (("schedule", set()), ("pull_request", KEYS)):
            with self.subTest(event=event), redirect_stderr(StringIO()):
                self.assertEqual(active(expired, event), accepted)

    def test_an_acceptance_names_packages_and_advisories(self):
        package = {"name": PIN[0], "version": PIN[1], "advisories": []}
        for packages in ([], [package]):
            with self.subTest(packages=packages):
                with self.assertRaisesRegex(ValueError, "advisor"):
                    active(acceptance(packages=packages))

    def test_different_version_or_wildcard_does_not_accept_finding(self):
        for version in ("2.0", "*"):
            package = {
                "name": PIN[0],
                "version": version,
                "advisories": [ADVISORY],
            }
            with self.subTest(version=version):
                with self.assertRaisesRegex(ValueError, "Remove the unused"):
                    active(acceptance(packages=[package]))

    def test_program_refuses_a_repeated_key_in_the_list(self):
        audited = {"name": "demo", "version": "1.0", "vulns": []}
        with tempfile.TemporaryDirectory() as tmp:
            lock, report, accepted = (
                Path(tmp, name) for name in ("lock", "report", "accepted")
            )
            lock.write_text(
                '[[package]]\nname = "demo"\nversion = "1.0"\n'
                'source = { registry = "https://pypi.org/simple" }\n'
            )
            report.write_text(json.dumps({"dependencies": [audited]}))
            for text, code, message in (
                ("[]", 0, "Audited 1 pins."),
                ('[{"owner": "a", "owner": "b"}]', 1, "duplicate JSON key"),
            ):
                accepted.write_text(text)
                output = StringIO()
                with (
                    self.subTest(text=text),
                    redirect_stdout(output),
                    redirect_stderr(output),
                ):
                    result = python_audit.main(lock, report, accepted)
                    self.assertEqual(result, code)
                    self.assertIn(message, output.getvalue())
