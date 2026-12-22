"""Exercise the proof gate and its runner output."""

import shutil
import subprocess
import sys
from argparse import Namespace

import pytest

from scripts.ci import ci_invocation, ci_job
from scripts.ci.ci_image_dev import lane_counts
from scripts.ci.ci_job import count_tests, run_job
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
ROOT = repository_root()
RUNNERS = ("pytest", "unittest", "node", "playwright")


def test_dispatch_runs_the_arguments_recorded_in_the_receipt(
    monkeypatch, tmp_path
):
    job = {
        "command": "make test",
        "suites": ["pytest/fixture"],
        "local": {"command": "make test SUITE=fixture"},
    }
    monkeypatch.setenv("CI_INVOCATION_DIR", str(tmp_path))
    monkeypatch.setenv("SUITE", "fixture-override")
    monkeypatch.setenv("CI_ENVIRONMENT_KEY", "loaded-key")
    monkeypatch.setattr(ci_job, "manifest", lambda _: {"fixture": job})

    def run(argv, suites):
        evidence = ci_invocation.read_invocation(tmp_path, "fixture")
        record = evidence["invocation"]
        assert record["argv"] == argv
        assert record["suites"] == suites
        assert record["inputs"]["SUITE"] == "fixture-override"
        assert record["environment_key"] == "loaded-key"
        return 0

    monkeypatch.setattr(ci_job, "run_job", run)
    assert ci_job.run(Namespace(id="fixture", local=True)) == 0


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


def test_complete_runner_records(count_fixture):
    totals, errors = count_fixture("4 4 0")
    assert list(totals.values()) == [
        {"selected": 4, "executed": 4, "skipped": 0}
    ]
    assert not errors


def test_proof_failure_keeps_counts_and_prints_a_fix(tmp_path, capsys):
    status = run_job(
        ["bash", "-c", 'echo "CI_TEST_PROOF pytest probe 2 1 0"'],
        ["pytest/probe"],
    )
    output = capsys.readouterr()
    log = tmp_path / "lane.log"
    log.write_text(output.out)
    assert lane_counts(log) == {
        "test_counts": {"pytest": {"selected": 2, "executed": 1, "skipped": 0}}
    }
    assert status == 1
    assert "Fix: run every selected test" in output.err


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
                "scripts.ci.unittest_proof",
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
    reporter = ROOT / "scripts/ci/node-test-proof.mjs"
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
