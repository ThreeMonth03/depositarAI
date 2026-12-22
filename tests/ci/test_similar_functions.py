"""Check the list of functions that resemble a changed one."""

import argparse
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci import ci_job, similar_functions
from search.operations.shared.paths import repository_root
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
    repo.write("search/other.py", Path(argparse.__file__).read_text())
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
    repo.write("search/links.py", CHECK)
    base = repo.commit()
    repo.write("scripts/new.py", "\n" + version)
    count, (new, old) = report(base)
    assert count == 1
    assert re.fullmatch(
        r"scripts/new\.py:2 (require_dataset_link|belongs_to_catalog)", new
    )
    assert re.fullmatch(
        r"  0\.[5-9]\d  search/links\.py:1 is_dataset_link", old
    )


def test_only_new_code_is_compared(repo, report):
    repo.write("search/links.py", CHECK)
    repo.write("search/pages.py", OTHER_WORDS)
    base = repo.commit()
    repo.write("search/moved.py", CHECK)
    repo.write("search/links.py", "")
    # The moved function is the same. Its comment and place don't count.
    repo.write("search/pages.py", "# A comment\n\n" + OTHER_WORDS)
    assert report(base) == (0, [])
    repo.write(
        "search/pages.py", OTHER_WORDS.replace("ValueError", "LinkError")
    )
    count, lines = report(base)
    assert count == 1
    assert len(lines) == 2


def test_a_pair_is_listed_once_and_not_inside_one_file(repo, report):
    base = repo.commit()
    repo.write("search/links.py", CHECK)
    repo.write("search/pages.py", OTHER_WORDS)
    count, lines = report(base)
    assert (count, len(lines)) == (2, 2)
    repo.write("search/links.py", CHECK + OTHER_WORDS)
    repo.write("search/pages.py", "")
    assert report(base) == (2, [])


def test_a_change_of_every_function_gives_no_list(repo, report, monkeypatch):
    monkeypatch.setattr(similar_functions, "MAX_CHANGED", 1)
    base = repo.commit()
    repo.write("search/links.py", CHECK)
    repo.write("search/pages.py", OTHER_WORDS)
    assert report(base) == (2, [])


def test_only_copied_code_can_fail_the_check(tmp_path):
    program = tmp_path / "python3"
    command = ci_job.manifest(ROOT)["duplication"]["command"]
    for broken, status in (("similar_functions", 0), ("duplication.py", 1)):
        program.write_text(
            f'#!/bin/sh\n! expr "$*" : ".*{broken}" >/dev/null\n'
        )
        program.chmod(0o700)
        result = subprocess.run(
            ci_job.shell_argv(command, local=False),
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == status
        assert ("list of similar functions is missing" in result.stdout) is (
            broken == "similar_functions"
        )
