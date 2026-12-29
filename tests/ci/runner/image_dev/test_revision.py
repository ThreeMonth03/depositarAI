"""Check the base of the comparison and the clean tree guard."""

import os
import subprocess

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import (
    ci_image_dev,
)

from .fixtures import commit

ROOT = repository_root()
# Start above zero and exceed the lane limit, as a host's CI slice can.
CPUS = list(range(4, 12))


pytestmark = pytest.mark.usefixtures("all_cpus")


def test_the_base_is_the_branch_and_not_a_tag(checkout):
    root, base = checkout
    ci_image_dev.git(root, "update-ref", "refs/remotes/origin/main", base)
    (root / "change").write_text("change\n")
    head = commit(root)
    ci_image_dev.git(root, "tag", "origin/main", head)
    assert ci_image_dev.clean_revision(root, "")["base"] == base


def test_a_newer_base_counts_from_where_the_branch_left_it(checkout):
    root, base = checkout
    ci_image_dev.git(root, "switch", "--quiet", "--create", "upstream")
    (root / "newer").write_text("newer\n")
    commit(root)
    ci_image_dev.git(root, "switch", "--quiet", "--create", "branch", base)
    (root / "change").write_text("change\n")
    commit(root)
    assert ci_image_dev.clean_revision(root, "upstream")["base"] == base


@pytest.mark.parametrize("stage", [False, True])
def test_dev_refuses_dirty_tree_before_docker(startable, monkeypatch, stage):
    root, base = startable
    monkeypatch.setenv("CI_DEV_SLOT_DIR", str(root / ".git" / "ci-slots"))
    if stage:
        with (root / "scripts/ci/runner/changed_scope.py").open(
            "a"
        ) as selector:
            selector.write("\n# uncommitted\n")
        ci_image_dev.git(root, "add", ".")
    else:
        (root / "untracked").touch()
    result = subprocess.run(
        ["bash", "scripts/ci/runner/ci-image.sh", "dev"],
        cwd=root,
        env={
            **os.environ,
            "CI_DEV_BASE": base,
            "CI_DEV_SLOT_DIR": str(root.parent / "slots"),
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert not (root.parent / "slots").exists()
    assert "Commit your changes and new files" in result.stderr
    assert result.stdout == ""


def test_changed_head_after_admission_stops_before_docker(
    startable, monkeypatch
):
    root, base = startable
    (root / "new").touch()
    commit(root)
    monkeypatch.setattr(ci_image_dev, "dev_image", pytest.fail)
    with pytest.raises(ValueError, match="commit changed"):
        ci_image_dev.run_dev(
            root, base, "pull_request", "lint", expected_commit=base
        )
