"""Exercise shrink-only baselines across test file moves."""

import json
import subprocess
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci import (
    duplication,
    install_policy,
    programs_in_strings,
    python_size,
)
from scripts.ci import exception_lifecycle as lifecycle
from scripts.ci import exception_registry as registry
from tests.ci.test_programs_in_strings import PYTHON, baseline, python_source
from tests.ci.test_python_gates import nested_function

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


def test_python_size_inherits_ceiling_and_rejects_function_growth(repo):
    name = "cognitive-complexity"
    gate = replace(
        python_size.GATES[name],
        limit=10,
        measure=lambda _path, source: {"calculate": source.count("if value:")},
    )
    location = python_size.baseline_path(name)
    for root in ("search", "scripts", "deploy"):
        repo.write(f"{root}/scope.py", "# scope\n")
    source = nested_function(12)
    repo.write(OLD, source)
    score = gate.measure(OLD, source)

    def set_baseline(path):
        repo.write(
            location,
            json.dumps(
                {
                    "kind": "debt baseline",
                    "tracking_issue": 913,
                    "entries": {path: score},
                }
            ),
        )

    set_baseline(OLD)
    base = repo.commit()
    repo.move(OLD, NEW)
    set_baseline(NEW)
    repo.commit()
    assert list(python_size.violations(repo.root, base, name, gate)) == []

    repo.write(NEW, nested_function(13))
    repo.commit()
    assert duplication.renamed_paths(repo.root, base) == {OLD: NEW}
    (error,) = python_size.violations(repo.root, base, name, gate)
    assert f"{NEW!r} calculate" in error
    assert f"limit {score['calculate']}" in error


def test_programs_in_strings_inherits_fingerprint_only(repo):
    source = python_source(PYTHON)
    (original,) = programs_in_strings.python_strings(OLD, source)
    repo.write(OLD, source)
    repo.write(programs_in_strings.BASELINE, baseline(original).decode())
    base = repo.commit()
    repo.move(OLD, NEW)
    (moved,) = programs_in_strings.python_strings(NEW, source)
    repo.write(programs_in_strings.BASELINE, baseline(moved).decode())
    repo.commit()
    listed = programs_in_strings.read_baseline(
        (repo.root / programs_in_strings.BASELINE).read_bytes()
    )
    previous = programs_in_strings.inherited(repo.root, base, listed)
    assert programs_in_strings.ratchet([moved], listed, previous) == []

    (changed,) = programs_in_strings.python_strings(
        NEW, python_source(PYTHON.replace("value_0 = 0", "value_0 = 20"))
    )
    assert (
        "extract to a real file"
        in programs_in_strings.ratchet([changed], listed, previous)[0]
    )


def test_install_sites_inherit_count_and_reject_added_call(repo):
    old = "tests/unit/ci/fixture.sh"
    new = "tests/ci/fixture.sh"
    npm = "npm"
    call = f"{npm} ci\n"
    (probe,) = install_policy.scan(old, call)
    site, _ = probe
    repo.write(old, call)

    def set_baseline(path):
        repo.write(
            install_policy.BASELINE,
            json.dumps(
                {
                    "version": install_policy.BASELINE_VERSION,
                    "sites": [[path, site.command, site.fingerprint, 1, 1]],
                }
            ),
        )

    set_baseline(old)
    base = repo.commit()
    repo.move(old, new)
    set_baseline(new)
    repo.commit()
    assert list(install_policy.repository_errors(repo.root, base)) == []

    repo.write(new, call * 2)
    repo.commit()
    (error,) = install_policy.repository_errors(repo.root, base)
    assert f"{new}:2: direct npm command" in error


def test_exception_lifecycle_rejects_baseline_growth_after_rename(repo):
    location = Path("scripts/ci/jscpd/baseline.json")
    digest = "a" * 64
    repo.write(OLD, "# debt target\n")
    repo.write(location, json.dumps({OLD: {digest: 1}}))
    base = repo.commit()
    repo.move(OLD, NEW)
    repo.write(location, json.dumps({NEW: {digest: 1}}))
    repo.commit()
    checkout = registry.Repository(repo.root)
    source = registry.Source("jscpd", location.as_posix(), "baseline", 913)
    (entry,) = lifecycle.baseline(checkout, source, base)
    assert entry.key == f"{NEW} {digest}"

    repo.write(location, json.dumps({NEW: {digest: 2}}))
    with pytest.raises(ValueError, match="baseline grew"):
        list(lifecycle.baseline(checkout, source, base))


@pytest.mark.parametrize("has_baseline", [True, False])
def test_duplication_inheritance_and_touched_lines(
    repo, monkeypatch, has_baseline
):
    digest = "a" * 64
    old = "search/tests/test_example.py"
    original = duplication.Occurrence(old, digest, (2, 3))
    source = "".join(f"line_{i} = {i}\n" for i in range(20))
    repo.write(old, source)
    if has_baseline:
        repo.write(duplication.BASELINE, json.dumps({}))
    base = repo.commit()

    def scan(_repo, revision, *, require_roots=False, legacy=False):
        if revision == base:
            assert legacy
            return [], {original}
        assert require_roots
        fingerprint = (
            digest if (repo.root / NEW).read_text() == source else "b" * 64
        )
        clone = duplication.Occurrence(NEW, fingerprint, (2, 3))
        return [], {clone}

    monkeypatch.setattr(duplication, "scan", scan)
    repo.move(old, NEW)
    repo.write(duplication.BASELINE, json.dumps({NEW: {digest: 1}}))
    repo.commit()
    assert duplication.check(repo.root, base, prune=False) == 0
    repo.write(NEW, source.replace("line_1 = 1", "line_1 = 2"))
    repo.commit()
    assert duplication.renamed_paths(repo.root, base) == {old: NEW}
    assert duplication.check(repo.root, base, prune=False) == 1


def test_untouched_duplication_baseline(tmp_path, monkeypatch):
    replies = iter((b"object", b"{}"))
    monkeypatch.setattr(duplication, "git", lambda *args: next(replies))
    assert duplication.base_occurrences(
        tmp_path, "base", Counter(), False, {}
    ) == (Counter(), set())
