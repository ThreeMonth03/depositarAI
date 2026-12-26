"""Check that a test's folder and marker decide which CI job runs it."""

import os
import subprocess
import sys
from collections import Counter

import pytest
import tomllib

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
SUITES = [
    (*suite.split("/", 1), job["container"])
    for job in tomllib.loads(
        (ROOT / "scripts/ci/jobs.toml").read_text(encoding="utf-8")
    )["jobs"].values()
    for suite in job.get("suites", ())
]
FOLDER_JOBS = [
    name for kind, name, docker in SUITES if kind == "pytest" and not docker
]
DOCKER_JOBS = [
    name for kind, name, docker in SUITES if kind == "pytest" and docker
]
IN_IMAGE = {name for kind, name, _ in SUITES if kind == "unittest"}
PASSING = "def test_probe(): pass\n"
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
    "tests/deployment/images/test_api_start.py": (None, PASSING),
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
        write_test(checkout, relative)
        write_test(checkout, f"{relative.rpartition('/')[0]}/__init__.py", "")
    selected = Counter()
    for job in FOLDER_JOBS:
        selected.update(selected_files(checkout, job))
    in_image = {f"{name.replace('.', '/')}.py" for name in IN_IMAGE} & files
    assert selected == Counter(files - in_image)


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
        ("--deselect=tests/area/test_lost.py", "", "This job must also run"),
        ("-k top", "", "This job must also run"),
        ("", "collect_ignore = ['test_lost.py']\n", "No collected tests from"),
    ],
    ids=["deselected", "keyword", "ignored"],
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
    environment = {
        **os.environ,
        **dict.fromkeys(("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"), "Fixture"),
        **dict.fromkeys(("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"), "f@x"),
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
