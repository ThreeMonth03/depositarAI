"""Test reporting and exceptions for the hosted coverage gate."""

import json
import subprocess
from datetime import date
from io import StringIO

import pytest

from scripts.ci import coverage_gate as gate
from scripts.ci import exception_lifecycle as lifecycle
from scripts.ci import exception_registry as registry

TODAY = date(2026, 12, 19)
PATH = "search/live.py"


@pytest.mark.parametrize(
    ("lines", "missed", "status", "shown"),
    [(0, 0, 0, "N/A"), (5, 1, 0, "80.00%"), (5, 2, 1, "60.00%")],
)
def test_summary_and_status(
    monkeypatch, tmp_path, lines, missed, status, shown
):
    def run(command, *, check):
        assert not check
        assert command[0] == "diff-cover"
        assert command[command.index("--fail-under") + 1] == "80"
        assert command[-1] == f"json:{tmp_path / 'changed.json'}"
        (tmp_path / "changed.json").write_text(
            json.dumps(
                {"total_num_lines": lines, "total_num_violations": missed}
            )
        )
        return subprocess.CompletedProcess(command, status)

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(
        gate.sys, "argv", ["gate", str(tmp_path), "base", "75"]
    )
    monkeypatch.setattr(gate, "active_reviews", lambda *_: {})
    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.main() == status
    assert f"Changed-line coverage: **{shown}**" in summary.read_text()
    assert "Total line coverage: **75%**" in summary.read_text()


def test_review_only_excludes_its_file(monkeypatch, tmp_path):
    entry = registry.Entry(f"42 {PATH}", 913, TODAY)
    monkeypatch.setattr(
        gate, "active_reviews", lambda *_: {PATH: (entry, "Live host only")}
    )

    def report(directory, base, output, *, minimum, excluded=()):
        if output == "changed.json":
            assert minimum == 0
            return 0, {
                "total_num_lines": 5,
                "total_num_violations": 3,
                "src_stats": {PATH: {"violation_lines": [1]}},
            }
        assert minimum == 80
        assert excluded == (PATH,)
        return 1, {"total_num_lines": 4, "total_num_violations": 2}

    monkeypatch.setattr(gate, "diff_report", report)
    summary = StringIO()
    assert gate.gate(tmp_path, "base", "75", "42", TODAY, summary) == 1
    assert (
        f"Coverage exception for `{PATH}` through {TODAY} (#913). "
        "Live host only" in summary.getvalue()
    )
    assert (
        "Changed-line coverage: **50.00%** (2/4 executable changed lines)"
        in (summary.getvalue())
    )
    with pytest.raises(ValueError, match="unused coverage review"):
        gate.apply_reviews(
            summary,
            tmp_path,
            "base",
            {"src_stats": {}},
            {PATH: (entry, "Live host only")},
        )


def test_review_binds_pr_path_blob_and_expiry(monkeypatch, tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    monkeypatch.chdir(tmp_path)
    git("init", "--quiet")
    path = tmp_path / PATH
    path.parent.mkdir()
    path.write_text("checks = 1\n", encoding="utf-8")
    git("add", PATH)
    key = f"42 {PATH}"
    review = {
        "owner": "reviewer",
        "reason": "Live host only",
        "reviewed": "2026-12-18",
        "expires": "2026-12-20",
        "blob": git("hash-object", PATH),
    }
    source = registry.Source(
        "python-coverage",
        registry.REGISTRY,
        registry.TEMPORARY,
        913,
        reviews={key: review},
    )
    monkeypatch.setattr(lifecycle, "load_sources", lambda _: [source])
    assert not gate.active_reviews(None, "41", TODAY)
    assert set(gate.active_reviews(None, "42", TODAY)) == {PATH}
    with pytest.raises(ValueError, match="expired"):
        gate.active_reviews(None, "42", date(2026, 12, 21))
    source.reviews["42 search/*.py"] = review
    with pytest.raises(ValueError, match="blanket"):
        gate.active_reviews(None, "42", TODAY)
    del source.reviews["42 search/*.py"]
    path.write_text("checks = 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="stale coverage source blob"):
        gate.active_reviews(None, "42", TODAY)
