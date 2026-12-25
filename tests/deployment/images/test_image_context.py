"""Exercise the context checks with the scan runner's dependency boundary."""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from depositarai.operations import image_recipes, recipe_hash
from depositarai.operations.documents import extractor
from depositarai.operations.shared.paths import repository_root
from scripts.ci.images.image_context import (
    check_api_context,
    check_product_context,
)

ROOT = repository_root()
DOCKER_FIXTURE = (
    Path(__file__).with_name("fixtures") / "context_inventory_docker.sh"
)


def stage_context(image: str, destination: Path) -> None:
    for relative in image_recipes.reviewed_recipes()[image]["inputs"]:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)


def run_bake_script(
    tmp_path: Path, *command: str, cwd: Path = ROOT, **variables: str
):
    tools = tmp_path / "bin"
    tools.mkdir()
    docker = tools / "docker"
    shutil.copyfile(DOCKER_FIXTURE, docker)
    docker.chmod(0o700)
    python = tools / "python3"
    python.write_text(
        "#!/bin/sh\n"
        f'PYTHONPATH=src exec {shlex.quote(sys.executable)} -s -S "$@"\n',
        encoding="utf-8",
    )
    python.chmod(0o700)
    result = subprocess.run(
        ["bash", *command],
        cwd=cwd,
        env={
            **os.environ,
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            **variables,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.mark.parametrize(
    "image", ("conversation-api", "reranker", "web", "web-nginx")
)
def test_context_scripts_without_site_packages(image: str, tmp_path: Path):
    fixture = tmp_path / "fixture"
    stage_context(image, fixture)
    output = run_bake_script(
        tmp_path,
        "scripts/ci/images/check-image-context.sh",
        image,
        str(tmp_path / "context"),
        CONTEXT_FIXTURE=str(fixture),
    )
    assert "context inventory matched:" in output


def test_scan_build_uses_its_own_tag_and_keeps_the_image_id(
    tmp_path: Path,
):
    image_id = "sha256:" + "a" * 64
    # The extractor client reads only files that the current user owns, and
    # root owns the checkout in hosted CI.
    checkout = tmp_path / "checkout"
    for folder in ("deploy/docker", "scripts", "src"):
        shutil.copytree(ROOT / folder, checkout / folder)
    run_bake_script(
        tmp_path,
        "scripts/ci/images/build-scan-image.sh",
        cwd=checkout,
        IMAGE_NAME="resource-extractor",
        IMAGE_ID=image_id,
        GITHUB_SHA="b" * 40,
    )
    assert (tmp_path / "image.id").read_text() == image_id + "\n"
    # The extractor client accepts only an image with these labels.
    overrides = (tmp_path / "bake-overrides").read_text().splitlines()
    labels = extractor.image_labels(extractor.source_identity(checkout))
    for name, value in labels.items():
        assert f"resource-extractor.labels.{name}={value}" in overrides


def test_scan_build_records_the_recipe_in_the_image(tmp_path: Path):
    run_bake_script(
        tmp_path,
        "scripts/ci/images/build-scan-image.sh",
        IMAGE_NAME="session-redis",
        IMAGE_ID="sha256:" + "a" * 64,
        IMAGE_RECIPE="c" * 64,
        GITHUB_SHA="b" * 40,
        GITHUB_REPOSITORY="owner/project",
    )
    overrides = (tmp_path / "bake-overrides").read_text().splitlines()
    label = f"session-redis.labels.{recipe_hash.LABEL}=" + "c" * 64
    assert label in overrides


@pytest.mark.parametrize(
    ("relative", "message"),
    (
        ("tests/fixture.py", "excluded files in API context"),
        (
            "src/depositarai/api/conversation/app.py",
            "API context missing imports",
        ),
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


def test_api_context_checks_bytes_and_symlinks(tmp_path: Path):
    stage_context("conversation-api", tmp_path)
    relative = "src/depositarai/api/conversation/app.py"
    target = tmp_path / relative
    target.write_text("# old build")
    with pytest.raises(SystemExit, match="context bytes differ"):
        check_api_context(tmp_path)

    target.unlink()
    target.symlink_to(ROOT / relative)
    with pytest.raises(SystemExit, match="context bytes differ"):
        check_api_context(tmp_path)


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
