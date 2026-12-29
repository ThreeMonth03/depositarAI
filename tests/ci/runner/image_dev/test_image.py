"""Resolve the local image or pull a signed digest."""

import os
import re
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from depositarai.operations import image_registry
from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image,
    ci_image_dev,
)

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


pytestmark = pytest.mark.usefixtures("all_cpus")

RECIPE = "a" * 64
LOCAL_TAG = f"depositarai-ci:{RECIPE}"
SIGNED = "sha256:" + "b" * 64
GH_VERSION = re.search(
    r"(?m)^gh_version=(.+)$", (ROOT / ci_image.TOOLS).read_text()
)[1]


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """Stand in for Docker, the installer and the lookup of a signature."""
    images, commands = {}, []

    def run(command, *, check, **_options):
        assert check
        commands.append(command)
        if command[:2] == ["docker", "tag"]:
            images[command[-1]] = "pulled image"
        elif command[0] == "bash":
            assert command[1:3] == [
                str(ROOT / "scripts/ci/install/install-tool.sh"),
                "gh",
            ]
            Path(command[-1], "gh").touch()

    def published(*image):
        assert image == ("ci", RECIPE)
        program = tmp_path / f"cache/gh-{GH_VERSION}/gh"
        assert os.environ["PATH"].startswith(f"{program.parent}:")
        assert program.exists()
        return SIGNED

    stand_in = Mock(published=Mock(side_effect=published))
    stand_in.RegistryError = image_registry.RegistryError
    monkeypatch.setattr(ci_image_dev, "image_registry", stand_in)
    monkeypatch.setattr(ci_image_dev.subprocess, "run", run)
    monkeypatch.setattr(ci_image_dev, "image_id", images.get)
    monkeypatch.setattr(ci_image, "image_id", images.get)
    monkeypatch.setattr(ci_image_dev, "build", lambda tag: f"built {tag}")
    monkeypatch.setenv("CI_IMAGE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", os.environ["PATH"])
    return images, commands, stand_in.published


def test_an_image_on_this_machine_needs_no_check(machine):
    images, commands, published = machine
    images[LOCAL_TAG] = "local image"
    assert ci_image_dev.dev_image(LOCAL_TAG) == "local image"
    published.assert_not_called()
    assert commands == []


def test_a_missing_image_is_pulled_by_its_signed_digest(machine, capsys):
    images, commands, published = machine
    # An image under the name of the registry has not been checked.
    reference = f"{ci_image_dev.CI_REGISTRY}@{SIGNED}"
    images[f"{ci_image_dev.CI_REGISTRY}:{RECIPE}"] = "unchecked image"
    assert ci_image_dev.dev_image(LOCAL_TAG) == "pulled image"
    install, *docker = commands
    assert install[0] == "bash"
    assert docker == [
        ["docker", "pull", "--platform", "linux/amd64", reference],
        ["docker", "tag", reference, LOCAL_TAG],
    ]
    assert "Building" not in capsys.readouterr().err
    # The next image needs no second installation of gh.
    images.clear()
    ci_image_dev.dev_image(LOCAL_TAG)
    assert commands[3:] == docker


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ([None], "main has signed none for this recipe"),
        (image_registry.RegistryError(503, "busy"), "ghcr.io answered 503"),
        (TimeoutError("timed out"), "timed out"),
        (subprocess.CalledProcessError(1, ["gh"]), "exit status 1"),
        (ValueError("other content"), "other content"),
    ],
    ids=str,
)
def test_an_image_without_a_checked_signature_is_built_here(
    machine, capsys, answer, reason
):
    _, commands, published = machine
    published.side_effect = answer
    assert ci_image_dev.dev_image(LOCAL_TAG) == f"built {LOCAL_TAG}"
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("Building the CI image here: ")
    assert reason in line
    assert not any(command[0] == "docker" for command in commands)


def test_a_refused_cache_stops_before_a_build(machine, tmp_path):
    _, commands, published = machine
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache").chmod(0o770)
    with pytest.raises(ValueError, match="CI cache"):
        ci_image_dev.dev_image(LOCAL_TAG)
    published.assert_not_called()
    assert commands == []


def test_a_failed_installation_of_gh_leaves_nothing(machine, monkeypatch):
    _, _, published = machine
    working = ci_image_dev.subprocess.run

    def fail(command, **options):
        working(command, **options)
        raise subprocess.CalledProcessError(1, command)

    with monkeypatch.context() as patch:
        patch.setattr(ci_image_dev.subprocess, "run", fail)
        assert ci_image_dev.dev_image(LOCAL_TAG) == f"built {LOCAL_TAG}"
    assert not list(ci_image.cache_dir().glob("gh-*/*"))
    published.assert_not_called()
    assert ci_image_dev.dev_image(LOCAL_TAG) == "pulled image"
