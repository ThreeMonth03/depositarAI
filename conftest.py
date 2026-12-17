"""Assign test tiers before pytest applies its marker filter."""

import os

import pytest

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
    "tests/integration/documents/test_extractor.py",
    "tests/integration/public_entry/test_abuse_alerts.py",
    "tests/integration/public_entry/test_observability_pipeline.py",
    "tests/unit/deployment/test_container_scan.py",
    "tests/unit/deployment/test_container_scope.py",
    "tests/unit/deployment/test_python_lint_gate.py",
}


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
    parser.addoption(
        "--check-test-tiers",
        action="store_true",
        help="Require at least one collected test from each test module.",
    )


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
            names = ", ".join(str(path) for path in sorted(missing))
            raise pytest.UsageError(f"No collected tests from {names}")
