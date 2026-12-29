"""Keep checkout scripts and product source independent of the test package."""

import ast
import re
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
SCOPE = ("scripts", ".github", "deploy", "Makefile", "src")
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
    # The extractor test runs with unittest beside its image build.
    "scripts/ci/jobs.toml": (
        "tests.integration.documents.test_extractor",
        "tests.integration.documents.test_extractor_service",
    ),
    # These tests run with unittest inside the built API image.
    "scripts/ci/images/check-api-image.sh": (
        "tests.deployment.edge_tls.test_runtime_tls_defaults",
        "tests.deployment.images.test_api_start",
    ),
    # The browser lane starts both fixture applications through Uvicorn.
    "scripts/ci/web/web-browser.sh": (
        "tests.support.web_fixture",
        "tests.support.web_fixture",
    ),
    # The new page reads a search that a session saved before the update.
    "scripts/ci/web/web-static.sh": (
        "tests.website_backend.shared_sessions.fixtures",
    ),
    # Pins used solely to pull fixture images for the website CI test suites.
    "scripts/ci/web/web_images.py": ("tests.support.public_entry_images",),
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
