"""Every C901 finding in the product fails, with Ruff's native report kept."""

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/complexity.py"
FINDING = {
    "code": "C901",
    "filename": "search/legacy.py",
    "message": "`legacy` is too complex (12 > 10)",
    "location": {"row": 1, "column": 1},
}


class ComplexityEntryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="complexity-entry-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.report = self.root / "report.json"
        self.config = self.root / "scenario.json"
        self.calls = self.root / "calls.jsonl"
        self.ruff = self.root / "ruff"
        self.ruff.write_text(
            f"#!{sys.executable}\n"
            "import json, pathlib, sys\n"
            f"config = json.loads(pathlib.Path({str(self.config)!r})"
            ".read_text())\n"
            f"with pathlib.Path({str(self.calls)!r}).open('a') as log:\n"
            "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "result = config['report']\n"
            "sys.stdout.write(result['stdout'])\n"
            "sys.stderr.write(result.get('stderr', ''))\n"
            "sys.exit(result['returncode'])\n"
        )
        self.ruff.chmod(0o700)

    def invoke(self, report):
        self.config.write_text(json.dumps({"report": report}))
        self.calls.unlink(missing_ok=True)
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPT),
                "--report",
                str(self.report),
                "--ruff",
                str(self.ruff),
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def recorded_calls(self):
        return [json.loads(row) for row in self.calls.read_text().splitlines()]

    def test_any_finding_fails_and_keeps_the_native_report(self):
        native = "[\n  " + json.dumps(FINDING) + "\n]\n"
        result = self.invoke({"returncode": 1, "stdout": native})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.report.read_text(), native)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "search/legacy.py:1:1: C901 `legacy` is too complex (12 > 10)",
                "C901: 1 findings, 0 retained in the data recipe.",
            ],
        )
        self.assertEqual(
            self.recorded_calls(),
            [
                ["check", "--no-cache", "--select", "C901"]
                + ["--output-format", "json"]
                + ["search", "scripts", "tests", "deploy/docker"]
            ],
        )

    def test_empty_project_report_passes(self):
        result = self.invoke({"returncode": 0, "stdout": "[]\n"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.report.read_text()), [])
        self.assertEqual(
            result.stdout, "C901: 0 findings, 0 retained in the data recipe.\n"
        )

    def test_only_the_exact_retained_findings_pass(self):
        retained = {
            **FINDING,
            "filename": "search/vector_journal.py",
            "message": "`_payload` is too complex (13 > 10)",
        }
        result = self.invoke(
            {"returncode": 1, "stdout": json.dumps([retained])}
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            "C901: 0 findings, 1 retained in the data recipe.\n",
        )
        self.assertEqual(json.loads(self.report.read_text()), [retained])
        for changed in (
            {"message": "`_payload` is too complex (14 > 10)"},
            {"message": "`_other` is too complex (13 > 10)"},
            {"filename": "search/operations/catalog/vectors.py"},
        ):
            with self.subTest(changed=changed):
                row = {**retained, **changed}
                result = self.invoke(
                    {"returncode": 1, "stdout": json.dumps([retained, row])}
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("C901: 1 findings, 1 retained", result.stdout)

    def test_report_execution_failure_cannot_be_a_clean_or_stale_report(self):
        self.report.write_text("[]\n")
        result = self.invoke({"returncode": 2, "stdout": ""})
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.report.read_text(), "")
        self.assertEqual(len(self.recorded_calls()), 1)

    def test_invalid_json_or_report_shape_fails(self):
        for raw in ("not-json", "{}", "null", "[1]", '[{"code":"F401"}]'):
            with self.subTest(raw=raw):
                result = self.invoke({"returncode": 1, "stdout": raw})
                self.assertEqual(result.returncode, 2)
                self.assertEqual(len(self.recorded_calls()), 1)

    def test_report_exit_status_must_agree_with_native_findings(self):
        for code, raw in ((1, "[]"), (0, json.dumps([FINDING]))):
            with self.subTest(code=code):
                result = self.invoke({"returncode": code, "stdout": raw})
                self.assertEqual(result.returncode, 2)
                self.assertEqual(len(self.recorded_calls()), 1)

    def test_missing_ruff_fails(self):
        self.ruff.unlink()
        self.report.write_text("[]\n")
        result = self.invoke({"returncode": 0, "stdout": "[]\n"})
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.calls.exists())
        self.assertEqual(self.report.read_text(), "")


class RealComplexityGateTests(unittest.TestCase):
    @unittest.skipUnless(
        importlib.util.find_spec("ruff") or shutil.which("ruff"),
        "requires the pinned Ruff development dependency",
    )
    def test_new_complex_function_fails_anywhere_in_the_product(self):
        with tempfile.TemporaryDirectory(prefix="complexity-real-") as name:
            root = Path(name) / "source"
            for path in ("search", "scripts/ci", "tests", "deploy/docker"):
                (root / path).mkdir(parents=True, exist_ok=True)
            # New modules, tests and tools are gated without being listed.
            product_files = (
                "search/legacy.py",
                "search/operations/deployment/gateway/new_step.py",
                "search/api/conversation/app.py",
                "search/tests/new_fixture.py",
                "tests/unit/new_feature/test_new.py",
                "scripts/new_tool.py",
                "scripts/ci/policy.py",
                "deploy/docker/hook.py",
            )
            for relative in product_files:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("")
            # Outside the product paths: not checked.
            outside = root / "docs/example.py"
            outside.parent.mkdir(parents=True)
            script = root / "scripts/ci/complexity.py"
            shutil.copyfile(SCRIPT, script)
            marker = Path(name) / "shadow-called"
            (root / "ruff.py").write_text(
                "from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('executed')\n"
                "print('[]')\n"
            )
            (root / "ruff.toml").write_text(
                "[lint.mccabe]\nmax-complexity = 10\n"
            )
            complex_source = "def policy(value):\n" + "".join(
                f"    if value == {i}:\n        return {i}\n"
                for i in range(10)
            )
            report = Path(name) / "report.json"
            command = [
                sys.executable,
                "-I",
                "-B",
                str(script),
                "--report",
                str(report),
            ]
            if not importlib.util.find_spec("ruff"):
                command += ["--ruff", shutil.which("ruff")]

            def check():
                return subprocess.run(
                    command,
                    cwd=root,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )

            outside.write_text(complex_source)
            clean = check()
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertEqual(json.loads(report.read_text()), [])
            for relative in product_files:
                path = root / relative
                path.write_text(complex_source)
                with self.subTest(path=relative):
                    result = check()
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(relative + ":1:5: C901", result.stdout)
                    self.assertFalse(marker.exists())
                    findings = json.loads(report.read_text())
                    self.assertEqual(len(findings), 1)
                    self.assertEqual(Path(findings[0]["filename"]), path)
                    self.assertEqual(findings[0]["code"], "C901")
                path.write_text("")


if __name__ == "__main__":
    unittest.main()
