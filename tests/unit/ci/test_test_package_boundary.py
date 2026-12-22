"""Keep checkout scripts and product source independent of the test package."""

import ast
import re
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

ROOT = repository_root()
SCOPE = ("scripts", ".github", "deploy", "Makefile", "search")
# Dotted references include unittest targets, shell snippets, and executable
# configuration. Match the top-level package even within a quoted command.
TEST_MODULE = re.compile(
    r"(?<![\w./-])(?:-m[ \t]*)?(tests(?:\.[^\W\d]\w*)+)(?![\w./-])"
)
BARE_MODULE = re.compile(
    r"""(?:\bfrom\s+|\bimport\s+(?:[^;#\n]+?,\s*)?|(?<!\w)-m\s*)"""
    r"""(tests)(?=[\s,;'"\]]|$)"""
    r"""|\b(?:__import__|import_module|run_module)\s*\(\s*['"](tests)['"]"""
)

# Each tuple permits one reference to that module in that file.
EXCEPTIONS = {
    # Explicit unittest targets for Make's checkout checks.
    "Makefile": (
        "tests.unit.ci.test_programs_in_strings",
        "tests.unit.ci.test_tool_policy",
        "tests.unit.ci.test_dependency_versions",
        "tests.unit.deployment.test_python_lint_gate",
        "tests.unit.ci.test_python_gates",
        "tests.unit.ci.test_shellcheck_changed",
        "tests.unit.ci.test_dockerfile_style",
        "tests.unit.ci.test_yaml_lint",
        "tests.unit.ci.test_lua_lint",
        "tests.unit.deployment.test_contribution",
        "tests.unit.deployment.k3s.test_affinity",
        "tests.unit.deployment.k3s.test_preflight",
        "tests.unit.deployment.k3s.test_chart",
        "tests.unit.deployment.k3s.test_visibility",
        "tests.unit.deployment.k3s.test_runbook",
        "tests.unit.deployment.k3s.test_refresh_budget",
        "tests.unit.deployment.k3s.test_capacity",
        "tests.unit.deployment.k3s.test_release",
        "tests.unit.deployment.k3s.test_scratch_cleanup",
        "tests.unit.deployment.observability.test_chart",
        "tests.unit.deployment.test_container_scan",
        "tests.unit.deployment.test_container_scope",
        "tests.unit.deployment.test_chart_scan",
        "tests.unit.deployment.test_dockerfile_policy",
    ),
    # Documented manual checks for the observability chart.
    "deploy/charts/observability/README.md": (
        "tests.integration.public_entry.test_abuse_alerts",
        "tests.integration.public_entry.test_observability_pipeline",
    ),
    # Explicit unittest targets for the observability fixture CI check.
    "scripts/ci/observability-fixtures.sh": (
        "tests.integration.public_entry.test_abuse_alerts",
        "tests.integration.public_entry.test_image_filesystem_alerts",
        "tests.integration.public_entry.test_product_health_alerts",
        "tests.integration.public_entry.test_observability_pipeline",
    ),
    # The developer command is an entry point for the overview test replay.
    "scripts/ci/overview_replay.py": ("tests.support.overview_replay",),
    # The inventory unittest runs before selecting the image scan matrix.
    "scripts/ci/select-scan-images.sh": (
        "tests.unit.deployment.test_container_scan",
        "tests.unit.deployment.test_container_scope",
        "tests.unit.deployment.test_chart_scan",
    ),
    # Pins used solely to pull fixture images for the website CI test suites.
    "scripts/ci/web_images.py": ("tests.support.public_entry_images",),
    # The API test runner explicitly mounts and runs the catalog staging test.
    "scripts/test-search-api.sh": (
        "tests.unit.catalog.test_existing_service",
    ),
}


def package_references(path: Path, source: str) -> Counter[str]:
    references = Counter(TEST_MODULE.findall(source))
    references.update("tests" for _ in BARE_MODULE.finditer(source))
    if path.suffix in {".py", ".pyi", ".pyw"} and "tests" in source:
        # Track imports with continuations or mixed import lists as well.
        tree = ast.parse(source, filename=str(path))
        imports = sum(
            node.level == 0 and node.module == "tests"
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ) + sum(
            alias.name == "tests"
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        )
        if imports:
            references["tests"] = max(imports, references["tests"])
    return references


def checkout_references() -> Counter[tuple[str, str]]:
    result = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *SCOPE], cwd=ROOT, timeout=10
    )
    references: Counter[tuple[str, str]] = Counter()
    for relative in filter(None, result.decode().split("\0")):
        path = ROOT / relative
        if path.is_symlink() or not path.is_file():
            continue
        source = path.read_bytes()
        if b"\0" not in source and b"tests" in source:
            references.update(
                {
                    (relative, name): count
                    for name, count in package_references(
                        path, source.decode("utf-8", errors="surrogateescape")
                    ).items()
                }
            )
    return references


def test_checkout_test_package_references_are_allowlisted():
    expected = Counter(
        (path, module)
        for path, modules in EXCEPTIONS.items()
        for module in modules
    )
    actual = checkout_references()
    assert not (added := actual - expected), (
        f"New test package references: {added}"
    )
    assert not (removed := expected - actual), (
        f"Remove stale exceptions: {removed}"
    )


@pytest.mark.parametrize(
    ("path", "source", "module"),
    (
        ("tool.py", "from tests.unit import helper", "tests.unit"),
        ("tool.py", "import os, \\\n    tests", "tests"),
        (
            "tool.py",
            'importlib.import_module("tests.helpers")',
            "tests.helpers",
        ),
        ("tool.sh", "python3 -c 'from tests import helper'", "tests"),
        ("tool.sh", "python3 -mtests.helpers", "tests.helpers"),
        (
            "action.yml",
            "run: python3 -m unittest 'tests.helpers'",
            "tests.helpers",
        ),
    ),
)
def test_reference_detection(path: str, source: str, module: str):
    assert package_references(Path(path), source) == Counter({module: 1})
