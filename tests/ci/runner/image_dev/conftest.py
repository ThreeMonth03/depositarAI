"""Build the local CI checkout and its product symlink."""

import shutil

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image_dev,
    ci_image_scope,
)

from .fixtures import commit

ROOT = repository_root()


@pytest.fixture(autouse=True)
def every_cpu(all_cpus):
    """Let each test here choose any CPU of the host."""
    return all_cpus


@pytest.fixture
def checkout(tmp_path):
    ci_image_dev.git(tmp_path, "init", "-q")
    for folder in ("scripts/ci", ci_image_scope.WORKFLOWS):
        skip = shutil.ignore_patterns("__pycache__")
        shutil.copytree(ROOT / folder, tmp_path / folder, ignore=skip)
    return tmp_path, commit(tmp_path)


@pytest.fixture
def startable(checkout):
    """Add the product, which local CI reads from the checkout it tests."""
    root, _ = checkout
    (root / "src").symlink_to(ROOT / "src")
    return root, commit(root)
