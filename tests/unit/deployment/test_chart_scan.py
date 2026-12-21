"""Exercise review expiry and exact matching for rendered chart findings."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path

from scripts.ci import chart_scan

# This module also runs under unittest in an environment without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration

TODAY = date(2026, 12, 17)
IMAGE = "example.test/agent@sha256:" + "a" * 64
MESSAGE = "Container agent uses an image from an untrusted registry."


def report(image=IMAGE, profile="test", message=MESSAGE):
    rendered_image = f'          image: "{image}"'
    return {
        "SchemaVersion": 2,
        "ArtifactType": "filesystem",
        "Results": [
            {
                "Class": "config",
                "Type": "kubernetes",
                "Target": f"{profile}.yaml",
                "Misconfigurations": [
                    {
                        "ID": chart_scan.REGISTRY_RULE,
                        "Severity": "MEDIUM",
                        "Message": message,
                        "CauseMetadata": {
                            "StartLine": 19,
                            "Code": {
                                "Lines": [
                                    {
                                        "Content": rendered_image,
                                        "IsCause": True,
                                    },
                                ],
                            },
                        },
                    },
                ],
            },
        ],
    }


class ChartPolicyTests(unittest.TestCase):
    def test_registry_exception_expires_and_matches_one_image_and_profile(
        self,
    ):
        policy = {("test", chart_scan.REGISTRY_RULE, MESSAGE, IMAGE): TODAY}
        for source, today, expected in (
            (report(), TODAY, 0),
            (report(), TODAY + timedelta(days=1), 1),
            (report(image="example.test/other:review"), TODAY, 1),
            (report(profile="production"), TODAY, 1),
            (
                report(message="A different container failed this check"),
                TODAY,
                1,
            ),
        ):
            with self.subTest(source=source, today=today):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(
                        chart_scan.gate(source, policy, today), expected
                    )
                self.assertIn(
                    f"Blocking findings: {expected}", output.getvalue()
                )

    def test_allowlist_requires_reason_expiry_and_exact_registry_image(self):
        entry = {
            "id": chart_scan.REGISTRY_RULE,
            "profiles": ["test"],
            "message": MESSAGE,
            "image": IMAGE,
        }
        group = {
            "expires": TODAY.isoformat(),
            "reason": "This digest has been reviewed.",
            "findings": [entry],
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "exceptions.json"
            path.write_text(json.dumps([group]))
            self.assertEqual(len(chart_scan.exceptions(path)), 1)
            for invalid in (
                [dict(group, reason=" ")],
                [dict(group, expires="tomorrow")],
                [dict(group, findings=[dict(entry, image="")])],
                [group, group],
            ):
                path.write_text(json.dumps(invalid))
                with self.assertRaises(ValueError):
                    chart_scan.exceptions(path)
        self.assertTrue(chart_scan.exceptions(chart_scan.ALLOWLIST))
