"""Exercise the context checks with the scan runner's dependency boundary."""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci.image_context import check_api_context, check_product_context
from search.operations import image_recipes
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

ROOT = repository_root()
DOCKER_FIXTURE = (
    Path(__file__).with_name("fixtures") / "context_inventory_docker.sh"
)


def stage_context(image: str, destination: Path) -> None:
    recipe = image_recipes.reviewed_recipes(
        {image: image_recipes.RECIPES[image]}
    )[image]
    for relative in recipe["inputs"]:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)


@pytest.mark.parametrize(
    "image", ("conversation-api", "reranker", "web", "web-nginx")
)
def test_context_scripts_without_site_packages(image: str, tmp_path: Path):
    fixture = tmp_path / "fixture"
    stage_context(image, fixture)
    tools = tmp_path / "bin"
    tools.mkdir()
    docker = tools / "docker"
    shutil.copyfile(DOCKER_FIXTURE, docker)
    docker.chmod(0o700)
    python = tools / "python3"
    python.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -E -s -S "$@"\n',
        encoding="utf-8",
    )
    python.chmod(0o700)

    recipe = image_recipes.BUILD_RECIPES[image]
    env = {
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "CONTEXT_FIXTURE": str(fixture),
        "RUNNER_TEMP": str(tmp_path),
        "IMAGE_NAME": image,
        "IMAGE_PLATFORM": image_recipes.PLATFORM,
        "DOCKERFILE": recipe.dockerfile,
        "BUILD_CONTEXT": recipe.context,
    }
    command = (
        [
            "bash",
            "scripts/ci/check-api-context.sh",
            str(tmp_path / "api-context"),
        ]
        if image == "conversation-api"
        else ["bash", "scripts/ci/check-scan-context.sh"]
    )
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "context inventory matched:" in result.stdout


@pytest.mark.parametrize(
    ("relative", "message"),
    (
        ("tests/fixture.py", "excluded files in API context"),
        ("search/api/conversation/app.py", "API context missing imports"),
        ("unexpected.txt", "API context differs"),
    ),
)
def test_api_context_rejects_drift(
    tmp_path: Path, relative: str, message: str
):
    stage_context("conversation-api", tmp_path)
    target = tmp_path / relative
    if target.is_file():
        target.unlink()
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()

    with pytest.raises(SystemExit, match=message):
        check_api_context(tmp_path)


def test_api_context_matches(tmp_path: Path, capsys):
    stage_context("conversation-api", tmp_path)
    check_api_context(tmp_path)
    assert "API context inventory matched:" in capsys.readouterr().out


def test_product_context_checks_bytes_and_paths(tmp_path: Path, capsys):
    stage_context("web-nginx", tmp_path)
    check_product_context("web-nginx", tmp_path)
    assert "web-nginx context inventory matched:" in capsys.readouterr().out

    asset = tmp_path / "web/package.json"
    asset.write_text("unexpected bytes", encoding="utf-8")
    with pytest.raises(SystemExit, match="web-nginx context bytes differ"):
        check_product_context("web-nginx", tmp_path)

    asset.unlink()
    with pytest.raises(SystemExit, match="web-nginx context differs"):
        check_product_context("web-nginx", tmp_path)
