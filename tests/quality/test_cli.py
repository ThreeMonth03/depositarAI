"""Verify the thin quality CLI preserves its structured output and exit
codes.
"""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from depositarai.operations.evaluation import quality as cli
from depositarai.quality import contract
from tests.quality.fixtures import capture, plan_for, turn


class QualityCLITests(unittest.TestCase):
    def test_unknown_temporal_oracle_returns_fixed_invalid_input_diagnostics(
        self,
    ):
        value = capture(turn({"start": "2024", "end": "2024"}))
        expected = value["cases"][0]["turns"][0]["expected"]
        expected["time"] = expected["time"] | {"calendar": "PRIVATE_ORACLE"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            for option, payload in (
                ("--plan", plan_for(value)),
                ("--input", value),
            ):
                with self.subTest(option=option):
                    path.write_text(json.dumps(payload))
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = cli.main([option, str(path)])
                    self.assertEqual(2, code)
                    self.assertEqual(
                        {
                            "status": "invalid_input",
                            "error": "quality_capture_invalid",
                        },
                        json.loads(output.getvalue()),
                    )
                    self.assertNotIn("PRIVATE_ORACLE", output.getvalue())

    def test_both_manifest_spellings_accept_the_same_digest(self):
        digest = "a" * 64
        with redirect_stdout(io.StringIO()):
            code = cli.main(
                [
                    "--input",
                    "missing",
                    "--bundle",
                    "missing",
                    "--manifest",
                    digest,
                    "--expected-manifest-sha256",
                    digest,
                ]
            )
        self.assertEqual(2, code)

    def test_manifest_spellings_must_agree(self):
        options = ["--input", "input", "--bundle", "bundle"]
        old = ["--manifest", "a" * 64]
        new = ["--expected-manifest-sha256", "b" * 64]
        with self.assertRaises(SystemExit) as error:
            cli.main([*options, *old, *new])
        self.assertEqual(2, error.exception.code)

    def test_domain_functions_are_not_forwarded_through_the_cli(self):
        for name in (
            "validate_cases",
            "plan_digest",
            "evaluate",
            "normalized",
        ):
            with self.subTest(name=name):
                self.assertFalse(hasattr(cli, name))

    def test_cli_returns_structured_exit_codes_without_echoing_unselected_data(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.json"
            value = capture(turn({"start": "2024", "end": "2024"}))
            value["cases"][0]["turns"][0]["response"]["token"] = (
                "private-token-do-not-print"
            )
            for status in ("passed", "failed", "invalid_input"):
                if status == "failed":
                    value["cases"][0]["turns"][0]["response"]["result"][
                        "state"
                    ]["topic"] = ""
                path.write_text(
                    json.dumps(value)
                    if status != "invalid_input"
                    else '{"schema_version":1,"schema_version":1}'
                )
                output = io.StringIO()
                with redirect_stdout(output):
                    code = cli.main(["--input", str(path)])
                self.assertEqual(
                    code,
                    {"passed": 0, "failed": 1, "invalid_input": 2}[status],
                )
                self.assertEqual(
                    json.loads(output.getvalue())["status"], status
                )
                self.assertNotIn(
                    "private-token-do-not-print", output.getvalue()
                )

    def test_cli_plan_validation_and_bound_capture_have_distinct_failure_codes(
        self,
    ):
        value = capture(turn(None))
        value["cases"][0]["turns"][0]["query"] = "找氣候資料，勿輸出測試字串"
        plan = plan_for(value)
        with tempfile.TemporaryDirectory() as directory:
            plan_path, capture_path = (
                Path(directory) / name
                for name in ("plan.json", "capture.json")
            )
            plan_path.write_text(
                json.dumps(plan, ensure_ascii=False, indent=2)
            )
            output = io.StringIO()
            with redirect_stdout(output):
                code = cli.main(["--plan", str(plan_path)])
            summary = json.loads(output.getvalue())
            self.assertEqual(0, code)
            self.assertEqual("plan_valid", summary["status"])
            self.assertEqual(
                (1, 1), (summary["case_count"], summary["turn_count"])
            )
            self.assertEqual(
                contract.plan_digest(plan), summary["plan_sha256"]
            )
            self.assertNotIn("勿輸出測試字串", output.getvalue())
            for expected_code, captured in (
                (0, value),
                (1, {"schema_version": 1, "cases": []}),
                (2, capture(turn(None))),
            ):
                with self.subTest(expected_code=expected_code):
                    capture_path.write_text(
                        json.dumps(captured, ensure_ascii=False)
                    )
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = cli.main(
                            [
                                "--input",
                                str(capture_path),
                                "--plan",
                                str(plan_path),
                            ]
                        )
                    self.assertEqual(expected_code, code)
                    self.assertEqual(
                        {0: "passed", 1: "incomplete", 2: "invalid_input"}[
                            code
                        ],
                        json.loads(output.getvalue())["status"],
                    )


if __name__ == "__main__":
    unittest.main()
