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
    # Explicit unittest targets for the CI checks.
    "scripts/ci/jobs.toml": (
        "tests.ci.test_programs_in_strings",
        "tests.ci.test_contribution",
        "tests.ci.test_contribution",
        "tests.deployment.observability.test_chart",
    ),
    "scripts/ci/lint.sh": (
        "tests.ci.test_tool_policy",
        "tests.ci.test_dependency_versions",
        "tests.ci.test_python_lint_gate",
        "tests.ci.test_python_gates",
        "tests.ci.test_shellcheck_changed",
        "tests.ci.test_dockerfile_style",
        "tests.ci.test_yaml_lint",
        "tests.ci.test_lint_coverage",
        "tests.ci.test_lua_lint",
    ),
    "scripts/ci/k3s-fixtures.sh": (
        "tests.deployment.k3s.test_affinity",
        "tests.deployment.k3s.test_preflight",
        "tests.deployment.k3s.test_chart",
        "tests.deployment.k3s.test_visibility",
        "tests.deployment.k3s.test_runbook",
        "tests.deployment.k3s.test_refresh_budget",
        "tests.deployment.k3s.test_capacity",
        "tests.deployment.k3s.test_release",
        "tests.deployment.k3s.test_scratch_cleanup",
    ),
    "scripts/ci/image-policy.sh": (
        "tests.ci.test_container_scan",
        "tests.ci.test_container_scope",
        "tests.ci.test_chart_scan",
        "tests.deployment.images.test_dockerfile_policy",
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
    # The inventory unittest runs before selecting the image scan matrix.
    "scripts/ci/select-scan-images.sh": (
        "tests.ci.test_container_scan",
        "tests.ci.test_container_scope",
        "tests.ci.test_chart_scan",
    ),
    # The API verification runner bind-mounts this TLS unittest into the image.
    "scripts/ci/verify-api-images.sh": (
        "tests.deployment.edge_tls.test_runtime_tls_defaults",
    ),
    # The browser lane starts both fixture applications through Uvicorn.
    "scripts/ci/web-browser.sh": (
        "tests.support.web_fixture",
        "tests.support.web_fixture",
    ),
    # Pins used solely to pull fixture images for the website CI test suites.
    "scripts/ci/web_images.py": ("tests.support.public_entry_images",),
    # The website runner explicitly invokes the in-image session checks.
    "scripts/ci/web-sessions.sh": (
        "tests.website_backend.test_shared_sessions",
        "tests.website_backend.test_shared_sessions.SharedSessionsTests.test_write_restart_checkpoint",
        "tests.website_backend.test_shared_sessions.SharedSessionsTests.test_read_restart_checkpoint",
    ),
    # The API test runner explicitly mounts and runs the catalog staging test.
    "scripts/test-search-api.sh": ("tests.catalog.test_existing_service",),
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
