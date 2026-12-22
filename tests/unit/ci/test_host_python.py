"""Guard the CI image launchers that run outside the pinned image."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
ROOT = repository_root()
ENTRY_POINTS = ("ci_image_dev", "ci_image_graph", "ci_image")
NEWER_IMPORTS = {
    "asyncio.TaskGroup",
    "asyncio.timeout",
    "datetime.UTC",
    "enum.StrEnum",
    "sys.stdlib_module_names",
    "tomllib",
    "typing.NotRequired",
}


def imports(tree, package):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = "." * node.level + (node.module or "")
            module = resolve_name(target, package)
            yield module
            yield from (f"{module}.{alias.name}" for alias in node.names)


def checkout_sources(name):
    path = Path(*name.split("."))
    for directory in reversed(path.parents):
        yield directory / "__init__.py"
    yield path / "__init__.py"
    yield path.with_suffix(".py")


def test_ci_image_host_imports_support_python39():
    # docs/guide/build-style.md#local-and-hosted-ci sets the host floor.
    pending = [Path(f"scripts/ci/{entry}.py") for entry in ENTRY_POINTS]
    seen = set()
    while pending:
        source = pending.pop()
        if source in seen or not (ROOT / source).is_file():
            continue
        seen.add(source)
        tree = ast.parse(
            (ROOT / source).read_text(encoding="utf-8"),
            filename=str(source),
            feature_version=(3, 9),
        )
        package = ".".join(source.parent.parts)
        for name in imports(tree, package):
            assert not any(
                name == newer or name.startswith(newer + ".")
                for newer in NEWER_IMPORTS
            ), f"{source} imports {name}, which requires Python newer than 3.9"
            pending.extend(checkout_sources(name))
            pending.extend(checkout_sources(f"scripts.ci.{name}"))
