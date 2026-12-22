"""Exercise the change-based checks across file moves."""

import json
import subprocess

import pytest

from scripts.ci import (
    duplication,
    install_policy,
    programs_in_strings,
)
from scripts.ci import exception_lifecycle as lifecycle
from scripts.ci import exception_registry as registry

pytestmark = pytest.mark.unit
OLD = "tests/unit/test_example.py"
NEW = "tests/ci/test_example.py"


class Repo:
    def __init__(self, root):
        self.root = root
        self.git("init", "-q", "--template=")

    def git(self, *arguments):
        return subprocess.check_output(
            ["git", "-C", str(self.root), *arguments], text=True
        ).strip()

    def write(self, name, text):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "Fixture",
        )
        return self.git("rev-parse", "HEAD")

    def move(self, old, new):
        path = self.root / new
        path.parent.mkdir(parents=True, exist_ok=True)
        (self.root / old).rename(path)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def test_zero_debt_checks_reject_a_program_and_install_after_a_move(repo):
    npm = "npm"
    old, new = "tests/unit/ci/fixture.sh", "tests/ci/fixture.sh"
    program = "\n".join(f"value_{n} = {n}" for n in range(6))
    repo.write(OLD, f"program = {program!r}\n")
    repo.write(old, f"{npm} ci\n")
    repo.commit()
    for program_path, install_path in ((OLD, old), (NEW, new)):
        # The base already has both, but nothing records an exception.
        if program_path == NEW:
            repo.move(OLD, NEW)
            repo.move(old, new)
            repo.commit()
        (snippet,) = programs_in_strings.inventory(repo.root)
        assert snippet.path == program_path
        (error,) = install_policy.repository_errors(repo.root)
        assert error.startswith(f"{install_path}:1: direct npm command")


def test_exception_lifecycle_rejects_baseline_growth_after_rename(repo):
    location = "web/eslint-suppressions.json"
    old, new = "web/src/old.ts", "web/src/new.ts"

    def suppress(path, count):
        rows = {path.removeprefix("web/"): {"no-console": {"count": count}}}
        repo.write(location, json.dumps(rows))

    repo.write(old, "// debt target\n")
    suppress(old, 1)
    base = repo.commit()
    repo.move(old, new)
    suppress(new, 1)
    repo.commit()
    checkout = registry.Repository(repo.root)
    source = registry.Source("eslint-bulk", location, registry.DEBT, 894)
    (entry,) = lifecycle.baseline(checkout, source, base)
    assert entry.key == f"{new} no-console"

    suppress(new, 2)
    with pytest.raises(ValueError, match="baseline grew"):
        list(lifecycle.baseline(checkout, source, base))


def test_duplication_inheritance_and_touched_lines(repo, monkeypatch):
    digest = "a" * 64
    source = "".join(f"line_{i} = {i}\n" for i in range(20))
    repo.write(OLD, source)
    base = repo.commit()

    def scan(_repo, revision, *, require_roots=False):
        if revision == base:
            return [], {duplication.Occurrence(OLD, digest, (2, 3))}
        assert require_roots
        fingerprint = (
            digest if (repo.root / NEW).read_text() == source else "b" * 64
        )
        return [], {duplication.Occurrence(NEW, fingerprint, (2, 3))}

    monkeypatch.setattr(duplication, "scan", scan)
    repo.move(OLD, NEW)
    repo.commit()
    assert duplication.check(repo.root, base) == 0
    repo.write(NEW, source.replace("line_1 = 1", "line_1 = 2"))
    repo.commit()
    assert duplication.renamed_paths(repo.root, base) == {OLD: NEW}
    assert duplication.check(repo.root, base) == 1
