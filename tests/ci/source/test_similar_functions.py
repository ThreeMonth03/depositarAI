"""Check that the review list names a rule that exists in other words."""

import argparse
import subprocess
from pathlib import Path

from scripts.ci.source import similar_functions

OLD = """\
def is_dataset_link(link, slug):
    parts = urlsplit(link)
    secure = parts.scheme == "https"
    known = parts.netloc == "data.example.test"
    return secure and known and parts.path == "/dataset/" + quote(slug)
"""
NEW = """\
def require_dataset_link(link, slug):
    parts = urlsplit(link)
    if parts.scheme != "https" or parts.netloc != "data.example.test":
        raise ValueError(link)
    return parts.path == "/dataset/" + quote(slug)
"""


def test_a_new_version_of_a_rule_is_listed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git = ["git", "-c", "user.name=Fixture", "-c", "user.email=f@example.test"]
    subprocess.run([*git, "init", "-q", "--template="], check=True)
    # Rare words count more, so the list needs other functions around it.
    for name, source in {
        "src/other.py": Path(argparse.__file__).read_text(),
        "src/links.py": OLD,
        "scripts/new.py": NEW,
    }.items():
        Path(name).parent.mkdir(exist_ok=True)
        Path(name).write_text(source)
    subprocess.run([*git, "add", "src"], check=True)
    commit = ["-c", "commit.gpgsign=false", "commit", "-qm", "Old rule"]
    subprocess.run([*git, *commit], check=True)
    subprocess.run([*git, "add", "scripts"], check=True)

    count, _, new, old = similar_functions.report("HEAD")
    assert count == "Similar functions: compared 1 new or changed ones."
    line = ":1"
    assert new == f"scripts/new.py{line} require_dataset_link"
    assert old.endswith(f"src/links.py{line} is_dataset_link")
