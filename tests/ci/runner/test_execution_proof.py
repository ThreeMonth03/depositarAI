"""Exercise the proof gate and its runner output."""

import json
import shutil
import subprocess
import sys
from argparse import Namespace
from unittest.mock import Mock

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import ci_job
from scripts.ci.runner.ci_job import count_tests, run_job

ROOT = repository_root()
RUNNERS = ("pytest", "unittest", "node", "playwright")


def test_dispatch_checks_the_suites_of_the_local_command(monkeypatch):
    job = {
        "command": "make test",
        "suites": ["pytest/fixture"],
        "local": {"command": "make other-test"},
    }
    monkeypatch.setattr(ci_job, "manifest", lambda _: {"fixture": job})
    # In a CI job, this variable names the packages of the real lock.
    monkeypatch.delenv("CI_ENV", raising=False)
    run = Mock(return_value=0)
    monkeypatch.setattr(ci_job, "run_job", run)
    assert ci_job.run(Namespace(id="fixture", local=True)) == 0
    argv = ["bash", "-eo", "pipefail", "-c", "make other-test"]
    run.assert_called_once_with(argv, ["pytest/fixture"], "fixture")


@pytest.fixture(params=RUNNERS)
def count_fixture(request):
    runner = request.param

    def parse(counts):
        rows = ["unrelated runner output\n"]
        if counts is not None:
            rows.append(f"CI_TEST_PROOF {runner} probe {counts}\n")
        return count_tests(rows, [f"{runner}/probe"])

    return parse


@pytest.mark.parametrize(
    ("counts", "error"),
    [
        ("0 0 0", "selected zero tests"),
        ("3 2 0", "executed plus skipped differs from selected"),
        ("2 1 1", "skipped 1 tests"),
        (None, "missing suite"),
    ],
)
def test_bad_runner_records(count_fixture, counts, error):
    _, errors = count_fixture(counts)
    assert len(errors) == 1
    assert error in errors[0]


def test_a_good_proof_cannot_hide_another_bad_record():
    valid = "CI_TEST_PROOF pytest probe 1 1 0"
    for line, reason in (
        (valid, "duplicate suite"),
        ("CI_TEST_PROOF node other 1 1 0", "unexpected"),
        ("CI_TEST_PROOF pytest probe 1 1", "malformed"),
        ("CI_TEST_PROOF pytest probe 1 2 0", "duplicate suite"),
    ):
        totals, errors = count_tests([valid, line], ["pytest/probe"])
        assert totals["pytest"]["executed"] == 1
        assert len(errors) == 1 and reason in errors[0]


def test_missing_proof_prints_empty_counts(capsys):
    assert run_job(["bash", "-c", "exit 0"], ["pytest/probe"]) == 1
    assert "CI_TEST_COUNTS {}" in capsys.readouterr().out


def test_complete_runner_records(count_fixture):
    totals, errors = count_fixture("4 4 0")
    assert list(totals.values()) == [
        {"selected": 4, "executed": 4, "skipped": 0}
    ]
    assert not errors


def test_proof_failure_keeps_counts_and_prints_a_fix(
    capsys, tmp_path, monkeypatch
):
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    status = run_job(
        ["bash", "-c", 'echo "CI_TEST_PROOF pytest probe 2 1 0"'],
        ["pytest/probe"],
        "probe",
    )
    output = capsys.readouterr()
    counts = {"pytest": {"executed": 1, "selected": 2, "skipped": 0}}
    assert f"CI_TEST_COUNTS {json.dumps(counts)}\n" in output.out
    assert status == 1
    assert "Fix: run every selected test" in output.err
    assert "differs from selected" in summary.read_text()


def test_original_exit_status_is_preserved():
    assert run_job(["bash", "-c", "exit 7"], ["unittest/probe"]) == 7


@pytest.mark.parametrize(
    ("record", "args"),
    [
        (
            "pytest probe 4 1 3",
            [
                "pytest",
                "-v",
                "--ci-test-suite=probe",
                "tests/ci/fixtures/execution_probe.py",
            ],
        ),
        (
            "unittest tests.ci.fixtures.execution_probe 3 1 2",
            [
                "scripts.ci.runner.unittest_proof",
                "tests.ci.fixtures.execution_probe",
            ],
        ),
    ],
)
def test_python_reporters(record, args):
    result = subprocess.run(
        [sys.executable, "-B", "-m", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert f"CI_TEST_PROOF {record}" in result.stdout.splitlines()


def test_node_reporter(tmp_path, monkeypatch):
    node = shutil.which("node")
    if node is None:
        pytest.skip("requires the pinned Node runner")
    monkeypatch.setenv("CI_TEST_SUITE", "probe")
    reporter = ROOT / "scripts/ci/runner/node-test-proof.mjs"
    fixture = tmp_path / "execution.test.mjs"
    fixture.write_text(
        "import { test } from 'node:test';\n"
        "test('pass', () => {});\n"
        "test('skip', { skip: 'fixture' }, () => {});\n"
        "test.skip('no reason', () => {});\n"
        "const signal = AbortSignal.abort();\n"
        "test('cancelled', { signal }, () => {});\n"
    )
    result = subprocess.run(
        [node, "--test", f"--test-reporter={reporter}", str(fixture)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "CI_TEST_PROOF node probe 4 1 2" in result.stdout
