"""Run the offline exception gate in the existing PR unit tier."""

import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import tomllib

from scripts.ci import exception_lifecycle as lifecycle
from scripts.ci import exception_report as weekly

pytestmark = pytest.mark.unit
TODAY = date(2026, 12, 17)


def test_repository_exception_lifecycle():
    base = None
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        base = event["pull_request"]["base"]["sha"]
        assert re.fullmatch(r"[a-f0-9]{40}", base)
    _, errors = lifecycle.collect(
        lifecycle.Repository(lifecycle.ROOT),
        datetime.now(UTC).date(),
        base=base,
    )
    assert not errors, "\n".join(errors)


def test_eslint_baseline_seeds_once_then_only_shrinks(monkeypatch):
    path = "web/eslint-suppressions.json"
    source = lifecycle.Source("eslint-bulk", path, lifecycle.DEBT, 913)
    old = b"{}"
    seed = b'{"src/check.ts": {"complexity": {"count": 1}}}'
    growth = seed.replace(b"1", b"2")
    monkeypatch.setattr(
        lifecycle,
        "ESLINT_ENROLLMENT",
        tuple(hashlib.sha256(data).hexdigest() for data in (old, seed)),
    )
    repo = Mock(spec=lifecycle.Repository)
    repo.paths = {"web/src/check.ts"}
    repo.git.side_effect = [old, lifecycle.ESLINT_PRE_ENROLLMENT_CONFIG]
    repo.read.return_value = seed
    assert len(list(lifecycle.baseline(repo, source, "base"))) == 1

    # A base that has already enabled the gates cannot replay enrollment.
    repo.git.side_effect = [old, b"changed-config"]
    with pytest.raises(ValueError, match="baseline grew"):
        list(lifecycle.baseline(repo, source, "base"))

    repo.git.side_effect = None
    repo.git.return_value = old
    repo.read.return_value = growth
    with pytest.raises(ValueError, match="baseline grew"):
        list(lifecycle.baseline(repo, source, "base"))

    repo.git.return_value = seed
    with pytest.raises(ValueError, match="baseline grew"):
        list(lifecycle.baseline(repo, source, "base"))

    repo.read.return_value = old
    assert not list(lifecycle.baseline(repo, source, "base"))


def test_ruff_suppressions_still_match():
    subprocess.run(
        [
            "ruff",
            "check",
            "--no-cache",
            "--config",
            "ruff.toml",
            "--extend-select",
            "RUF100,PGH004",
            "search",
            "scripts",
            "tests",
            "deploy",
        ],
        cwd=lifecycle.ROOT,
        check=True,
        timeout=30,
    )


def test_globally_ignored_ruff_rules_still_match():
    config = lifecycle.ROOT / "ruff.toml"
    ignored = tomllib.loads(config.read_text())["lint"].get("ignore", [])
    if ignored:
        result = subprocess.run(
            [
                "ruff",
                "check",
                "--config",
                "ruff.toml",
                "--config",
                "lint.ignore = []",
                "--no-cache",
                "--exit-zero",
                "--select",
                ",".join(ignored),
                "--output-format",
                "json",
                "search",
                "scripts",
                "tests",
                "deploy/docker",
            ],
            cwd=lifecycle.ROOT,
            check=True,
            capture_output=True,
            timeout=30,
        )
        observed = {row["code"] for row in json.loads(result.stdout)}
        assert not set(ignored) - observed, "Remove unused global Ruff ignores"


def test_extension_requires_fresh_review():
    original = {
        "reviewed": "2026-12-01",
        "expires": "2026-12-31",
        "reason": "Await upstream fix",
    }
    extended = original | {"expires": "2027-01-05", "reviewed": "2026-12-07"}
    with pytest.raises(ValueError, match="fresh review"):
        lifecycle.check_renewal(extended, original)
    lifecycle.check_renewal(
        extended | {"reason": "Update failed parity"}, original
    )


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"expires": "2026-12-16", "reviewed": "2026-12-01"}, "expired"),
        ({"expires": "2027-01-17"}, "at most 30 days"),
        ({"issue": None}, "tracking Issue"),
        ({"owner": ""}, "owner"),
        ({"reason": " "}, "reason"),
        ({"expires": ""}, "ISO date"),
    ],
)
def test_temporary_requires_current_review(change, error):
    acceptance = {
        "issue": 10,
        "owner": "fixture-reviewer",
        "reason": "Await upstream fix",
        "reviewed": "2026-12-17",
        "expires": "2027-01-16",
    }
    with pytest.raises(ValueError, match=error):
        lifecycle.temporary("test", acceptance | change, TODAY, strict=True)
    assert (
        lifecycle.temporary("test", acceptance, TODAY, strict=True).issue == 10
    )


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)
    return tmp_path


def add(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    subprocess.run(["git", "add", "--", name], cwd=repo, check=True)


def test_temporary_ruff_ignore_requires_exact_current_review(repo):
    path = "tests/fixture.py"
    add(repo, path, "state = {}\n")
    config = '[lint.per-file-ignores]\n"tests/fixture.py" = ["RUF024"]\n'
    add(repo, "ruff.toml", config)
    tracked = lifecycle.Repository(repo)
    key = f"{path} RUF024"
    review = {
        "owner": "fixture-reviewer",
        "reviewed": "2026-12-17",
        "expires": "2027-01-15",
        "reason": "Retirement stack owns this file.",
    }
    source = lifecycle.Source(
        "ruff-temporary",
        "ruff.toml",
        lifecycle.TEMPORARY,
        710,
        reviews={key: review},
    )
    assert list(
        lifecycle.ruff_temporary_entries(tracked, source, TODAY, True, None)
    ) == [lifecycle.Entry(key, 710, date(2027, 1, 15))]
    with pytest.raises(ValueError, match="expired acceptance"):
        list(
            lifecycle.ruff_temporary_entries(
                tracked, source, date(2027, 1, 16), True, None
            )
        )
    add(repo, "ruff.toml", config.replace("RUF024", "RUF"))
    with pytest.raises(ValueError, match="exact Ruff code"):
        list(
            lifecycle.ruff_temporary_entries(
                tracked, source, TODAY, True, None
            )
        )
    add(repo, "ruff.toml", config.replace('"RUF024"', '"RUF012"'))
    with pytest.raises(ValueError, match="review Ruff per-file ignores"):
        list(
            lifecycle.ruff_temporary_entries(
                tracked, source, TODAY, True, None
            )
        )


@pytest.mark.parametrize(
    "selector",
    [
        r"ignore:^.*$:DeprecationWarning:^fixture\.warnings$",
        r"ignore:^Legacy API\.$:Warning:^fixture\.warnings$",
        r"ignore:^Legacy API\.$:DeprecationWarning:fixture\..*",
    ],
)
def test_pytest_warning_review_rejects_blanket_selectors(selector):
    with pytest.raises(ValueError, match="warning"):
        lifecycle.validate_pytest_warning(selector)


def test_pytest_warning_filter_requires_matching_review(repo):
    selector = r"ignore:^Legacy API\.$:DeprecationWarning:^fixture\.warnings$"
    config = (
        "[tool.pytest.ini_options]\n"
        f"filterwarnings = ['error', '{selector}']\n"
    )
    add(repo, "pyproject.toml", config)
    tracked = lifecycle.Repository(repo)
    source = lifecycle.Source(
        "pytest-warnings", "pyproject.toml", lifecycle.TEMPORARY, 913
    )
    with pytest.raises(ValueError, match="match pytest warning filters"):
        list(
            lifecycle.pytest_warning_entries(
                tracked, source, TODAY, True, None
            )
        )
    add(repo, "pyproject.toml", config.replace(f", '{selector}'", ""))
    source.reviews[selector] = {}
    with pytest.raises(ValueError, match="match pytest warning filters"):
        list(
            lifecycle.pytest_warning_entries(
                tracked, source, TODAY, True, None
            )
        )


def test_discover_unknown_file_and_inline_family(repo):
    add(repo, "scripts/ci/example-allowlist.json", "[]")
    add(repo, "script.sh", "# shellcheck disable=SC2086\n")
    tracked = lifecycle.Repository(repo)
    errors = lifecycle.discover(tracked, [], lifecycle.directives(tracked))
    assert len(errors) == 2
    assert any("shellcheck disable" in error for error in errors)
    assert any("example-allowlist.json" in error for error in errors)


def test_zizmor_review_tracks_matching_fingerprints_and_counts(repo):
    path = ".github/workflows/fixture.yml"
    line = "run: make lint # zizmor: ignore[github-env]"
    add(repo, path, f"{line}\n")
    tracked = lifecycle.Repository(repo)
    digest = lifecycle.public_text.line_digest(line)
    key = f"{path} github-env {digest}"
    source = lifecycle.Source(
        "zizmor: ignore", ".", lifecycle.TEMPORARY, 10, reviews={key: 1}
    )
    review = lifecycle.Entry("zizmor", 10, TODAY)
    rows = lifecycle.directives(tracked)[source.name]
    entries = list(lifecycle.zizmor_entries(tracked, source, rows, review))
    assert entries == [lifecycle.Entry(key, 10, TODAY)]
    for changed in ([], rows * 2):
        with pytest.raises(ValueError, match="zizmor fingerprints"):
            list(lifecycle.zizmor_entries(tracked, source, changed, review))


def test_python_audit_registry_rejects_stale_pins(repo):
    add(
        repo,
        "dependencies/uv.lock",
        "[[package]]\n"
        'name = "fixture"\nversion = "1.0"\n'
        'source = {registry = "https://pypi.org/simple"}\n',
    )
    path = "scripts/ci/python-audit-allowlist.json"
    source = lifecycle.Source("python-audit", path, lifecycle.TEMPORARY, 10)
    row = {
        "issue": 10,
        "owner": "fixture-reviewer",
        "reason": "Await upstream fix",
        "reviewed": "2026-12-17",
        "expires": "2027-01-16",
        "packages": [
            {"name": "fixture", "version": "1.0", "advisories": ["CVE-2099-1"]}
        ],
    }
    add(repo, path, json.dumps([row]))
    tracked = lifecycle.Repository(repo)
    entries = list(lifecycle.audit_entries(tracked, source, TODAY, None, True))
    assert entries == [lifecycle.Entry("group 1", 10, date(2027, 1, 16))]
    row["packages"][0]["version"] = "2.0"
    add(repo, path, json.dumps([row]))
    with pytest.raises(ValueError, match="stale Python audit pin"):
        list(lifecycle.audit_entries(tracked, source, TODAY, None, True))


def test_blanket_and_stale_targets_fail_closed():
    group = {
        "images": ["fixture"],
        "packages": [
            {
                "type": "alpine",
                "name": "example",
                "version": "1.0",
                "advisories": ["CVE-2099-1234"],
            }
        ],
    }
    assert len(lifecycle.package_group(group, {"fixture"})) == 1
    with pytest.raises(ValueError, match="stale"):
        lifecycle.package_group(group, {"replacement"})
    for pattern in ("*", "", "exam*"):
        group["packages"][0]["name"] = pattern
        with pytest.raises(ValueError, match="blanket or empty"):
            lifecycle.package_group(group, {"fixture"})


def test_stale_public_text_review(repo):
    key = lifecycle.public_text.line_digest("Different line")
    baseline = ".github/security/public-text-reviewed.json"
    add(repo, "fixture.txt", "Synthetic fixture.\n")
    add(
        repo,
        baseline,
        json.dumps(
            {
                "Synthetic metadata": {"fixture.txt": {"host_port": [key]}},
            }
        ),
    )
    source = lifecycle.Source(
        "public-text", baseline, lifecycle.FALSE_POSITIVE, 10
    )
    with pytest.raises(ValueError, match="stale public-text review"):
        list(lifecycle.public_text_entries(lifecycle.Repository(repo), source))


def test_weekly_report_against_recorded_issue_responses():
    fixture = json.loads(
        Path(__file__)
        .with_name("fixtures")
        .joinpath("weekly_issue.json")
        .read_text()
    )
    current = weekly.rolling_issue(fixture["issue_pages"])
    assert current["number"] == 77
    previous = weekly.previous_counts(current["body"])
    states = {
        int(key): val["state"] for key, val in fixture["tracking"].items()
    }
    pending = lifecycle.Source("pending", ".", lifecycle.TEMPORARY, 10)
    layout = lifecycle.Source("layout", ".", lifecycle.DEBT, 11)
    entries = (
        lifecycle.Entry("expires soon", 10, TODAY + timedelta(days=14)),
        lifecycle.Entry("later", 11, TODAY + timedelta(days=15)),
        lifecycle.Entry("expired", 10, TODAY - timedelta(days=1)),
    )
    report = weekly.render(
        {
            "pending": (pending, entries),
            "layout": (layout, (lifecycle.Entry("fixture", 11),)),
        },
        states,
        previous,
        TODAY,
    )
    assert "expires soon (#10)" in report
    assert "expired (#10)" in report
    assert "later" not in report
    assert "2 tracked entries in closed #10" in report
    assert "`layout` · 1 (-2 since last report)" in report
    assert weekly.issue_change(None, report) == (
        "POST",
        "",
        {"title": weekly.TITLE, "body": report},
    )
    assert weekly.issue_change(current, report) == (
        "PATCH",
        "/77",
        {"body": report, "state": "open"},
    )
