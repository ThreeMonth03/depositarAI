"""Check the list of functions that resemble a changed one."""

import argparse
import re
import subprocess
import sys
from pathlib import Path

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import ci_job
from scripts.ci.source import similar_functions
from tests.support.git_repository import GitRepository

ROOT = repository_root()
CHECK = """\
def is_dataset_link(link, slug):
    parts = urlsplit(link)
    secure = parts.scheme == "https"
    known = parts.netloc == "data.example.test"
    return secure and known and parts.path == "/dataset/" + quote(slug)
"""
# The same rule in other words.
OTHER_WORDS = """\
def require_dataset_link(link, slug):
    parts = urlsplit(link)
    if parts.scheme != "https" or parts.netloc != "data.example.test":
        raise ValueError(link)
    return parts.path == "/dataset/" + quote(slug)
"""
# A copy with other names for the function and its variables.
OTHER_NAMES = """\
def belongs_to_catalog(address, name):
    split = urlsplit(address)
    safe = split.scheme == "https"
    ours = split.netloc == "data.example.test"
    return safe and ours and split.path == "/dataset/" + quote(name)
"""


@pytest.fixture
def repo(tmp_path, monkeypatch):
    repo = GitRepository(tmp_path)
    monkeypatch.chdir(tmp_path)
    # Rare words count more, so the check needs other functions around it.
    repo.write("src/depositarai/other.py", Path(argparse.__file__).read_text())
    return repo


@pytest.fixture
def report(repo, monkeypatch, capsys):
    def run(base):
        repo.commit()
        monkeypatch.setattr(sys, "argv", ["similar", "--base", base])
        assert similar_functions.main() == 0
        first, *lines = capsys.readouterr().out.splitlines()
        return int(re.search(r"\d+", first)[0]), lines[1:]

    return run


@pytest.mark.parametrize("version", [OTHER_WORDS, OTHER_NAMES])
def test_a_new_version_of_a_rule_is_listed(repo, report, version):
    repo.write("src/depositarai/links.py", CHECK)
    base = repo.commit()
    repo.write("scripts/new.py", "\n" + version)
    count, (new, old) = report(base)
    assert count == 1
    assert re.fullmatch(
        r"scripts/new\.py:2 (require_dataset_link|belongs_to_catalog)", new
    )
    assert re.fullmatch(
        r"  0\.[5-9]\d  src/depositarai/links\.py:1 is_dataset_link", old
    )


def test_only_new_code_is_compared(repo, report):
    repo.write("src/depositarai/links.py", CHECK)
    repo.write("src/depositarai/pages.py", OTHER_WORDS)
    base = repo.commit()
    repo.write("src/depositarai/moved.py", CHECK)
    repo.write("src/depositarai/links.py", "")
    # The moved function is the same. Its comment and place don't count.
    repo.write("src/depositarai/pages.py", "# A comment\n\n" + OTHER_WORDS)
    assert report(base) == (0, [])
    repo.write(
        "src/depositarai/pages.py",
        OTHER_WORDS.replace("ValueError", "LinkError"),
    )
    count, lines = report(base)
    assert count == 1
    assert len(lines) == 2


def test_a_pair_is_listed_once_and_not_inside_one_file(repo, report):
    base = repo.commit()
    repo.write("src/depositarai/links.py", CHECK)
    repo.write("src/depositarai/pages.py", OTHER_WORDS)
    count, lines = report(base)
    assert (count, len(lines)) == (2, 2)
    repo.write("src/depositarai/links.py", CHECK + OTHER_WORDS)
    repo.write("src/depositarai/pages.py", "")
    assert report(base) == (2, [])


def test_a_copy_is_new_also_if_the_original_stays(repo, report):
    repo.write("src/depositarai/links.py", CHECK)
    base = repo.commit()
    repo.write("src/depositarai/copy.py", CHECK)
    repo.write("src/depositarai/links.py", "# A comment\n" + CHECK)
    count, (new, old) = report(base)
    assert count == 1
    assert re.fullmatch(r"src/depositarai/copy\.py:1 is_dataset_link", new)
    assert re.fullmatch(
        r"  1\.00  src/depositarai/links\.py:2 is_dataset_link", old
    )


def test_a_file_that_python_cannot_read_is_skipped(repo, report):
    repo.write("src/depositarai/links.py", CHECK)
    repo.write("src/depositarai/broken.py", "def broken(:\n")
    base = repo.commit()
    # Without a changed function, there is no need to read the other files.
    repo.write("src/depositarai/links.py", "# A comment\n" + CHECK)
    assert report(base) == (0, [])
    repo.write("src/depositarai/also_broken.py", "\0")
    (repo.root / "src/depositarai/link.py").symlink_to("links.py")
    repo.write("src/depositarai/pages.py", OTHER_WORDS)
    count, lines = report(base)
    assert count == 1
    assert len(lines) == 3
    assert lines[-1] == "Skipped 3 files that Python can't read."


def test_other_signs_in_a_name_are_not_printed(repo, report):
    repo.write("src/depositarai/a\n::error::b.py", CHECK)
    base = repo.commit()
    repo.write("src/depositarai/pages\u202e.py", OTHER_WORDS)
    count, (new, old) = report(base)
    assert count == 1
    assert new == "a function with other signs"
    assert re.fullmatch(r"  0\.\d\d  a function with other signs", old)


@pytest.mark.parametrize(
    ("copies", "similar", "status", "complete"),
    [
        ("exit 0", "exit 0", 0, True),
        ("exit 0", "exit 1", 0, False),
        ("exit 0", "exec sleep 5", 0, False),
        ("exit 1", "exit 0", 1, True),
    ],
)
def test_only_copied_code_can_fail_the_check(
    tmp_path, copies, similar, status, complete
):
    program = tmp_path / "python3"
    program.write_text(
        '#!/bin/sh\ncase "$*" in *duplication.py*)\n'
        f"{copies} ;; *)\n{similar} ;; esac\n"
    )
    program.chmod(0o700)
    command = ci_job.manifest(ROOT)["duplication"]["command"]
    assert "timeout 30 " in command
    result = subprocess.run(
        ci_job.shell_argv(
            command.replace("timeout 30 ", "timeout 1 "), local=False
        ),
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == status
    assert ("similar functions is missing" in result.stdout) is not complete
