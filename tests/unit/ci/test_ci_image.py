"""Test the CI image inputs and command line without a Docker daemon."""

import os
import stat
import subprocess
from pathlib import Path

import pytest

from scripts.ci import ci_image

pytestmark = pytest.mark.unit


def put(root: Path, relative: Path, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def image_inputs(root: Path) -> tuple[Path, ...]:
    inputs = (
        ci_image.DOCKERFILE,
        ci_image.DOCKERIGNORE,
        ci_image.TOOLS,
        Path("scripts/ci/install-a.sh"),
        Path("scripts/ci/install-z.sh"),
    )
    for path in inputs:
        put(root, path, path.as_posix())
    return inputs


def test_tag_includes_paths_and_tool_inputs(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    inputs = image_inputs(first)
    for path in reversed(inputs):
        put(second, path, path.as_posix())
    original = ci_image.tag(first)
    assert original == ci_image.tag(second)
    assert original.removeprefix("depositarai-ci:").isalnum()
    assert len(original.removeprefix("depositarai-ci:")) == 64
    for path in inputs:
        put(first, path, "changed")
        assert ci_image.tag(first) != original
        put(first, path, path.as_posix())
    (first / inputs[-1]).rename(first / "scripts/ci/install-b.sh")
    assert ci_image.tag(first) != original


def test_lock_changes_environment_key_only(tmp_path):
    image_inputs(tmp_path)
    for lock in ci_image.ENVIRONMENT_INPUTS:
        put(tmp_path, lock, "lock")
    original = ci_image.tag(tmp_path)
    first = ci_image.environment_key(tmp_path)
    put(tmp_path, ci_image.LOCKS[0], "new lock")
    assert ci_image.tag(tmp_path) == original
    assert ci_image.environment_key(tmp_path) != first
    before = ci_image.environment_key(tmp_path)
    fetcher = Path("scripts/ci/fetch-observability-fixtures.sh")
    put(tmp_path, fetcher, "new fetcher")
    assert ci_image.environment_key(tmp_path) != before


def test_environment_key_binds_the_image_recipe(tmp_path, monkeypatch):
    image_inputs(tmp_path)
    for path in ci_image.ENVIRONMENT_INPUTS:
        put(tmp_path, path, "lock")
    for path in (ci_image.BOOTSTRAP, ci_image.BOOTSTRAP_INVENTORY):
        source_path = path.relative_to(ci_image.ROOT)
        put(tmp_path, source_path, "recipe")
        monkeypatch.setattr(
            ci_image,
            "BOOTSTRAP" if path.suffix == ".sh" else "BOOTSTRAP_INVENTORY",
            tmp_path / source_path,
        )
    monkeypatch.setattr(ci_image, "ROOT", tmp_path)
    original = ci_image.environment_key(tmp_path)
    put(tmp_path, ci_image.DOCKERFILE, "changed")
    assert ci_image.environment_key(tmp_path) != original


def test_inventory_recipe_changes_environment_key(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_image, "ROOT", tmp_path)
    image_inputs(tmp_path)
    for attribute in ("BOOTSTRAP", "BOOTSTRAP_INVENTORY"):
        original = getattr(ci_image, attribute)
        relative = Path("scripts/ci") / original.name
        put(tmp_path, relative, "recipe")
        monkeypatch.setattr(ci_image, attribute, tmp_path / relative)
    for lock in ci_image.ENVIRONMENT_INPUTS:
        put(tmp_path, lock, "lock")
    first = ci_image.environment_key(tmp_path)
    ci_image.BOOTSTRAP_INVENTORY.write_text("new recipe")
    assert ci_image.environment_key(tmp_path) != first


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["unknown"],
        ["tag", "extra"],
        ["env", "--", "extra"],
        ["run"],
        ["run", "private-website-typo"],
        ["run", "scan-../redis"],
        ["run", "lint", "make"],
        ["run", "lint", "--"],
        ["run", "network-probe", "--", "true"],
    ],
)
def test_invalid_arguments(argv):
    with pytest.raises(SystemExit) as error:
        ci_image.arguments(argv)
    assert error.value.code == 2


def test_run_keeps_argument_boundaries():
    args = ci_image.arguments(["run", "lint", "--", "echo", "a b", "--"])
    assert args.lane == "lint"
    assert args.command == ["echo", "a b", "--"]


def test_container_lane_classification():
    assert ci_image.container_lane("core-host-contracts")
    assert ci_image.container_lane("private-website-browser")
    assert ci_image.container_lane("scan-web")
    assert not ci_image.container_lane("private-website")
    assert not ci_image.container_lane("network-probe")


@pytest.mark.skipif(
    os.environ.get("CI_IMAGE_PROBE") != "1",
    reason="requires the locally built CI image and lock environment",
)
def test_non_container_lane_has_no_network():
    subprocess.run(
        [ci_image.ROOT / "scripts/ci/ci-image.sh", "run", "network-probe"],
        check=True,
        timeout=60,
    )


def test_bootstrap_publishes_a_frozen_environment(tmp_path, monkeypatch):
    for lock in ci_image.ENVIRONMENT_INPUTS:
        put(tmp_path, lock, "lock")
    monkeypatch.setattr(ci_image, "docker_run", lambda _network: ["docker"])

    def install(command, *, check, stdout):
        assert check
        assert stdout is not None
        bind = next(arg for arg in command if arg.endswith(",dst=/opt/ci-env"))
        path = Path(bind.removeprefix("type=bind,src=").split(",dst=")[0])
        put(path, Path("inventory.json"), "{}")

    monkeypatch.setattr(ci_image.subprocess, "run", install)
    cache = tmp_path / "cache"
    identity = "sha256:" + "1" * 64
    destination = ci_image.bootstrap(tmp_path, cache, identity)
    assert (destination / "inventory.json").read_text() == "{}"
    assert destination.stat().st_mode & 0o222 == 0
    assert not list(cache.glob(".build-*"))

    monkeypatch.setattr(ci_image.subprocess, "run", None)
    assert ci_image.bootstrap(tmp_path, cache, identity) == destination
    # Let pytest unlink the inventory when it cleans up the temporary path.
    destination.chmod(0o755)


def test_short_temp_path_is_bound_at_same_location(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ci_image, "docker_run", lambda _network, **_options: []
    )
    monkeypatch.setattr(
        ci_image, "checkout_mount", lambda _checkout, *, readonly: []
    )
    scratch, temporary = tmp_path / "receipts", tmp_path / "t"
    argv = ci_image.run_command(
        tmp_path,
        tmp_path / "env",
        scratch,
        "image",
        "lint",
        ["true"],
        temporary,
    )
    assert f"type=bind,src={temporary},dst={temporary}" in argv
    assert f"RUNNER_TEMP={scratch}" in argv
    assert f"TMPDIR={temporary}" in argv


def test_disk_tmp_replaces_the_tmpfs(tmp_path):
    args = ci_image.docker_run("none", temporary_at_tmp=tmp_path)
    assert f"type=bind,src={tmp_path},dst=/tmp" in args
    assert not any(value.startswith("/tmp:") for value in args)
    assert "--read-only" in args


def test_default_cache_is_a_private_local_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("CI_IMAGE_CACHE", raising=False)
    monkeypatch.setattr(ci_image, "LOCAL_CACHE_ROOT", tmp_path)
    cache = ci_image.cache_dir()
    assert cache == tmp_path / f"depositarai-ci-cache-{os.getuid()}"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o700


@pytest.mark.parametrize("kind", ["symlink", "shared"])
def test_default_cache_refuses_a_planted_directory(
    tmp_path, monkeypatch, kind
):
    monkeypatch.delenv("CI_IMAGE_CACHE", raising=False)
    monkeypatch.setattr(ci_image, "LOCAL_CACHE_ROOT", tmp_path)
    path = tmp_path / f"depositarai-ci-cache-{os.getuid()}"
    if kind == "symlink":
        (tmp_path / "elsewhere").mkdir()
        path.symlink_to(tmp_path / "elsewhere")
    else:
        path.mkdir()
        path.chmod(0o777)
    with pytest.raises(ValueError, match="private directory"):
        ci_image.cache_dir()
