"""Fixtures for pip-audit coverage and temporary risk acceptance."""

import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path

from scripts.ci.source import python_audit

TODAY = date(2026, 12, 17)
ADVISORY = "PYSEC-2099-123"
PIN = ("demo", "1.0")
FINDINGS = {(*PIN, ADVISORY): ({"CVE-2099-1234"}, {"1.1"})}


def acceptance(**overrides):
    return {
        "issue": 123,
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

    def test_skipped_pin_is_an_error(self):
        report = {"dependencies": [{"name": "demo", "skip_reason": "missing"}]}
        with self.assertRaisesRegex(ValueError, "pip-audit skipped demo"):
            python_audit.audit_findings(report, {PIN})


class AcceptanceTests(unittest.TestCase):
    def test_new_finding_blocks_and_exact_reviewed_acceptance_passes(self):
        output = StringIO()
        with redirect_stdout(output):
            self.assertTrue(python_audit.report_gate(FINDINGS, {}, 1))
            accepted = python_audit.active_acceptances(
                [acceptance()], FINDINGS, TODAY
            )
            self.assertFalse(python_audit.report_gate(FINDINGS, accepted, 1))
        self.assertIn("fixes: 1.1 | blocking", output.getvalue())
        self.assertIn("accepted in #123", output.getvalue())

    def test_invalid_lifecycle_records_block(self):
        cases = [
            (acceptance(expires="2026-12-17"), "expired"),
            (acceptance(expires="2027-01-10"), "within 30 days"),
            (acceptance(issue=None), "tracking Issue"),
            (acceptance(owner=""), "owner"),
            (acceptance(reason=""), "reason"),
            (acceptance(packages=[]), "exact package and advisory"),
        ]
        for row, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                with self.assertRaisesRegex(ValueError, diagnostic):
                    python_audit.active_acceptances([row], FINDINGS, TODAY)

    def test_different_version_or_wildcard_does_not_accept_finding(self):
        for version in ("2.0", "*"):
            row = acceptance(
                packages=[
                    {
                        "name": "demo",
                        "version": version,
                        "advisories": [ADVISORY],
                    }
                ]
            )
            with self.subTest(version=version):
                with self.assertRaisesRegex(ValueError, "stale acceptance"):
                    python_audit.active_acceptances([row], FINDINGS, TODAY)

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
                ('[{"issue": 1, "issue": 2}]', 1, "duplicate JSON key"),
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
