"""Assign test tiers and shared test settings before collection."""

import os
import tempfile
from collections import Counter, defaultdict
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
UNIT_DIRS = {"catalog", "operations", "quality"}
# These probes also run with the stdlib loader or from an isolated image.
PROBES = {
    "search/tests/test_runtime_tls_defaults.py": ("image", "dedicated"),
    "search/tests/test_shared_sessions.py": ("web", "dedicated"),
    "search/tests/test_web_overview.py": ("web", "web_common"),
    "tests/unit/catalog/test_existing_service.py": ("image", "dedicated"),
}
DEDICATED = {
    "tests/unit/ci/test_programs_in_strings.py",
    "tests/integration/documents/test_extractor.py",
    "tests/integration/public_entry/test_abuse_alerts.py",
    "tests/integration/public_entry/test_image_filesystem_alerts.py",
    "tests/integration/public_entry/test_observability_pipeline.py",
    "tests/unit/deployment/test_container_scan.py",
    "tests/unit/deployment/test_container_scope.py",
    "tests/unit/deployment/test_python_lint_gate.py",
}

TEST_TREES = ("tests/", "search/tests/")
SHARED_SESSIONS = "search/tests/test_shared_sessions.py"
# Mirror Make and CI selection. web/all also covers its narrower OSS shards.
PYTEST_PROFILES = (
    ("unit", "tests/", "unit"),
    ("geo-maintenance", "tests/unit/catalog/", "geo_maintenance"),
    ("performance", "tests/integration/", "performance"),
    (
        "integration/core",
        TEST_TREES,
        "host_search or (integration and not "
        "(dedicated or host_runtime or host_contracts))",
    ),
    ("integration/contracts", TEST_TREES, "host_contracts"),
    ("integration/runtime", "tests/", "host_runtime"),
    ("image/checkout", "tests/", "api_checkout"),
    ("image/search", "search/tests/", "image and not dedicated"),
    ("image/session-schema", f"{SHARED_SESSIONS}::SessionSchemaTests::", None),
    ("web/contracts", "tests/test_search_web_deploy.py::", "web_contract"),
    ("web/common", "search/tests/", "web_common"),
    ("web/trace", "tests/unit/trace/", None),
    (
        "web/bootstrap",
        "tests/unit/deployment/gateway/test_activation.py::"
        "NativeBootstrapTests::",
        None,
    ),
    ("duplication", "tests/unit/ci/", "duplication"),
    ("web/intranet", "tests/integration/", "web_intranet"),
    (
        "web/oss-policy-anubis",
        "tests/integration/",
        "oss_policy_anubis and not "
        "(oss_policy_native or oss_policy_runtime or oss_policy_move_native)",
    ),
    (
        "web/oss-policy-native",
        "tests/integration/",
        "oss_policy_native or oss_policy_move_native",
    ),
    (
        "web/oss-policy-runtime",
        "tests/integration/",
        "oss_policy_runtime and not oss_policy_move_gateway",
    ),
    (
        "web/oss-gateway-a",
        "tests/integration/",
        "oss_gateway_a or oss_policy_move_gateway",
    ),
    ("web/oss-gateway-b", "tests/integration/", "oss_gateway_b"),
    (
        "web/all",
        "tests/integration/",
        "oss_policy_anubis or oss_policy_runtime or "
        "oss_gateway_a or oss_gateway_b",
    ),
)
# Direct unittest runs in Make, standalone CI jobs and RESOURCE_PROFILES.md.
UNITTEST_PROFILES = {
    "image/runtime-tls": ("search/tests/test_runtime_tls_defaults.py",),
    "image/catalog-staging": ("tests/unit/catalog/test_existing_service.py",),
    "web/shared-sessions": (SHARED_SESSIONS,),
    "lint": (
        "tests/unit/ci/test_programs_in_strings.py",
        "tests/unit/deployment/test_python_lint_gate.py",
    ),
    "container-images": (
        "tests/unit/deployment/test_container_scan.py",
        "tests/unit/deployment/test_container_scope.py",
    ),
    "k3s-offline": tuple(
        f"tests/unit/deployment/k3s/test_{module}.py"
        for module in (
            "access",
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
    "observability/chart": (
        "tests/unit/deployment/observability/test_chart.py",
    ),
    "observability/pipeline": (
        "tests/integration/public_entry/test_abuse_alerts.py",
        "tests/integration/public_entry/test_image_filesystem_alerts.py",
        "tests/integration/public_entry/test_observability_pipeline.py",
    ),
    "document-extractor": ("tests/integration/documents/test_extractor.py",),
    "contribution": ("tests/unit/deployment/test_contribution.py",),
}


def matching_profiles(item, pytest_profiles):
    path = item.nodeid.split("::", 1)[0]
    matcher = MarkMatcher.from_markers(item.iter_markers())
    for name, prefixes, expression in pytest_profiles:
        if path == SHARED_SESSIONS and name in {"image/search", "web/common"}:
            continue
        if item.nodeid.startswith(prefixes) and (
            expression is None or expression.evaluate(matcher)
        ):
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


def check_test_profiles(items):
    profiles = [
        (name, prefixes, Expression.compile(marks) if marks else None)
        for name, prefixes, marks in PYTEST_PROFILES
    ]
    counts = defaultdict(Counter)
    uncovered = set()
    for item in items:
        matches = list(matching_profiles(item, profiles))
        if not matches:
            uncovered.add(item.nodeid)
        for name in matches:
            counts[name][item.nodeid] += 1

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
    if errors:
        raise pytest.UsageError("\n".join(errors))


def default_marks(path):
    name = path.as_posix()
    if name in PROBES:
        return PROBES[name]
    if path.parts[:2] == ("search", "tests"):
        return ("image",)
    if path.parts[:3] == ("tests", "unit", "trace"):
        return ("web", "web_common")
    if name in DEDICATED or name.startswith(
        ("tests/unit/deployment/k3s/", "tests/unit/deployment/observability/")
    ):
        return ("integration", "dedicated")
    if path.parts[:2] == ("tests", "unit") and path.parts[2] in UNIT_DIRS:
        return ("unit",)
    return ("integration",)


def assign_tier(item, path):
    explicit = [
        marker.name
        for marker in item.getparent(pytest.Module).own_markers
        if marker.name in TIERS
    ]
    if not explicit:
        for mark in default_marks(path):
            item.add_marker(mark)
    tiers = [mark.name for mark in item.iter_markers() if mark.name in TIERS]
    if len(tiers) != 1:
        raise pytest.UsageError(f"{item.nodeid} needs exactly one module tier")
    if os.environ.get("DEPOSITAR_TEST_HOST_CORE") == "1":
        dependency = item.get_closest_marker("image_dependency")
        if dependency is not None:
            item.add_marker(pytest.mark.skip(reason=dependency.args[0]))
    return tiers[0]


def pytest_addoption(parser):
    parser.addoption("--ci-test-suite", help="Report this CI suite's counts.")
    parser.addoption(
        "--check-test-tiers",
        action="store_true",
        help="Check module collection and test coverage by Make/CI profiles.",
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


def pytest_configure(config):
    if hasattr(config, "workerinput"):
        cache = tempfile.TemporaryDirectory(prefix="depositarai-hypothesis-")
        config.add_cleanup(cache.cleanup)
        os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = cache.name
        set_hypothesis_home_dir(cache.name)
    elif suite := config.getoption("--ci-test-suite"):
        # The controller receives every worker's test reports.
        config.pluginmanager.register(PytestProof(suite))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    tiers_by_path = {}
    for item in items:
        path = item.path.relative_to(config.rootpath)
        tier = assign_tier(item, path)
        if tiers_by_path.setdefault(path, tier) != tier:
            raise pytest.UsageError(f"Conflicting test tiers in {path}")
    if config.getoption("--check-test-tiers"):
        expected = {
            path.relative_to(config.rootpath)
            for directory in ("tests", "search/tests")
            for path in (config.rootpath / directory).rglob("test_*.py")
        }
        missing = expected - tiers_by_path.keys()
        if missing:
            names = short_list(str(path) for path in missing)
            raise pytest.UsageError(f"No collected tests from {names}")
        check_test_profiles(items)
