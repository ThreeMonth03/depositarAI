"""Exercise exact matching for rendered chart findings."""

import io
import unittest
from contextlib import redirect_stdout

from scripts.ci.images import chart_scan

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
    def test_registry_exception_matches_one_image_and_profile(self):
        exception = ("test", chart_scan.REGISTRY_RULE, MESSAGE, IMAGE)
        for source, holds, expected in (
            (report(), True, 0),
            (report(), False, 1),
            (report(image="example.test/other:review"), True, 1),
            (report(profile="production"), True, 1),
            (report(message="A different container failed"), True, 1),
        ):
            with self.subTest(source=source, holds=holds):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(
                        chart_scan.gate(source, {exception: holds}), expected
                    )
                self.assertIn(
                    f"Blocking findings: {expected}", output.getvalue()
                )

    def test_only_a_registry_exception_names_an_image(self):
        entry = {"profiles": ["test"], "message": MESSAGE}
        rule = chart_scan.REGISTRY_RULE
        for row in ({"id": rule}, {"id": "KSV-0001", "image": IMAGE}):
            group = {"findings": [entry | row]}
            with self.subTest(row=row):
                with self.assertRaisesRegex(ValueError, "exact image"):
                    list(chart_scan.exception_keys(group))
