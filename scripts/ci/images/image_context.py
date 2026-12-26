"""Verify product image context exports against committed inputs."""

import sys
from pathlib import Path

from depositarai.operations import image_recipes
from depositarai.operations.shared.paths import repository_root
from scripts.ci.images.source_imports import imported_files

ROOT = repository_root()
API_PROGRAM = "src/depositarai/api/conversation/app.py"
# The two checks of the models and their docstring-only package initializers.
API_SHARED_INPUTS = {
    "deploy/config/opensearch/dictionary/en/stopwords.txt",
    "src/depositarai/operations/__init__.py",
    "src/depositarai/operations/shared/__init__.py",
    "src/depositarai/operations/shared/check_models.py",
    "src/depositarai/operations/shared/runtime_probe.py",
}


def check_api_context(root: Path) -> None:
    """Validate the local export of BuildKit's context-inventory stage."""
    files = _inventory(root)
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
        relative
        for relative, path in files.items()
        if not set(Path(relative).parts).isdisjoint(forbidden_parts)
        or path.name.startswith("test_")
    } - API_SHARED_INPUTS
    if forbidden:
        raise SystemExit(f"excluded files in API context: {sorted(forbidden)}")
    context = files.keys()
    imports = imported_files(API_PROGRAM)
    if missing := imports - context:
        raise SystemExit(f"API context missing imports: {sorted(missing)}")
    expected = image_recipes.reviewed_recipes()["conversation-api"]["inputs"]
    _compare("API", files, expected)
    print(
        f"API context inventory matched: {len(context)} files, "
        f"{len(imports)} runtime imports"
    )


def _inventory(root: Path) -> dict[str, Path]:
    return {
        path.relative_to(root).as_posix(): path
        for path in root.rglob("*")
        if path.is_symlink() or not path.is_dir()
    }


def _compare(name: str, files: dict[str, Path], expected: set[str]) -> None:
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


def check_product_context(name: str, root: Path) -> None:
    """Compare a BuildKit context export with its committed inventory."""
    files = _inventory(root)
    expected = image_recipes.reviewed_recipes()[name]["inputs"]
    _compare(name, files, expected)
    print(f"{name} context inventory matched: {len(files)} files")


def main() -> None:
    name, root = sys.argv[1], Path(sys.argv[2])
    if name == "conversation-api":
        check_api_context(root)
    else:
        check_product_context(name, root)


if __name__ == "__main__":
    main()
