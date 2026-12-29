"""Commit changes in a disposable CI checkout."""

from scripts.ci.runner import (
    ci_image_dev,
)


def commit(checkout):
    ci_image_dev.git(checkout, "add", ".")
    ci_image_dev.git(checkout, "commit", "-qm", "fixture")
    return ci_image_dev.git(checkout, "rev-parse", "HEAD")
