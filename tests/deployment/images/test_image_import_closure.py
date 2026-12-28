"""Check product image imports against their admitted checkout files."""

import ast
import json
import shutil
import subprocess
import sys
import sysconfig
from functools import cache
from pathlib import Path

import pytest
import yaml

from depositarai.operations import dockerfile, image_recipes
from depositarai.operations.shared.paths import repository_root
from scripts.ci.images import image_python_lock, runtime_imports
from scripts.ci.images.source_imports import dependencies, module_context

ROOT = repository_root()
# The website never calls the functions that import these modules.
UNUSED_IMPORTS = {
    "web": {
        ("src/depositarai/catalog/spatial.py", "depositarai.catalog.regions"),
    }
}
# Nothing in the image imports these modules. The API gets them with a whole
# package. The installer starts check_model_service, a developer show_flow.
UNUSED_MODULES = {
    "conversation-api": {
        "depositarai.api.check_model_service",
        "depositarai.api.conversation.show_flow",
        "depositarai.catalog.export",
        "depositarai.pinned_directories",
        "depositarai.private_io",
        "depositarai.reranker.server",
    },
}


def _shipped_files() -> dict[str, list[str]]:
    """List the repository files in every image that ships Python."""
    images = {}
    for name, recipe in image_recipes.reviewed_recipes().items():
        # Skills are downloads. Only the visitor runs them.
        shipped = [
            path
            for path in recipe["inputs"]
            if not path.startswith(("scripts/", "dependencies/", "skills/"))
        ]
        if any(path.endswith(".py") for path in shipped):
            images[name] = shipped
    return images


PYTHON_IMAGES = _shipped_files()
FLOW_FILE = "src/depositarai/flow.yaml"


def _modules_of_the_flow() -> set[str]:
    """Name the modules that the API loads because of the flow file."""
    flows = yaml.safe_load((ROOT / FLOW_FILE).read_text(encoding="utf-8"))
    return {
        step["class"].rpartition(".")[0]
        for steps in flows.values()
        for step in steps
        if "class" in step
    }


def test_the_web_image_gets_every_source_of_the_page():
    # A missing source stops the build, which only runs in hosted CI.
    unused = {
        "web/src/generated/public-schema.json",
    }
    sources = {
        path
        for path in image_recipes.tracked_files()
        if path.startswith("web/src/")
    }
    shipped = set(image_recipes.reviewed_recipes()["web-nginx"]["inputs"])
    assert sources - shipped == unused


def _entry_module(image: str) -> str:
    target = image_recipes.images()[image]
    path = ROOT / target["context"] / target["dockerfile"]
    source = path.read_text(encoding="utf-8")
    commands = [
        json.loads(line.arguments)
        for line in dockerfile.instructions(source)
        if line.command in {"CMD", "ENTRYPOINT"}
    ]
    if not commands:
        # OpenSearch keeps its base command and ships one health check.
        (script,) = (p for p in PYTHON_IMAGES[image] if p.endswith(".py"))
        return module_context(script)[0]
    (arguments,) = commands
    module, *args = arguments[arguments.index("-m") + 1 :]
    if module == "uvicorn":
        return args[0].partition(":")[0]
    return module


def _stage_image(image: str, staged: Path) -> str:
    for relative in PYTHON_IMAGES[image]:
        target = staged / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    return _entry_module(image)


@cache
def _imports(source: bytes, package: str) -> frozenset[str]:
    # An edited entry point has different bytes. Relative imports also
    # depend on the package, even when two images ship identical files.
    return frozenset(dependencies(ast.parse(source), package))


def teardown_module():
    _imports.cache_clear()


def _absent_imports(staged: Path) -> set[tuple[str, str]]:
    """Pair each file with the repository modules that its image lacks.

    Deferred imports count because importing a module does not run them.
    """
    files = [path.relative_to(staged) for path in staged.rglob("*.py")]
    absent = {
        module_context(path)[0]
        for path in image_recipes.tracked_files()
        if path.endswith(".py")
    } - {module_context(path)[0] for path in files}
    return {
        (path.as_posix(), module)
        for path in files
        for module in absent
        & _imports((staged / path).read_bytes(), module_context(path)[1])
    }


def _import_image(
    staged: Path, entry: str
) -> subprocess.CompletedProcess[str]:
    modules = {
        module_context(path.relative_to(staged))[0]
        for path in staged.rglob("*.py")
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
            "sys.path[:] = [*sys.argv[1:3], *sys.path, *sys.argv[3:5]]\n"
            "for name in sys.argv[5:]:\n"
            "    import_module(name)\n",
            str(staged / "src"),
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
        timeout=60,
        check=False,
    )


def test_the_import_and_lock_checks_cover_the_same_images():
    assert PYTHON_IMAGES.keys() == image_python_lock.BUILD_PROFILES


@pytest.mark.parametrize("image", PYTHON_IMAGES)
def test_image_imports(image: str, tmp_path: Path):
    entry = _stage_image(image, tmp_path)
    result = _import_image(tmp_path, entry)
    assert result.returncode == 0, f"{image} import failed\n{result.stderr}"


@pytest.mark.parametrize("image", PYTHON_IMAGES)
def test_image_ships_every_module_its_source_imports(
    image: str, tmp_path: Path
):
    _stage_image(image, tmp_path)
    assert _absent_imports(tmp_path) == UNUSED_IMPORTS.get(image, set())


@pytest.mark.parametrize("image", PYTHON_IMAGES)
def test_image_ships_no_module_that_nothing_imports(image: str):
    """Code of the operators or of another image would stand out here.

    A package counts as used only if one of its modules is shipped.
    """
    role = {"conversation-api": "conversation"}.get(image, image)
    used = {_entry_module(image), *runtime_imports.ROLES.get(role, ())}
    shipped = set()
    for path in PYTHON_IMAGES[image]:
        if path.endswith(".py"):
            module, package = module_context(path)
            used |= _imports((ROOT / path).read_bytes(), package)
            used.add(module.rpartition(".")[0])
            shipped.add(module)
        elif path == FLOW_FILE:
            used |= _modules_of_the_flow()
    assert shipped - used == UNUSED_MODULES.get(image, set())


@pytest.mark.parametrize("image", PYTHON_IMAGES)
@pytest.mark.parametrize(
    "statement",
    (
        "import depositarai.catalog.bundle_reader",
        "from depositarai.catalog import bundle_reader",
        "from depositarai.catalog.bundle_reader import read",
    ),
)
def test_deferred_import_of_an_absent_module_is_reported(
    image: str, statement: str, tmp_path: Path, monkeypatch
):
    module = _stage_image(image, tmp_path)
    (entry,) = (
        path
        for path in PYTHON_IMAGES[image]
        if path.endswith(".py") and module_context(path)[0] == module
    )
    with (tmp_path / entry).open("a", encoding="utf-8") as source:
        source.write(f"\n\ndef deferred():\n    {statement}\n")
    tracked = image_recipes.tracked_files()
    monkeypatch.setattr(
        image_recipes,
        "tracked_files",
        lambda: [*tracked, "src/depositarai/catalog/bundle_reader.py"],
    )
    assert (entry, "depositarai.catalog.bundle_reader") in _absent_imports(
        tmp_path
    )


SITE_FILE = "src/depositarai/site.json"


def test_every_image_that_reads_the_site_file_has_it():
    readers = {
        image
        for image, files in PYTHON_IMAGES.items()
        if "src/depositarai/site.py" in files
    }
    assert readers == {"conversation-api", "reranker", "web"}
    assert all(SITE_FILE in PYTHON_IMAGES[image] for image in readers)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "No such file or directory"),
        ("{", "SiteError: site file: "),
        ("{}", "SiteError: site file: "),
    ],
)
def test_an_image_without_a_good_site_file_does_not_start(
    content: str | None, message: str, tmp_path: Path
):
    entry = _stage_image("conversation-api", tmp_path)
    if content is None:
        (tmp_path / SITE_FILE).unlink()
    else:
        (tmp_path / SITE_FILE).write_text(content)
    result = _import_image(tmp_path, entry)
    assert result.returncode != 0
    assert message in result.stderr
    assert "site.json" in result.stderr or content


def test_web_import_reports_missing_module(tmp_path: Path):
    entry = _stage_image("web", tmp_path)
    (tmp_path / "src/depositarai/api/conversation/wire/turn_plan.py").unlink()

    result = _import_image(tmp_path, entry)
    assert result.returncode != 0
    assert (
        "ModuleNotFoundError: No module named "
        "'depositarai.api.conversation.wire.turn_plan'" in result.stderr
    ), result.stderr
