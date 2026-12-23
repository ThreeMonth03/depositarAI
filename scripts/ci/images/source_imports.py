"""Read source-level Python imports without loading application modules."""

import ast
from importlib.util import resolve_name
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


def module_context(relative):
    parts = Path(relative).with_suffix("").parts
    if parts[0] == "src":
        parts = parts[1:]
    if parts[-1] == "__init__":
        module = ".".join(parts[:-1])
        return module, module
    module = ".".join(parts)
    return module, module.rpartition(".")[0]


def from_import_module(node, package):
    """Resolve the absolute module named by an ``ast.ImportFrom``."""
    module = node.module or ""
    if node.level:
        return resolve_name("." * node.level + module, package)
    return module


def dependencies(tree, package):
    """Include deferred imports and members of relative ``from`` imports."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = from_import_module(node, package)
            found.add(module)
            found.update(module + "." + alias.name for alias in node.names)
    return found


def source_dependencies(path):
    _, package = module_context(path.relative_to(ROOT))
    return dependencies(ast.parse(path.read_text(encoding="utf-8")), package)
