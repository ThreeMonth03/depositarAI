"""Commit changes in a disposable CI checkout."""

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image_dev,
)

ROOT = repository_root()


def commit(checkout):
    ci_image_dev.git(checkout, "add", ".")
    ci_image_dev.git(
        checkout,
        "-c",
        "user.name=CI fixture",
        "-c",
        "user.email=ci@example.test",
        "commit",
        "-qm",
        "fixture",
    )
    return ci_image_dev.git(checkout, "rev-parse", "HEAD")
