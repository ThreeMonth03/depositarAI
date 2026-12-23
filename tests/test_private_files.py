"""Check the shared rules for private files and folders."""

import os
import time

import pytest

from depositarai.private_files import (
    is_private_directory,
    is_private_file,
    open_directory_path,
    unchanged,
)


@pytest.fixture
def file(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"content")
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("mode", [0o700, 0o644, 0o640, 0o1600, 0o4600])
def test_a_private_file_is_closed_to_others(file, mode):
    assert is_private_file(file.stat())
    assert not is_private_file(file.stat(), (0o400,))
    file.chmod(mode)
    assert not is_private_file(file.stat(), (0o400, 0o600))


def test_a_private_file_has_one_name_unless_the_caller_expects_more(file):
    os.link(file, file.with_name("link"))
    assert not is_private_file(file.stat())
    assert is_private_file(file.stat(), links=2)


@pytest.mark.parametrize("mode", [0o500, 0o750, 0o1700, 0o2700])
def test_a_private_directory_is_closed_to_others(tmp_path, mode):
    tmp_path.chmod(0o700)
    assert is_private_directory(tmp_path.stat())
    tmp_path.chmod(mode)
    assert not is_private_directory(tmp_path.stat())
    assert is_private_directory(tmp_path.stat(), mode)


def test_other_kinds_and_owners_are_not_private(file, monkeypatch):
    folder = file.with_name("folder")
    folder.mkdir(0o700)
    link = file.with_name("link")
    link.symlink_to(file)
    pipe = file.with_name("pipe")
    os.mkfifo(pipe, 0o600)
    for path in (folder, link, pipe):
        assert not is_private_file(path.lstat(), range(0o10000))
    assert not is_private_directory(file.stat(), 0o600)
    monkeypatch.setattr(os, "geteuid", lambda: file.stat().st_uid + 1)
    assert not is_private_file(file.stat())
    assert not is_private_directory(folder.stat())


def rewrite(path):
    """Write the same bytes and restore the time of the last change."""
    before = path.stat()
    path.write_bytes(path.read_bytes())
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def replace(path):
    copy = path.with_name("copy")
    copy.write_bytes(path.read_bytes())
    copy.chmod(0o600)
    copy.replace(path)


@pytest.mark.parametrize(
    ("change", "same"),
    [
        (os.fspath, True),
        (lambda path: path.read_bytes(), True),
        (rewrite, False),
        (lambda path: path.chmod(0o400), False),
        (lambda path: os.link(path, path.with_name("link")), False),
        (replace, False),
        (os.unlink, False),
    ],
)
@pytest.mark.parametrize("by_folder", [False, True])
def test_every_change_of_an_open_file_is_found(file, change, same, by_folder):
    folder = os.open(file.parent, os.O_RDONLY)
    fd = os.open(file, os.O_RDONLY)
    before = os.fstat(fd)
    # Two changes within one tick of the file system clock look the same.
    time.sleep(0.02)
    change(file)
    where = (file.name, folder) if by_folder else (file, None)
    assert unchanged(before, fd, where[0], dir_fd=where[1]) is same
    os.close(fd)
    os.close(folder)


def test_an_open_file_that_is_not_the_named_one_is_found(file):
    other = file.with_name("other")
    other.write_bytes(file.read_bytes())
    fd = os.open(other, os.O_RDONLY)
    assert unchanged(os.fstat(fd), fd, other)
    assert not unchanged(file.stat(), fd, file)
    os.close(fd)


def test_a_swap_during_the_check_is_found(file, monkeypatch):
    fd = os.open(file, os.O_RDONLY)
    before = os.fstat(fd)

    def fstat_then_swap(_):
        replace(file)
        return before

    with monkeypatch.context() as patched:
        patched.setattr(os, "fstat", fstat_then_swap)
        assert not unchanged(before, fd, file)
    os.close(fd)


def test_a_folder_path_is_opened_part_by_part(tmp_path):
    folder = tmp_path / "parent" / "folder"
    folder.mkdir(parents=True)
    fd = open_directory_path(folder)
    assert os.path.samestat(os.fstat(fd), folder.stat())
    os.close(fd)


@pytest.mark.parametrize("name", ["parent", "folder"])
def test_a_link_in_a_folder_path_is_not_followed(tmp_path, name):
    folder = tmp_path / "parent" / "folder"
    folder.mkdir(parents=True)
    linked = folder if name == "folder" else folder.parent
    linked.rename(tmp_path / "real")
    linked.symlink_to(tmp_path / "real")
    open_files = os.listdir("/proc/self/fd")
    with pytest.raises(NotADirectoryError):
        open_directory_path(folder)
    assert os.listdir("/proc/self/fd") == open_files


@pytest.mark.parametrize("path", ["folder", "/tmp/../tmp", "//tmp"])
def test_an_unclear_folder_path_is_refused(path):
    with pytest.raises(ValueError, match="unsafe"):
        open_directory_path(path)
