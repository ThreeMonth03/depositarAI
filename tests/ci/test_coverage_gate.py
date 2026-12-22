"""Test reporting and exceptions for the shared coverage gate."""

import json
import os
import subprocess
from datetime import date
from io import StringIO
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts.ci import coverage_gate as gate
from scripts.ci import exception_lifecycle as lifecycle
from scripts.ci import exception_registry as registry
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.integration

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


def test_gate_rejects_include_without_matching_file(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.chdir(tmp_path)
    Path("scripts/ci").mkdir(parents=True)
    Path("scripts/ci/live.py").touch()
    Path("search/empty.py").mkdir(parents=True)
    monkeypatch.setattr(
        gate.sys, "argv", ["gate", str(tmp_path), "base", "75", "--local"]
    )
    assert gate.main() == 1
    assert (
        "Coverage include 'search/**/*.py' matches no file"
        in capsys.readouterr().err
    )
    Path("search/top_level.py").touch()
    gate.require_coverage_sources()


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


def test_local_report_combines_bound_shards_and_returns_gate_status(tmp_path):
    base = "a" * 40
    tree = "b" * 40
    script = repository_root() / "scripts/ci/report-python-coverage.sh"
    shards = [
        tmp_path / f"local-{lane}"
        for lane in (
            "core-host",
            "core-host-api",
            "core-host-contracts",
            "k3s-offline",
        )
    ]
    for shard in shards:
        shard.mkdir(parents=True, exist_ok=True)
        (shard / "source").write_text(f"{base}\n{tree}\n")
        (shard / "coverage.test").touch()

    fake_git = tmp_path / "git"
    fake_git.write_text(
        f'#!/bin/bash\nif [[ "$1" = rev-parse ]]; then echo {base}; fi\n'
        f"if [[ $# = 3 ]]; then echo {tree}; fi\nexit 0\n"
    )
    fake_python = tmp_path / "python3"
    fake_python.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$*" >> "$RUNNER_TEMP/calls"\n'
        'case "$*" in *"report --format=total") echo 61;;'
        ' *"scripts.ci.coverage_gate"*) exit 1;; esac\n'
    )
    fake_git.chmod(0o700)
    fake_python.chmod(0o700)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "BASE_SHA": base,
        "CI_HEAD_SHA": base,
        "GITHUB_SHA": base,
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "CI_COVERAGE_SHARDS": "\n".join(map(str, shards)),
    }
    args = ["bash", str(script), "--local"]
    assert subprocess.run(args, env=env, check=False).returncode == 1
    report = tmp_path / "python-coverage-report"
    combine, xml, total, run_gate = (
        (tmp_path / "calls").read_text().splitlines()
    )
    assert combine.split() == ["-m", "coverage", "combine", *map(str, shards)]
    assert xml == f"-m coverage xml -o {report / 'cobertura.xml'}"
    assert total == "-m coverage report --format=total"
    assert run_gate.split() == [
        "-B",
        "-m",
        "scripts.ci.coverage_gate",
        str(report),
        base,
        "61",
        "--local",
    ]
    assert (tmp_path / "output").read_text() == "cobertura=true\n"

    (shards[0] / "source").write_text(f"{base}\n{'c' * 40}\n")
    (tmp_path / "calls").unlink()
    assert subprocess.run(args, env=env, check=False).returncode == 1
    assert not (tmp_path / "calls").exists()


def test_local_gate_omits_uncovered_lines_bound_to_docker_lane(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.chdir(tmp_path)
    Path("scripts/ci").mkdir(parents=True)
    Path("scripts/ci/live.py").touch()
    monkeypatch.setattr(
        gate,
        "manifest",
        lambda _: {
            "docker": {
                "container": True,
                "coverage_exclusions": [
                    {
                        "path": "search/model.py",
                        "blob": "same",
                        "lines": [1, 2],
                    },
                    {"path": "search/stale.py", "blob": "stale", "lines": [1]},
                ],
            },
            "offline": {
                "container": False,
                "coverage_exclusions": [
                    {"path": "search/other.py", "blob": "same", "lines": [1]}
                ],
            },
        },
    )
    monkeypatch.setattr(
        gate.subprocess, "check_output", lambda *_, **_options: "same\n"
    )
    Path("search").mkdir()
    cobertura = ElementTree.Element("coverage")
    ElementTree.SubElement(cobertura, "class", filename="search/model.py")
    for name in ("model", "stale", "other"):
        path = Path(f"search/{name}.py")
        path.touch()
        source = ElementTree.SubElement(cobertura, "class", filename=str(path))
        lines = ElementTree.SubElement(source, "lines")
        for number, hits in [(1, "0"), (2, "1"), (3, "0")]:
            ElementTree.SubElement(
                lines, "line", number=str(number), hits=hits
            )
    xml = tmp_path / "cobertura.xml"
    ElementTree.ElementTree(cobertura).write(xml)

    def diff_report(directory, base, output, *, minimum):
        assert directory == tmp_path
        assert base == "base"
        assert minimum == 80
        assert output == "changed.json"
        files = {
            source.attrib["filename"]: [
                line.attrib["number"] for line in source.iterfind("lines/line")
            ]
            for source in ElementTree.parse(xml).iterfind("class")
        }
        assert files == {
            "search/model.py": ["2", "3"],
            "search/stale.py": ["1", "2", "3"],
            "search/other.py": ["1", "2", "3"],
        }
        return 1, {"total_num_lines": 8, "total_num_violations": 5}

    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setattr(
        gate.sys,
        "argv",
        ["gate", str(tmp_path), "base", "61", "--local"],
    )
    monkeypatch.setattr(gate, "active_reviews", lambda *_: {})
    monkeypatch.setattr(gate, "diff_report", diff_report)
    assert gate.main() == 1
    output = capsys.readouterr().out
    assert "Hosted-only lines excluded in `search/model.py`" in output
    assert "Changed-line coverage: **37.50%**" in output
