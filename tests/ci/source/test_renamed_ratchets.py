"""Exercise the change-based checks across file moves."""

import json
from datetime import date

import pytest

from scripts.ci.source import duplication, install_policy, programs_in_strings
from scripts.ci.source import exception_lifecycle as lifecycle
from scripts.ci.source import exception_registry as registry
from tests.support.git_repository import GitRepository

OLD = "tests/unit/test_example.py"
NEW = "tests/ci/test_example.py"


@pytest.fixture
def repo(tmp_path):
    return GitRepository(tmp_path)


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
    run = registry.Run(registry.Repository(repo.root), date.max, base)
    source = registry.Source("eslint-bulk", location, registry.DEBT, 894)
    (entry,) = lifecycle.baseline(run, source)
    assert entry.key == f"{new} no-console"

    suppress(new, 2)
    with pytest.raises(ValueError, match="baseline grew"):
        list(lifecycle.baseline(run, source))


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
