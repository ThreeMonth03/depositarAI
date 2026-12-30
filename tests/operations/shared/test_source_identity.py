"""Check the clean source revision that a release and a refresh require."""

import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from depositarai.operations.shared.source_identity import (
    MAX_OUTPUT_BYTES,
    SOURCE_PATHS,
    require_clean_revision,
)


@pytest.fixture
def checkout(tmp_path):
    def git(*argv):
        command = ["git", "-C", str(tmp_path), *argv]
        return subprocess.check_output(command, text=True).strip()

    git("init", "--quiet")
    git("config", "user.name", "fixture")
    git("config", "user.email", "fixture@invalid")
    source = tmp_path / "src/depositarai/module.py"
    source.parent.mkdir(parents=True)
    source.write_text("VALUE = 1\n")
    git("add", ".")
    git("commit", "--quiet", "--message", "Fixture")
    return SimpleNamespace(root=tmp_path, git=git)


def test_a_clean_checkout_returns_its_revision(checkout):
    (checkout.root / "notes.txt").write_text("not a product source")
    assert require_clean_revision(checkout.root) == checkout.git(
        "rev-parse", "HEAD"
    )


@pytest.mark.parametrize(
    "path", ["src/depositarai/module.py", "src/depositarai/private.py"]
)
def test_changed_and_untracked_sources_are_refused(checkout, path):
    (checkout.root / path).write_text("VALUE = 2\n")
    with pytest.raises(ValueError, match="^product_source_dirty$"):
        require_clean_revision(checkout.root)


def test_every_product_source_is_checked():
    assert {"src", "web", "deploy", "scripts/depositarai.py"} <= set(
        SOURCE_PATHS
    )


def test_a_folder_without_a_repository_is_refused(tmp_path, monkeypatch):
    # TMPDIR can be inside this checkout. Stop Git before it finds that root.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with pytest.raises(ValueError, match="^product_source_unavailable$"):
        require_clean_revision(tmp_path)


def test_a_subfolder_cannot_borrow_the_parent_revision(checkout):
    subfolder = checkout.root / "src"
    with pytest.raises(ValueError, match="^product_source_unavailable$"):
        require_clean_revision(subfolder)


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ("PRIVATE REVISION", "product_source_revision_invalid"),
        ("a" * (MAX_OUTPUT_BYTES + 1), "product_source_unavailable"),
    ],
)
def test_unusable_git_output_is_refused(tmp_path, output, code):
    result = subprocess.CompletedProcess([], 0, output, "")
    with pytest.raises(ValueError, match=f"^{code}$"):
        require_clean_revision(tmp_path, runner=Mock(return_value=result))


def test_a_git_timeout_is_refused(tmp_path):
    runner = Mock(side_effect=subprocess.TimeoutExpired("git", 15))
    with pytest.raises(ValueError, match="^product_source_unavailable$"):
        require_clean_revision(tmp_path, runner=runner)
