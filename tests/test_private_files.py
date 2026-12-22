"""Check the shared rules for private files and folders."""

import os
import time

import pytest

from search.private_files import unchanged


@pytest.fixture
def file(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"content")
    path.chmod(0o600)
    return path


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
