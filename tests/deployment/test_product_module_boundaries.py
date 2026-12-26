"""Check what shared code and host tools import."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path

import tomllib

from scripts.ci.images.source_imports import (
    dependencies,
    imported_files,
    module_context,
    source_dependencies,
)

ROOT = next(
    parent
    for parent in Path(__file__).resolve().parents
    if (parent / "src/depositarai").is_dir() and (parent / "deploy").is_dir()
)
NEUTRAL_SOURCES = (
    "src/depositarai/transport/__init__.py",
    "src/depositarai/transport/http.py",
    "src/depositarai/limits.py",
    "src/depositarai/serialization.py",
    "src/depositarai/private_files.py",
    "src/depositarai/secrets.py",
    "src/depositarai/model_policy.py",
    "src/depositarai/api/shared/admission.py",
)
NEUTRAL_MODULES = {
    "depositarai.transport",
    "depositarai.transport.http",
    "depositarai.limits",
    "depositarai.serialization",
    "depositarai.private_files",
    "depositarai.secrets",
    "depositarai.model_policy",
    "depositarai.api.shared.admission",
}
NEUTRAL_PARENTS = {"depositarai", "depositarai.api", "depositarai.api.shared"}
# Review a new name here. The host's Python 3.9 needs to have the module, which
# basedpyright no longer knows, and shared code starts no process.
STANDARD_MODULES = {
    "__future__",
    "asyncio",
    "collections",
    "contextlib",
    "contextvars",
    "dataclasses",
    "functools",
    "http",
    "ipaddress",
    "json",
    "math",
    "os",
    "pathlib",
    "re",
    "socket",
    "ssl",
    "stat",
    "time",
    "typing",
    "urllib",
}


def host_sources():
    """Follow the host contract through packages and deferred imports."""
    config = tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    contract = next(
        item
        for item in config["tool"]["importlinter"]["contracts"]
        if item["id"] == "host-python"
    )
    programs = list(NEUTRAL_SOURCES)
    for name in contract["source_modules"]:
        path = Path(*name.split("."))
        if path.parts[0] == "depositarai":
            path = Path("src") / path
        if (ROOT / path).is_dir():
            programs.extend(
                source.relative_to(ROOT)
                for source in (ROOT / path).rglob("*.py")
            )
        else:
            programs.append(path.with_suffix(".py"))
    return imported_files(*programs)


def evaluated_unions(path):
    """List the type unions that Python 3.9 must evaluate."""
    tree = ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))
    # A type alias such as Callable[[str | None], bytes] is an expression
    # even with postponed annotations. A local variable annotation never runs.
    hints = [
        node.value
        for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and isinstance(node.value, ast.Subscript)
    ]
    _, package = module_context(path.relative_to(ROOT))
    if "__future__.annotations" not in dependencies(tree, package):
        for node in ast.walk(tree):
            if isinstance(node, ast.arg):
                hints.append(node.annotation)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                hints.append(node.returns)
            elif isinstance(node, (ast.Module, ast.ClassDef)):
                hints.extend(
                    field.annotation
                    for field in node.body
                    if isinstance(field, ast.AnnAssign)
                )
    return [
        ast.unparse(hint)
        for hint in hints
        if hint and any(isinstance(n, ast.BitOr) for n in ast.walk(hint))
    ]


class ProductModuleBoundaryTests(unittest.TestCase):
    def test_import_parser_resolves_package_and_module_contexts(self):
        for relative, expected in (
            (
                "src/depositarai/transport/__init__.py",
                ("depositarai.transport", "depositarai.transport"),
            ),
            (
                "src/depositarai/transport/http.py",
                ("depositarai.transport.http", "depositarai.transport"),
            ),
            (
                "src/depositarai/api/shared/readiness.py",
                ("depositarai.api.shared.readiness", "depositarai.api.shared"),
            ),
        ):
            with self.subTest(path=relative):
                self.assertEqual(expected, module_context(relative))

    def test_import_parser_catches_all_import_forms(self):
        package = "depositarai.api.shared"
        for source, expected in (
            ("import depositarai.trace.store as s", "depositarai.trace.store"),
            ("from depositarai import trace as t", "depositarai.trace"),
            ("from . import peers", package + ".peers"),
            ("from ..engine import Slots as S", "depositarai.api.engine"),
            (
                "def later():\n    from ...trace import store",
                "depositarai.trace.store",
            ),
        ):
            with self.subTest(source=source):
                self.assertIn(
                    expected, dependencies(ast.parse(source), package)
                )

    def test_neutral_sources_import_only_reviewed_modules(self):
        for relative in NEUTRAL_SOURCES:
            with self.subTest(source=relative):
                unexpected = [
                    name
                    for name in source_dependencies(ROOT / relative)
                    if name.partition(".")[0] not in STANDARD_MODULES
                    and name not in NEUTRAL_PARENTS
                    and not (name + ".").startswith(
                        tuple(module + "." for module in NEUTRAL_MODULES)
                    )
                ]
                self.assertEqual([], unexpected)

    def test_host_commands_start_with_the_python_of_the_host(self):
        for relative in sorted(host_sources()):
            with self.subTest(source=relative):
                self.assertEqual([], evaluated_unions(ROOT / relative))

    def test_neutral_imports_need_no_site_packages_or_application_modules(
        self,
    ):
        # A fresh interpreter for each primitive catches transitive imports and
        # package initializer side effects, without installed model/framework
        # IO.
        script = Path(__file__).with_name("fixtures") / "neutral_imports.py"
        for module in sorted(NEUTRAL_MODULES):
            with self.subTest(module=module):
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-S",
                        "-B",
                        str(script),
                        str(ROOT),
                        module,
                    ],
                    cwd=ROOT,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual("", completed.stderr)
                result = json.loads(completed.stdout)
                self.assertIn(module, result["loaded"])
                self.assertEqual([], result["foreign"])
                self.assertLessEqual(
                    set(result["loaded"]), NEUTRAL_MODULES | NEUTRAL_PARENTS
                )


class HostToolBoundaryTests(unittest.TestCase):
    def test_model_and_metadata_tools_do_not_load_api_modules(self):
        for module in (
            "depositarai.operations.models.preparation",
            "depositarai.operations.metadata_sync.sync",
        ):
            with self.subTest(module=module):
                script = (
                    "import importlib, sys\n"
                    f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
                    f"importlib.import_module({module!r})\n"
                    "loaded = sorted(name for name in sys.modules "
                    "if (name + '.').startswith('depositarai.api.'))\n"
                    "assert not loaded, loaded\n"
                )
                completed = subprocess.run(
                    [sys.executable, "-I", "-S", "-B", "-c", script],
                    cwd=ROOT,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual("", completed.stdout)
                self.assertEqual("", completed.stderr)


if __name__ == "__main__":
    unittest.main()
