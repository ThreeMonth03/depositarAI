"""Validate explicit test tiers and shared test settings before collection."""

import ast
import os
import subprocess
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from unittest import TestCase

import pytest
from _pytest.mark import MarkMatcher
from _pytest.mark.expression import Expression
from hypothesis import settings
from hypothesis.configuration import set_hypothesis_home_dir

# Property tests are derandomized, so an example database adds nothing.
# CI images mount the checkout read-only, where the default location is
# unusable. Verbose runs still read the built-in default database when they
# print changed settings, so point that lookup at a writable temporary path.
# The profile disables the database; Hypothesis keeps only its caches there.
# It also disables the per-example wall-clock deadline: CI shares loaded hosts,
# and a slow first example (cold caches) is not a defect. Tests that need a
# time bound should assert it explicitly.
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = os.path.join(
    tempfile.gettempdir(), f"depositarai-hypothesis-{os.getuid()}"
)
settings.register_profile("repository", database=None, deadline=None)
settings.load_profile("repository")

TIERS = frozenset({"unit", "integration", "image", "web"})
SHARED_SESSIONS = "tests/website_backend/test_shared_sessions.py"
# Mirror Make and CI marker selection. web/all also covers the OSS aggregate.
PYTEST_PROFILES = (
    ("unit", "unit"),
    ("geo-maintenance", "geo_maintenance"),
    ("performance", "performance"),
    (
        "integration/core",
        "host_search or (integration and not "
        "(dedicated or host_runtime or host_contracts))",
    ),
    ("integration/contracts", "host_contracts"),
    ("integration/runtime", "host_runtime"),
    ("image/checkout", "api_checkout"),
    ("image/search", "image and not (dedicated or api_checkout)"),
    ("image/session-schema", "session_schema"),
    ("web/contracts", "web_contract"),
    ("web/common", "web_common and not web_trace"),
    ("web/trace", "web_trace"),
    ("web/bootstrap", "web_bootstrap"),
    ("duplication", "duplication"),
    ("web/intranet", "web_intranet"),
    (
        "web/oss-policy-anubis",
        "oss_policy_anubis and not "
        "(oss_policy_native or oss_policy_runtime or oss_policy_move_native)",
    ),
    ("web/oss-policy-native", "oss_policy_native or oss_policy_move_native"),
    (
        "web/oss-policy-runtime",
        "oss_policy_runtime and not oss_policy_move_gateway",
    ),
    ("web/oss-gateway-a", "oss_gateway_a or oss_policy_move_gateway"),
    ("web/oss-gateway-b", "oss_gateway_b"),
    (
        "web/all",
        "oss_policy_anubis or oss_policy_runtime or "
        "oss_gateway_a or oss_gateway_b",
    ),
)
PATH_SELECTED_LANES = (
    "core-unit",
    "geo-maintenance",
    "host-contracts",
    "host-runtime",
    "api-checkout",
    "search-image",
    "search-and-web",
    "session-schema",
    "web-contract",
    "web-common",
    "web-trace",
    "web-bootstrap",
    "duplication",
    "web-intranet",
    "web-public-entry",
)
LANE_SELECTIONS = pytest.StashKey()
# Direct unittest runs in Make, standalone CI jobs and RESOURCE_PROFILES.md.
UNITTEST_PROFILES = {
    "image/runtime-tls": (
        "tests/deployment/edge_tls/test_runtime_tls_defaults.py",
    ),
    "image/catalog-staging": ("tests/catalog/test_existing_service.py",),
    "web/shared-sessions": (SHARED_SESSIONS,),
    "lint": (
        "tests/ci/test_programs_in_strings.py",
        "tests/ci/test_tool_policy.py",
        "tests/ci/test_dependency_versions.py",
        "tests/ci/test_python_gates.py",
        "tests/ci/test_shellcheck_changed.py",
        "tests/ci/test_dockerfile_style.py",
        "tests/ci/test_yaml_lint.py",
        "tests/ci/test_lua_lint.py",
        "tests/ci/test_python_lint_gate.py",
    ),
    "container-images": (
        "tests/ci/test_container_scan.py",
        "tests/ci/test_container_scope.py",
        "tests/ci/test_chart_scan.py",
        "tests/deployment/images/test_dockerfile_policy.py",
    ),
    "k3s-offline": tuple(
        f"tests/deployment/k3s/test_{module}.py"
        for module in (
            "affinity",
            "preflight",
            "chart",
            "visibility",
            "runbook",
            "refresh_budget",
            "capacity",
            "release",
            "scratch_cleanup",
        )
    ),
    "observability/chart": ("tests/deployment/observability/test_chart.py",),
    "observability/pipeline": (
        "tests/integration/public_entry/test_abuse_alerts.py",
        "tests/integration/public_entry/test_image_filesystem_alerts.py",
        "tests/integration/public_entry/test_product_health_alerts.py",
        "tests/integration/public_entry/test_observability_pipeline.py",
    ),
    "document-extractor": ("tests/integration/documents/test_extractor.py",),
    "contribution": ("tests/ci/test_contribution.py",),
}


def matching_profiles(item, pytest_profiles, matcher):
    path = item.nodeid.split("::", 1)[0]
    for name, expression in pytest_profiles:
        if expression.evaluate(matcher):
            yield name
    cls = getattr(item, "cls", None)
    if cls is not None and issubclass(cls, TestCase):
        for name, paths in UNITTEST_PROFILES.items():
            if path in paths:
                yield name


def short_list(names):
    names = sorted(names)
    sample = ", ".join(names[:5])
    return f"{sample} (+{len(names) - 5} more)" if len(names) > 5 else sample


def test_module_paths(config):
    root = config.rootpath
    return {
        path.relative_to(root)
        for directory in config.getini("testpaths")
        for pattern in config.getini("python_files")
        for path in (root / directory).rglob(pattern)
        if path.is_file()
    }


def lane_selections(root):
    rows = subprocess.check_output(
        [
            "bash",
            "scripts/ci/run-pytest.sh",
            "--describe-selections",
            *PATH_SELECTED_LANES,
        ],
        cwd=root,
        text=True,
    )
    for row in rows.splitlines():
        lane, *args = row.rstrip("\t").split("\t")
        mark_index = args.index("-m")
        marks = args[mark_index + 1]
        if lane == "web-public-entry":
            # All policy and gateway shards share the aggregate lane's paths.
            shards = [
                expr
                for name, expr in PYTEST_PROFILES
                if name.startswith("web/oss-")
            ]
            marks = " or ".join(f"({expr})" for expr in [marks, *shards])
        paths = tuple(
            Path(arg) for arg in args[:mark_index] if not arg.startswith("-")
        )
        ignored = {
            Path(arg.removeprefix("--ignore="))
            for arg in args
            if arg.startswith("--ignore=")
        }
        yield lane, Expression.compile(marks), paths, ignored


def marker_names(nodes):
    for node in nodes:
        for part in ast.walk(node):
            if (
                isinstance(part, ast.Attribute)
                and isinstance(base := part.value, ast.Attribute)
                and base.attr == "mark"
                and isinstance(base.value, ast.Name)
                and base.value.id == "pytest"
            ):
                yield part.attr


PYTEST_IMPORT_GUARD = ast.dump(
    ast.parse('"pytest" in sys.modules', mode="eval").body
)


def module_marker_statements(tree):
    for statement in tree.body:
        yield statement
        if (
            isinstance(statement, ast.If)
            and ast.dump(statement.test) == PYTEST_IMPORT_GUARD
        ):
            yield from statement.body


def static_marker_sets(path):
    tree = ast.parse(path.read_bytes(), filename=str(path))
    marks = set()
    for statement in module_marker_statements(tree):
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark"
            for target in statement.targets
        ):
            marks.update(marker_names([statement.value]))
        elif (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and statement.target.id == "pytestmark"
            and statement.value is not None
        ):
            marks.update(marker_names([statement.value]))
    yield marks
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            decorators = set(marker_names(node.decorator_list))
            if decorators:
                yield marks | decorators


def missed_lanes(path, matcher, selections):
    for lane, expression, paths, ignored in selections:
        if expression.evaluate(matcher) and (
            path in ignored
            or not any(path.is_relative_to(root) for root in paths)
        ):
            yield f"{lane} does not collect {path}"


def check_test_profiles(items, root, selections):
    profiles = [
        (name, Expression.compile(marks)) for name, marks in PYTEST_PROFILES
    ]
    counts = defaultdict(Counter)
    uncovered = set()
    omitted = set()
    for item in items:
        matcher = MarkMatcher.from_markers(item.iter_markers())
        matches = list(matching_profiles(item, profiles, matcher))
        if not matches:
            uncovered.add(item.nodeid)
        for name in matches:
            counts[name][item.nodeid] += 1
        # Collection also covers marker aliases and dynamically applied marks.
        omitted.update(
            missed_lanes(item.path.relative_to(root), matcher, selections)
        )

    duplicates = [
        f"{nodeid} ({name})"
        for name, nodeids in counts.items()
        for nodeid, count in nodeids.items()
        if count > 1
    ]
    errors = []
    if uncovered:
        errors.append(f"Uncovered test IDs: {short_list(uncovered)}")
    if duplicates:
        errors.append(f"Duplicate test IDs: {short_list(duplicates)}")
    errors.extend(sorted(omitted))
    if errors:
        raise pytest.UsageError("\n".join(errors))


def check_tier(item):
    module = item.getparent(pytest.Module)
    explicit = [mark.name for mark in module.own_markers if mark.name in TIERS]
    tiers = [mark.name for mark in item.iter_markers() if mark.name in TIERS]
    if len(explicit) != 1 or explicit != tiers:
        raise pytest.UsageError(
            f"{item.nodeid} needs exactly one module tier. "
            "Add `import pytest` and declare `pytestmark = pytest.mark.<tier>` "
            "at module scope, using unit, integration, image, or web as tier. "
            "Remove extra tier marks from the module and its tests."
        )
    if os.environ.get("DEPOSITAR_TEST_HOST_CORE") == "1":
        dependency = item.get_closest_marker("image_dependency")
        if dependency is not None:
            item.add_marker(pytest.mark.skip(reason=dependency.args[0]))


def pytest_addoption(parser):
    parser.addoption("--ci-test-suite", help="Report this CI suite's counts.")
    parser.addoption("--ci-worker-budget", help="Share local CI worker slots.")
    parser.addoption(
        "--check-test-tiers",
        action="store_true",
        help="Check test module collection, lane paths and profile coverage.",
    )


class PytestProof:
    """Count completed test items independently of the terminal summary."""

    def __init__(self, suite):
        self.suite = suite
        self.completed = set()
        self.skips = {}

    def pytest_runtest_logreport(self, report):
        xfail = getattr(report, "wasxfail", None)
        if report.skipped and xfail is None:
            reason = report.longrepr[2].removeprefix("Skipped:").strip()
            self.skips[report.nodeid] = reason not in {
                "",
                "Skipped",
                "unconditional skip",
            }
        elif report.skipped and xfail.startswith("[NOTRUN] "):
            self.skips[report.nodeid] = bool(
                xfail.removeprefix("[NOTRUN] ").strip()
            )
        if report.when == "teardown":
            self.completed.add(report.nodeid)

    def pytest_sessionfinish(self, session):
        skipped = self.completed & self.skips.keys()
        reasonless = sum(not self.skips[node] for node in skipped)
        print(
            f"\nCI_TEST_PROOF pytest {self.suite} {session.testscollected} "
            f"{len(self.completed - skipped)} {len(skipped)} {reasonless}",
            flush=True,
        )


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
    if directory := config.getoption("--ci-worker-budget"):
        from scripts.ci.ci_worker_budget import worker_slot

        config.pluginmanager.register(
            PytestWorkerBudget(lambda: worker_slot(Path(directory)))
        )
    if hasattr(config, "workerinput"):
        cache = tempfile.TemporaryDirectory(prefix="depositarai-hypothesis-")
        config.add_cleanup(cache.cleanup)
        os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = cache.name
        set_hypothesis_home_dir(cache.name)
    elif suite := config.getoption("--ci-test-suite"):
        # The controller receives every worker's test reports.
        config.pluginmanager.register(PytestProof(suite))


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    config = session.config
    if not config.getoption("--check-test-tiers"):
        return
    selections = tuple(lane_selections(config.rootpath))
    config.stash[LANE_SELECTIONS] = selections
    if hasattr(config, "workerinput"):
        return
    omitted = {
        error
        for path in test_module_paths(config)
        for markers in static_marker_sets(config.rootpath / path)
        for error in missed_lanes(path, markers.__contains__, selections)
    }
    if omitted:
        raise pytest.UsageError("\n".join(sorted(omitted)))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    for item in items:
        check_tier(item)
    if config.getoption("--check-test-tiers"):
        expected = test_module_paths(config)
        collected = {item.path.relative_to(config.rootpath) for item in items}
        missing = expected - collected
        if missing:
            names = short_list(str(path) for path in missing)
            raise pytest.UsageError(f"No collected tests from {names}")
        check_test_profiles(
            items, config.rootpath, config.stash[LANE_SELECTIONS]
        )
