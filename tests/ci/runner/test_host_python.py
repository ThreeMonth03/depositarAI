"""Check the programs that start with the host's Python."""

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.images.source_imports import dependencies

ROOT = repository_root()
ENTRY_POINTS = ("ci_image_dev", "ci_image_graph", "ci_image", "ci_image_run")
PACKAGES = {*sys.stdlib_module_names, "depositarai", "scripts"}
NEWER_IMPORTS = {
    "asyncio.TaskGroup",
    "asyncio.timeout",
    "datetime.UTC",
    "enum.StrEnum",
    "sys.stdlib_module_names",
    "tomllib",
    "typing.NotRequired",
}


def checkout_sources(name):
    path = Path(*name.split("."))
    for directory in reversed(path.parents):
        yield directory / "__init__.py"
    yield path / "__init__.py"
    yield path.with_suffix(".py")


def test_ci_image_host_imports_support_python39():
    # docs/development/BUILD.md#how-ci-chooses sets the host floor.
    pending = [Path(f"scripts/ci/runner/{entry}.py") for entry in ENTRY_POINTS]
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
        for name in sorted(dependencies(tree, package)):
            assert not any(
                name == newer or name.startswith(newer + ".")
                for newer in NEWER_IMPORTS
            ), f"{source} imports {name}, which requires Python newer than 3.9"
            assert name.partition(".")[0] in PACKAGES, f"{source}: {name}"
            pending.extend(checkout_sources(name))
            pending.extend(checkout_sources(f"scripts.ci.{name}"))


def test_the_key_of_the_ci_image_needs_no_prepared_environment():
    # GitHub computes it first, with only the checkout and its own Python.
    done = subprocess.run(
        ["/bin/bash", "scripts/ci/runner/ci-image.sh", "keys"],
        cwd=ROOT,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
        capture_output=True,
        text=True,
    )
    assert re.fullmatch(r"image_key=[0-9a-f]{64}\n", done.stdout)


LAUNCHER = "scripts/depositarai.py"


def host_programs():
    """List what the units, the release, make and the operator pages start."""
    scripts = ROOT.glob("scripts/operations/*.py")
    programs = {str(path.relative_to(ROOT)) for path in scripts}
    for pattern in (
        "deploy/**/*.service*",
        "scripts/operations/*.sh",
        "scripts/ci/runner/ci-image.sh",
        "docs/guide/operations/*.md",
        "docs/development/OUR_SITE.md",
    ):
        for source in ROOT.glob(pattern):
            text = source.read_text(encoding="utf-8")
            programs.update(
                re.findall(r"-m ((?:depositarai|scripts)(?:\.\w+)+)", text),
                re.findall(r"(?:deploy|scripts)/[\w/-]+\.py", text),
                re.findall(LAUNCHER + " [a-z][a-z0-9-]+", text),
            )
    programs.add(f"{LAUNCHER} request")
    # The launcher needs a command. The others have packages: shared-searches
    # environment of its own, agents the tools of the install page, the test
    # of the models the Pod of the search API, and the comparisons of models
    # the environment of the tests.
    others = {LAUNCHER, f"{LAUNCHER} agents", f"{LAUNCHER} shared-searches"}
    others.add("depositarai.operations.shared.check_models")
    for name in ("model_swap", "planner_trials", "vectors"):
        others.add(f"depositarai.operations.evaluation.{name}")
    return sorted(programs - others)


@pytest.mark.parametrize("program", host_programs())
def test_host_program_starts_without_installed_packages(program, tmp_path):
    name, *command = program.split()
    arguments = ["-c", f"import {name}"]
    if command == ["request"]:
        # The front machine's Python 3.9 only runs the stdin path.
        arguments = [
            "-c",
            "import sys;"
            " from depositarai.operations.deployment import request;"
            " assert 'depositarai.operations.deployment.site'"
            " not in sys.modules;"
            " sys.argv = ['request', 'a'*12]; assert request.main() == 2",
        ]
    elif command:
        arguments = [ROOT / name, *command, "--help"]
    elif name.endswith(".py"):
        load = "import runpy, sys; runpy.run_path(sys.argv[1])"
        arguments = ["-c", load, ROOT / name]
    # Units and the release start these files without our package.
    alone = name.startswith(("deploy/", "scripts/operations/"))
    result = subprocess.run(
        [sys.executable, "-S", "-B", *arguments],
        cwd=tmp_path,
        input="",
        env={} if alone else {"PYTHONPATH": f"{ROOT / 'src'}:{ROOT}"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
