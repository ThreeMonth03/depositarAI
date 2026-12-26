"""Check that a replaced folder of a held path is noticed."""

import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from depositarai.operations.shared import persistent_usage
from depositarai.pinned_directories import PinnedDirectories


class ChangedError(ValueError):
    """Stand for the error of a caller."""


@pytest.fixture
def pinned(tmp_path):
    """Hold `tmp_path/parent/folder` with every folder above it."""
    folder = tmp_path / "parent" / "folder"
    folder.mkdir(parents=True)
    with PinnedDirectories(ChangedError()) as folders:
        fd = folders.fds[0]
        for name in folder.parts[1:]:
            fd, _ = folders.open(name, fd)
        folders.verify()
        yield folders


def replace(path):
    path.rename(path.with_name("old"))
    path.mkdir()


def link(path):
    path.rename(path.with_name("old"))
    path.symlink_to("old")


@pytest.mark.parametrize("change", [replace, link, lambda p: p.chmod(0o711)])
@pytest.mark.parametrize("name", ["parent", "parent/folder"])
def test_every_folder_of_the_path_is_checked(tmp_path, pinned, change, name):
    change(tmp_path / name)
    with pytest.raises(ChangedError):
        pinned.verify()


def test_new_entries_are_no_change(tmp_path, pinned):
    folder = tmp_path / "parent" / "folder"
    (folder / "new").mkdir()
    pinned.verify()
    replace(folder)
    with pytest.raises(ChangedError):
        pinned.verify()


def test_a_swap_before_a_folder_is_opened_is_found(tmp_path, pinned):
    (tmp_path / "parent" / "folder" / "child").mkdir()
    real_open = os.open

    def swap_then_open(name, *args, **options):
        replace(tmp_path / "parent" / "folder" / "child")
        return real_open(name, *args, **options)

    with patch.object(os, "open", swap_then_open):
        pinned.open("child", pinned.fds[-1])
    with pytest.raises(ChangedError):
        pinned.verify()


def test_a_link_that_becomes_a_folder_is_found(tmp_path, pinned):
    child = tmp_path / "parent" / "folder" / "child"
    child.mkdir()
    link(child)
    real_open = os.open

    def unlink_then_open(name, *args, **options):
        child.unlink()
        child.with_name("old").rename(child)
        return real_open(name, *args, **options)

    with patch.object(os, "open", unlink_then_open):
        pinned.open("child", pinned.fds[-1])
    with pytest.raises(ChangedError):
        pinned.verify()


def test_the_rules_see_the_state_that_is_compared(tmp_path, pinned):
    child = tmp_path / "parent" / "folder" / "child"
    child.mkdir()
    child.chmod(0o755)
    real_open = os.open

    def open_then_restrict(name, *args, **options):
        fd = real_open(name, *args, **options)
        child.chmod(0o700)
        return fd

    with patch.object(os, "open", open_then_restrict):
        _, info = pinned.open("child", pinned.fds[-1])
    child.chmod(0o755)
    assert stat.S_IMODE(info.st_mode) == 0o700
    with pytest.raises(ChangedError):
        pinned.verify()


@pytest.mark.parametrize("path", ["folder", "/", "//tmp", "/tmp/../tmp"])
def test_the_disk_usage_refuses_an_unclear_path(path):
    with (
        pytest.raises(ValueError, match="persistent_usage_path_unsafe"),
        persistent_usage._usage_directory(Path(path)),
    ):
        pass


def test_a_change_that_is_undone_during_the_check_is_found(tmp_path, pinned):
    folder = tmp_path / "parent" / "folder"
    mode = stat.S_IMODE(folder.stat().st_mode)
    real_fstat = os.fstat

    def fstat_of_a_changed_folder(fd):
        folder.chmod(0o777)
        info = real_fstat(fd)
        folder.chmod(mode)
        return info

    with (
        patch.object(os, "fstat", fstat_of_a_changed_folder),
        pytest.raises(ChangedError),
    ):
        pinned.verify()


def test_a_swap_during_the_check_is_found(tmp_path, pinned):
    real_fstat = os.fstat

    def fstat_then_swap(fd):
        info = real_fstat(fd)
        if fd == pinned.fds[-1]:
            replace(tmp_path / "parent" / "folder")
        return info

    with (
        patch.object(os, "fstat", fstat_then_swap),
        pytest.raises(ChangedError),
    ):
        pinned.verify()
