"""Check that a test's folder and marker decide which CI job runs it."""

import io
import json
import os
import shlex
import subprocess
import sys
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from conftest import docker_suites
from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import ci_image_run, ci_job, unittest_proof
from tests.integration.documents import fixtures

ROOT = repository_root()
FIXTURES = Path(__file__).parent / "fixtures"
JOBS = ci_job.manifest(ROOT)
SUITES = [
    (*suite.split("/", 1), job["container"])
    for job in JOBS.values()
    for suite in job.get("suites", ())
]
FOLDER_JOBS = [
    name for kind, name, docker in SUITES if kind == "pytest" and not docker
]
DOCKER_JOBS = [
    name for kind, name, docker in SUITES if kind == "pytest" and docker
]
IN_IMAGE = docker_suites("unittest")
PASSING = "def test_probe(): pass\n"
UNITTEST = """\
import unittest
class ProbeTests(unittest.TestCase):
    def test_probe(self): pass
"""
DOCKER = "\n".join(("import pytest", "@pytest.mark.docker({})", PASSING))
COMMIT = """\
import subprocess
def test_commit(tmp_path):
    for step in ("init -q", "commit -q --allow-empty -m Fixture"):
        subprocess.run(["git", *step.split()], cwd=tmp_path, check=True)
"""
# No file below is registered anywhere. A folder named build is no exception.
FILES = {
    "tests/test_top.py": ("core-host", PASSING),
    "tests/new_area/build/test_build.py": ("core-host", PASSING),
    "tests/deployment/test_deployment.py": ("core-host", PASSING),
    "tests/api/new_area/test_api.py": ("core-host-api", PASSING),
    "tests/ci/test_ci.py": ("core-host-contracts", PASSING),
    "tests/deployment/k3s/test_k3s.py": ("k3s-offline", PASSING),
    "tests/deployment/k3s/install/test_install.py": ("k3s-install", PASSING),
    "tests/deployment/observability/test_charts.py": (
        "observability-offline",
        PASSING,
    ),
    "tests/integration/observability/test_producers.py": (
        "observability-producers",
        PASSING,
    ),
    **{
        f"tests/deployment/k3s/test_docker_{number}.py": (
            job,
            DOCKER.format(f"job={job!r}"),
        )
        for number, job in enumerate(DOCKER_JOBS)
    },
    # jobs.toml names this module as a unittest suite of the API image.
    "tests/deployment/images/test_api_start.py": (None, UNITTEST),
    # This folder is one too, but unittest finds no plain function in it.
    "tests/website_backend/shared_sessions/real_redis/test_plain.py": (
        "core-host",
        PASSING,
    ),
}


@pytest.fixture
def checkout(tmp_path):
    for relative in (
        "conftest.py",
        "pyproject.toml",
        "scripts/ci/jobs.toml",
        "scripts/ci/runner/run-pytest.sh",
        "tests/support/no_internet/sitecustomize.py",
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    return tmp_path


def write_test(root, relative, source=PASSING):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def run(root, job, options="", workers="0"):
    environment = {
        **os.environ,
        "PYTEST_ADDOPTS": options,
        "PYTEST_WORKERS": workers,
    }
    for name in ("CI_WORKER_BUDGET", "COVERAGE_FILE"):
        environment.pop(name, None)
    return subprocess.run(
        ["bash", "scripts/ci/runner/run-pytest.sh", job],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def focused(checkout, source, workers="0"):
    write_test(checkout, "tests/test_top.py", source)
    report = checkout / "test-report.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--make-test",
            "-n",
            workers,
            "tests/test_top.py",
        ],
        cwd=checkout,
        env={**os.environ, "MAKE_TEST_REPORT": str(report)},
        text=True,
        capture_output=True,
        check=False,
    )
    with redirect_stdout(io.StringIO()) as out:
        ci_image_run.print_summary(json.loads(report.read_text()))
    result.stdout += out.getvalue()
    return result


@pytest.mark.parametrize("workers", ["0", "2"])
def test_failed_nodes_round_trip_through_make(checkout, workers):
    result = focused(
        checkout,
        (FIXTURES / "failing_nodes.py").read_text(),
        workers,
    )
    assert result.returncode == 1, result.stderr
    command = next(
        line
        for line in result.stdout.splitlines()
        if line.startswith("make test TESTS")
    )
    (checkout / "Makefile").write_text(
        "test:\n\t@python -c 'import os; print(os.environ[\"TESTS\"])'\n"
    )
    pasted = subprocess.check_output(
        ["bash", "-c", command], cwd=checkout, text=True
    )
    assert sorted(shlex.split(pasted)) == [
        "tests/test_top.py::test_call[a b[$x]']",
        "tests/test_top.py::test_setup",
    ]
    assert result.stdout.splitlines()[-1] == "Skipped: 0"


@pytest.mark.parametrize("workers", ["0", "2"])
def test_missing_tool_fails_with_skip_reason(checkout, workers):
    result = focused(
        checkout,
        """
import unittest
@unittest.skipUnless(False, "needs Helm")
class TestTool(unittest.TestCase):
    def test_tool(self): pass
def test_ok(): pass
""",
        workers,
    )
    assert result.returncode == 1
    assert result.stdout.splitlines()[-1] == "Skipped: 1 (1 needs Helm)"
    assert "make test TESTS" not in result.stdout


def test_interruption_has_no_retry(checkout):
    result = focused(
        checkout,
        """
def test_first(): assert False
def test_last(): raise KeyboardInterrupt
""",
    )
    assert result.returncode == 2
    assert "make test TESTS" not in result.stdout
    assert result.stdout.splitlines()[-1] == "Skipped: 0"


def test_shuffle_replays_the_order_even_after_deselection(checkout):
    source = "".join(f"def test_{n}(): pass\n" for n in range(12))
    write_test(checkout, "tests/test_top.py", source)

    def collect(*options):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                *options,
                "tests/test_top.py",
            ],
            cwd=checkout,
            text=True,
            capture_output=True,
            check=True,
        )
        return [
            line
            for line in result.stdout.splitlines()
            if line.startswith("tests/test_top.py::")
        ]

    order = collect("--shuffle=0")
    assert len(order) == 12
    assert order == collect("--shuffle=0")
    assert order != collect("--shuffle=1")
    removed = order[3]
    assert collect("--shuffle=0", f"--deselect={removed}") == [
        name for name in order if name != removed
    ]


def selected_files(root, job):
    result = run(root, job, "--collect-only")
    assert result.returncode == 0, result.stdout + result.stderr
    return [
        line.split("::")[0]
        for line in result.stdout.splitlines()
        if "::" in line
    ]


@pytest.mark.parametrize("job", [*FOLDER_JOBS, *DOCKER_JOBS])
def test_new_file_runs_in_exactly_one_job(checkout, job):
    for relative, (_, source) in FILES.items():
        write_test(checkout, relative, source)
    assert sorted(selected_files(checkout, job)) == sorted(
        path for path, (owner, _) in FILES.items() if owner == job
    )


def test_every_test_file_belongs_to_one_job(checkout):
    files = {
        str(path.relative_to(ROOT))
        for path in (ROOT / "tests").rglob("test_*.py")
    }
    for relative in files:
        write_test(checkout, relative, UNITTEST)
        write_test(checkout, f"{relative.rpartition('/')[0]}/__init__.py", "")
    selected = Counter()
    for job in FOLDER_JOBS:
        selected.update(selected_files(checkout, job))
    # A suite can be a file or a folder.
    suites = tuple(f"{name}." for name in IN_IMAGE)
    in_image = {
        file
        for file in files
        if file.removesuffix("py").replace("/", ".").startswith(suites)
    }
    assert selected == Counter(files - in_image)


def test_the_redis_job_loads_every_file_of_its_folder(monkeypatch):
    name = "tests.website_backend.shared_sessions.real_redis"
    assert name in IN_IMAGE

    def modules(suite):
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                yield from modules(test)
            else:
                yield type(test).__module__

    monkeypatch.chdir(ROOT)
    loaded = unittest_proof.load(name)
    files = (ROOT / name.replace(".", "/")).glob("test_*.py")
    assert set(modules(loaded)) == {f"{name}.{file.stem}" for file in files}


def test_only_the_parser_runs_without_the_scanned_image(checkout):
    path = "tests/integration/documents/test_extractor.py"
    service = "tests/integration/documents/test_extractor_service.py"
    classes = {
        path: ("ExtractorRuntimeTests",),
        service: ("LeftProcessTests", "ServiceTests"),
    }
    for file, names in classes.items():
        source = "import unittest\n" + "".join(
            f"class {name}(unittest.TestCase):\n"
            "    def test_probe(self): pass\n"
            for name in names
        )
        write_test(checkout, file, source)
    result = run(checkout, "core-host", "--collect-only")
    assert result.returncode == 0, result.stdout + result.stderr
    assert [line for line in result.stdout.splitlines() if "::" in line] == [
        f"{path}::ExtractorRuntimeTests::test_probe"
    ]

    # The image job runs both the parser and service suites.
    job = JOBS["scan-extractor"]
    modules = [suite.removeprefix("unittest/") for suite in job["suites"]]
    assert modules == [
        file.removesuffix(".py").replace("/", ".") for file in classes
    ]
    assert job["command"].split()[-len(modules) :] == modules
    for module, names in zip(modules, classes.values(), strict=True):
        loaded = unittest.defaultTestLoader.loadTestsFromName(module)
        assert {
            type(test).__name__ for group in loaded for test in group
        } == set(names)


def test_a_missing_compiler_fails_ci(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("CI_ENV", raising=False)
    with pytest.raises(unittest.SkipTest, match="javac"):
        fixtures.compile_parser(tmp_path)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(AssertionError, match="javac"):
        fixtures.compile_parser(tmp_path)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (DOCKER.format(""), "docker marker jobs [None]"),
        (DOCKER.format("job='core-hots'"), "docker marker jobs ['core-hots']"),
        # These jobs exist, but they never select the marker.
        *(
            (DOCKER.format(f"job={job!r}"), f"docker marker jobs [{job!r}]")
            for job in FOLDER_JOBS
        ),
        (
            DOCKER.format(f"job={DOCKER_JOBS[0]!r}")
            + f"pytestmark = pytest.mark.docker(job={DOCKER_JOBS[0]!r})\n",
            f"docker marker jobs {DOCKER_JOBS[:1] * 2}",
        ),
        ("def probe(): pass\n", "No collected tests from"),
        (
            "import pytest\npytest.skip('probe', allow_module_level=True)\n",
            "No collected tests from",
        ),
    ],
    ids=[
        "no job",
        "unknown job",
        *FOLDER_JOBS,
        "two markers",
        "no tests",
        "skipped module",
    ],
)
def test_test_that_no_job_would_run_is_rejected(checkout, source, message):
    write_test(checkout, "tests/test_top.py")
    write_test(checkout, "tests/new_area/test_bad.py", source)
    result = run(checkout, "core-host")
    assert result.returncode == pytest.ExitCode.INTERRUPTED
    assert message in result.stdout
    assert "tests/new_area/test_bad.py" in result.stdout


@pytest.mark.parametrize("workers", ["0", "2"])
@pytest.mark.parametrize(
    ("options", "conftest", "message"),
    [
        ("--ignore=tests/area", "", "No collected tests from"),
        ("--deselect=tests/area/test_lost.py", "", "This job must also run"),
        ("-k top", "", "This job must also run"),
        ("", "collect_ignore = ['test_lost.py']\n", "No collected tests from"),
    ],
    ids=["ignored folder", "deselected", "keyword", "ignored"],
)
def test_job_that_leaves_out_a_whole_file_fails(
    checkout, options, conftest, message, workers
):
    write_test(checkout, "tests/test_top.py")
    write_test(checkout, "tests/area/test_lost.py")
    write_test(checkout, "tests/area/conftest.py", conftest)
    result = run(checkout, "core-host", options, workers)
    assert result.returncode in {
        pytest.ExitCode.INTERRUPTED,
        pytest.ExitCode.TESTS_FAILED,  # xdist still runs the other tests.
    }
    assert f"{message} tests/area/test_lost.py" in result.stdout


def test_runs_that_end_together_share_no_temporary_folder(
    checkout, monkeypatch
):
    shared = checkout / "shared"
    shared.mkdir()
    monkeypatch.setenv("TMPDIR", str(shared))
    write_test(checkout, "tests/test_top.py", "def test(tmp_path): pass\n")
    assert run(checkout, "core-host", workers="2").returncode == 0
    assert run(checkout, "core-host").returncode == 0
    assert len(list(shared.glob("*/pytest"))) == 2
    assert not list(shared.glob("pytest-of-*"))


@pytest.mark.parametrize("job", [*FOLDER_JOBS, *DOCKER_JOBS])
def test_every_job_uses_the_folder_that_it_creates(checkout, monkeypatch, job):
    programs, scratch = checkout / "programs", checkout / "scratch"
    programs.mkdir()
    scratch.mkdir()
    python = programs / "python3"
    python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    python.chmod(0o700)
    monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")
    monkeypatch.setenv("TMPDIR", str(scratch))
    arguments = run(checkout, job).stdout.splitlines()
    (folder,) = scratch.iterdir()
    assert f"--basetemp={folder}/pytest" in arguments
    # Tests that share Docker names and ports run one by one.
    assert ("-n" in arguments) == (job in FOLDER_JOBS)


@pytest.mark.parametrize("workers", ["0", "2"])
def test_proof_counts_a_skip_during_collection(checkout, workers):
    source = f"""import pytest
def pytest_generate_tests(metafunc):
    if metafunc.cls: pytest.skip("probe")
{PASSING}class TestSkipped:
    def test_lost(self): pass
"""
    write_test(checkout, "tests/test_top.py", source)
    result = run(checkout, "core-host", workers=workers)
    assert "CI_TEST_PROOF pytest core-host 1 1 1\n" in result.stdout


def test_a_test_never_changes_the_repository_of_a_git_hook(
    checkout, tmp_path_factory
):
    other = tmp_path_factory.mktemp("other")
    subprocess.run(["git", "init", "-q", other], check=True)
    write_test(checkout, "tests/ci/test_commit.py", COMMIT)
    # This account signs its commits, but nobody can enter the password.
    signing = checkout / "signing"
    signing.write_text("[commit]\ngpgsign = true\n[gpg]\nprogram = false\n")
    environment = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": str(signing),
        "GIT_DIR": f"{other}/.git",
        "GIT_COMMON_DIR": f"{other}/.git",
        "GIT_INDEX_FILE": f"{other}/.git/index",
        "GIT_WORK_TREE": f"{other}",
    }
    command = [sys.executable, "-B", "-m", "pytest", "-q", "tests/ci"]
    result = subprocess.run(
        command, cwd=checkout, env=environment, check=False
    )
    count = ["git", "-C", other, "rev-list", "--all", "--count"]
    assert subprocess.check_output(count).strip() == b"0"
    assert result.returncode == 0
