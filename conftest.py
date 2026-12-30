"""Share test settings, check what a run selects and prove that it ran.

A test's folder decides which CI job runs it.
scripts/ci/runner/run-pytest.sh has the list.
"""

import hashlib
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path

import pytest
import tomllib
from hypothesis import settings
from hypothesis.configuration import set_hypothesis_home_dir

# A failed property test prints how to repeat it, so an example database adds
# nothing. Both profiles disable it, and the per-example wall-clock deadline:
# CI shares loaded hosts, and a slow first example (cold caches) is not a
# defect. Tests that need a time bound should assert it explicitly.
# A pull request tries the same examples each time, so that only its own change
# can break it. The nightly run tries new ones. On GitHub, Hypothesis starts
# from settings of its own, so each profile names every value.
shared = settings(database=None, deadline=None, print_blob=True)
settings.register_profile("fixed", shared, derandomize=True)
settings.register_profile("random", shared, derandomize=False)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "fixed"))

# On Ubuntu, the group of a new account may change its files. The product
# refuses many files like that, also those that a test makes.
os.umask(0o022)

for name in (
    # A Git hook sets these. Then Git ignores the folder of a test and changes
    # this checkout.
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    # A proxy would take a test to the internet, past the block below.
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
):
    os.environ.pop(name, None)

# Tests commit under this name. The Git settings of the account don't count. It
# can sign its commits, for example.
os.environ.update(
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_AUTHOR_NAME="Test",
    GIT_AUTHOR_EMAIL="test@example.test",
    GIT_COMMITTER_NAME="Test",
    GIT_COMMITTER_EMAIL="test@example.test",
)

# No test may reach the internet. A sync that has lost its stand-in would
# download the whole catalog of a real site.
NO_INTERNET = Path(__file__).with_name("tests") / "support/no_internet"
runpy.run_path(str(NO_INTERNET / "sitecustomize.py"))
# A program that a test starts also needs the product.
SOURCE = Path(__file__).with_name("src")
os.environ["PYTHONPATH"] = os.pathsep.join(
    filter(None, (str(NO_INTERNET), str(SOURCE), os.getenv("PYTHONPATH")))
)

JOBS = Path(__file__).with_name("scripts") / "ci/jobs.toml"
OWN = pytest.StashKey[set[pytest.Item]]()


def pytest_addoption(parser):
    parser.addoption(
        "--shuffle",
        type=int,
        metavar="SEED",
        help="Run tests in seeded order on one worker. Repeat with the "
        "same seed to reproduce the order.",
    )
    parser.addoption(
        "--make-test", action="store_true", help="Report working tree tests."
    )
    parser.addoption("--ci-test-suite", help="Report this CI suite's counts.")
    parser.addoption("--ci-worker-budget", help="Share local CI worker slots.")


def did_skip(report):
    # pytest.xfail(run=False) also reports a test that did not run.
    xfail = getattr(report, "wasxfail", None)
    return report.skipped and (xfail is None or xfail.startswith("[NOTRUN]"))


class PytestProof:
    """Count completed test items independently of the terminal summary."""

    def __init__(self, suite):
        self.suite = suite
        self.completed = set()
        self.skipped = set()

    def pytest_collectreport(self, report):
        # A skipped module has no test items that could report the skip.
        if report.skipped:
            self.completed.add(report.nodeid)
            self.skipped.add(report.nodeid)

    def pytest_runtest_logreport(self, report):
        if did_skip(report):
            self.skipped.add(report.nodeid)
        if report.when == "teardown":
            self.completed.add(report.nodeid)

    def pytest_sessionfinish(self, session):
        executed = self.completed - self.skipped
        skipped = self.completed & self.skipped
        print(
            f"\nCI_TEST_PROOF pytest {self.suite} {session.testscollected} "
            # One write, so that no error output comes before the line ends.
            f"{len(executed)} {len(skipped)}\n",
            end="",
            flush=True,
        )


class WorkingTreeReport:
    """Record setup errors, failed tests and module skips on the controller."""

    def __init__(self):
        self.failed = set()
        self.skipped = {}

    def pytest_collectreport(self, report):
        if report.skipped:
            self.record_skip(report)

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.failed.add(report.nodeid)
        if did_skip(report):
            self.record_skip(report)

    def record_skip(self, report):
        reason = report.longrepr[2].removeprefix("Skipped: ")
        self.skipped[report.nodeid] = reason

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_sessionfinish(self, session):
        result = yield
        failed = []
        if session.exitstatus == pytest.ExitCode.TESTS_FAILED:
            failed = sorted(self.failed)
        skipped = list(self.skipped.values())
        # The image has everything that a test needs.
        if not session.exitstatus and skipped:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        path = Path(os.environ["MAKE_TEST_REPORT"])
        path.write_text(json.dumps({"failed": failed, "skipped": skipped}))
        return result


class PytestWorkerBudget:
    """Release a slot between tests so other lanes can use it immediately."""

    def __init__(self, reserve):
        self.reserve = reserve

    @pytest.hookimpl(wrapper=True)
    def pytest_collection(self):
        with self.reserve():
            return (yield)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self):
        with self.reserve():
            return (yield)


def pytest_configure(config):
    if config.getoption("--shuffle") is not None and config.getoption(
        "numprocesses", default=0
    ):
        raise pytest.UsageError("--shuffle needs a single process. Use -n 0.")
    if directory := config.getoption("--ci-worker-budget"):
        from scripts.ci.runner.ci_worker_budget import worker_slot

        config.pluginmanager.register(
            PytestWorkerBudget(lambda: worker_slot(Path(directory)))
        )
    # Hypothesis keeps its caches here. CI images mount the checkout read-only,
    # where the default location is unusable.
    cache = tempfile.TemporaryDirectory(prefix="depositarai-hypothesis-")
    config.add_cleanup(cache.cleanup)
    os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = cache.name
    set_hypothesis_home_dir(cache.name)
    suite = config.getoption("--ci-test-suite")
    if not hasattr(config, "workerinput"):
        # The controller receives every worker's test reports.
        if suite:
            config.pluginmanager.register(PytestProof(suite))
        if config.getoption("--make-test"):
            config.pluginmanager.register(WorkingTreeReport())


def docker_suites(runner):
    """Read the suites that run only in the CI jobs that use Docker."""
    jobs = tomllib.loads(JOBS.read_text(encoding="utf-8"))["jobs"].values()
    suites = [
        suite
        for job in jobs
        if job["container"]
        for suite in job.get("container_only", job.get("suites", ()))
    ]
    prefix = f"{runner}/"
    return {s.removeprefix(prefix) for s in suites if s.startswith(prefix)}


def docker_job(item):
    marker = item.get_closest_marker("docker")
    return marker.kwargs.get("job") if marker else None


def dotted_name(item):
    path, *names = item.nodeid.split("::")
    return ".".join([*Path(path).with_suffix("").parts, *names, ""])


def reject(session, reason):
    """Fail the collection. xdist hides an exception of a worker process."""
    report = pytest.CollectReport("test selection", "failed", reason, [])
    session.ihook.pytest_collectreport(report=report)


def check_docker_markers(session, items, docker_jobs):
    """Require that exactly one job selects each test that needs Docker."""
    for item in items:
        marks = list(item.iter_markers("docker"))
        jobs = [mark.kwargs.get("job") for mark in marks]
        if marks and (len(marks) > 1 or jobs[0] not in docker_jobs):
            reject(
                session,
                f"{item.nodeid}: docker marker jobs {jobs}. Give the "
                "test one marker, docker(job='<ID>'), for one of these jobs: "
                f"{', '.join(sorted(docker_jobs))}.",
            )
            return


def check_files(session, config, items):
    """Require a test from every test file in the folders of a CI job."""
    root = config.rootpath
    folders = [root / folder for folder in config.args]
    # Only the launcher names folders owned by other jobs. An ignore from
    # PYTEST_ADDOPTS or pytest's configuration must not hide a missing file.
    other_jobs = [
        root / option.removeprefix("--ignore=")
        for option in config.invocation_params.args
        if option.startswith("--ignore=")
    ]
    files = {file for folder in folders for file in folder.rglob("test_*.py")}
    empty = [
        str(file.relative_to(root))
        for file in files - {item.path for item in items}
        if not any(file.is_relative_to(folder) for folder in other_jobs)
    ]
    if empty:
        names = ", ".join(sorted(empty))
        reject(session, f"No collected tests from {names}")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(session, config, items):
    job = config.getoption("--ci-test-suite")
    docker_jobs = docker_suites("pytest")
    check_docker_markers(session, items, docker_jobs)
    # A failed import has no tests either, but pytest reports the reason.
    if job and not session.testsfailed:
        check_files(session, config, items)
    # These tests need the container job's environment even under pytest. That
    # job runs unittest, which finds no plain function, so functions stay here.
    in_image = tuple(f"{suite}." for suite in docker_suites("unittest"))
    left_out = [
        item
        for item in items
        if dotted_name(item).startswith(in_image)
        and issubclass(getattr(item, "cls", None) or object, unittest.TestCase)
    ]
    items[:] = [i for i in items if i not in left_out]
    config.hook.pytest_deselected(items=left_out)
    if job:
        own = job if job in docker_jobs else None
        config.stash[OWN] = {i for i in items if docker_job(i) == own}
    if (seed := config.getoption("--shuffle")) is not None:
        reporter = config.pluginmanager.get_plugin("terminalreporter")
        if reporter:
            reporter.write_line(f"Test order: --shuffle={seed}")

        def order(item):
            # Keep module and class fixtures together. Each name has its own
            # key so removing tests preserves the order of the survivors.
            module, _, _ = item.nodeid.partition("::")
            cls = item.getparent(pytest.Class)
            group = cls.nodeid if cls else module
            return tuple(
                hashlib.sha256(f"{seed}:{name}".encode()).digest()
                for name in (module, group, item.nodeid)
            )

        items.sort(key=order)


def pytest_collection_finish(session):
    """Stop a CI job that leaves out a test which no other job runs."""
    lost = session.config.stash.get(OWN, set()) - set(session.items)
    if lost:
        names = ", ".join(sorted(item.nodeid for item in lost))
        reject(session, f"This job must also run {names}")
