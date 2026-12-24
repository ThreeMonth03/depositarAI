"""Verify product image context exports against committed inputs."""

import sys
from pathlib import Path

from depositarai.operations import image_recipes
from depositarai.operations.shared.paths import repository_root
from scripts.ci.images.source_imports import (
    module_context,
    source_dependencies,
)

ROOT = repository_root()
# The two checks of the models and their docstring-only package initializers.
API_OPERATIONS = {
    "src/depositarai/operations/__init__.py",
    "src/depositarai/operations/shared/__init__.py",
    "src/depositarai/operations/shared/check_models.py",
    "src/depositarai/operations/shared/runtime_probe.py",
}


def api_import_files():
    """Walk local imports and include the initializers of their packages."""
    modules = {
        module_context(path.relative_to(ROOT))[0]: path
        for path in (ROOT / "src/depositarai").rglob("*.py")
    }
    pending = {"depositarai.api.conversation.app"}
    reached = set()
    while pending:
        name = pending.pop()
        reached.add(name)
        imports = source_dependencies(modules[name]) | {
            name.rpartition(".")[0]
        }
        pending.update((imports & modules.keys()) - reached)
    return {modules[name].relative_to(ROOT).as_posix() for name in reached}


def check_api_context(root: Path) -> None:
    """Validate the local export of BuildKit's context-inventory stage."""
    files = {
        path.relative_to(root)
        for path in root.rglob("*")
        if path.is_symlink() or not path.is_dir()
    }
    forbidden_parts = (
        "deploy",
        "operations",
        "tests",
        "eval",
        "evaluation",
        "website_backend",
        "quality",
        "__pycache__",
    )
    forbidden = {
        path.as_posix()
        for path in files
        if not set(path.parts).isdisjoint(forbidden_parts)
        or path.name.startswith("test_")
    } - API_OPERATIONS
    if forbidden:
        raise SystemExit(f"excluded files in API context: {sorted(forbidden)}")
    context = {path.as_posix() for path in files}
    imports = api_import_files()
    if missing := imports - context:
        raise SystemExit(f"API context missing imports: {sorted(missing)}")
    expected = image_recipes.reviewed_recipes()["conversation-api"]["inputs"]
    if context != expected:
        raise SystemExit(
            f"API context differs: missing={sorted(expected - context)}, "
            f"extra={sorted(context - expected)}"
        )
    print(
        f"API context inventory matched: {len(context)} files, "
        f"{len(imports)} runtime imports"
    )


def check_product_context(name: str, root: Path) -> None:
    """Compare a BuildKit context export with its committed inventory."""
    expected = image_recipes.reviewed_recipes()[name]["inputs"]
    files = {
        path.relative_to(root).as_posix(): path
        for path in root.rglob("*")
        if path.is_symlink() or not path.is_dir()
    }
    if files.keys() != expected:
        missing = sorted(expected - files.keys())
        extra = sorted(files.keys() - expected)
        raise SystemExit(f"{name} context differs: {missing=}, {extra=}")
    for relative, path in files.items():
        if (
            path.is_symlink()
            or path.read_bytes() != (ROOT / relative).read_bytes()
        ):
            raise SystemExit(f"{name} context bytes differ: {relative}")
    print(f"{name} context inventory matched: {len(files)} files")


def main() -> None:
    name, root = sys.argv[1], Path(sys.argv[2])
    if name == "conversation-api":
        check_api_context(root)
    else:
        check_product_context(name, root)


if __name__ == "__main__":
    main()
