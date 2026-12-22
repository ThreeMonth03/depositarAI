"""Check product image imports against their admitted checkout files."""

import json
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

from search.operations import dockerfile, image_recipes
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

ROOT = repository_root()
PYTHON_IMAGES = ("conversation-api", "web", "reranker")


def _entry_module(recipe_path: str) -> str:
    source = (ROOT / recipe_path).read_text(encoding="utf-8")
    (arguments,) = (
        json.loads(line.arguments)
        for line in dockerfile.instructions(source)
        if line.command in {"CMD", "ENTRYPOINT"}
    )
    module, *args = arguments[arguments.index("-m") + 1 :]
    if module == "uvicorn":
        return args[0].partition(":")[0]
    return module


def _stage_image(image: str, staged: Path) -> str:
    recipes = image_recipes.reviewed_recipes(
        {image: image_recipes.RECIPES[image]}
    )
    recipe = recipes[image]
    # The runtime layers copy search/; other inputs are used at build time.
    for relative in recipe["inputs"]:
        if relative.startswith("search/"):
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
    return _entry_module(recipe["dockerfile"])


def _module_name(path: Path) -> str:
    parts = path.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _import_image(
    staged: Path, entry: str
) -> subprocess.CompletedProcess[str]:
    modules = {
        _module_name(path.relative_to(staged))
        for path in (staged / "search").rglob("*.py")
    }
    # Skip site startup so editable installs cannot add checkout import hooks.
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            "import sys\n"
            "from importlib import import_module\n"
            "sys.path[:] = [sys.argv[1], *sys.path, *sys.argv[2:4]]\n"
            "for name in sys.argv[4:]:\n"
            "    import_module(name)\n",
            str(staged),
            sysconfig.get_path("purelib"),
            sysconfig.get_path("platlib"),
            entry,
            *sorted(modules - {entry}),
        ],
        cwd=staged,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


@pytest.mark.parametrize("image", PYTHON_IMAGES)
def test_image_imports(image: str, tmp_path: Path):
    entry = _stage_image(image, tmp_path)
    result = _import_image(tmp_path, entry)
    assert result.returncode == 0, f"{image} import failed\n{result.stderr}"


def test_web_import_reports_missing_module(tmp_path: Path):
    entry = _stage_image("web", tmp_path)
    (tmp_path / "search/api/conversation/planner_models.py").unlink()

    result = _import_image(tmp_path, entry)
    assert result.returncode != 0
    assert (
        "ModuleNotFoundError: No module named "
        "'search.api.conversation.planner_models'" in result.stderr
    ), result.stderr
