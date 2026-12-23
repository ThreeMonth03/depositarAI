"""Run the offline exception gate in the existing PR unit tier."""

import json
import os
import re
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import tomllib

from scripts.ci import exception_debt
from scripts.ci import exception_lifecycle as lifecycle
from scripts.ci import exception_registry as registry
from scripts.ci import exception_report as weekly

TODAY = date(2026, 12, 17)


def test_repository_exception_lifecycle():
    base = None
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        base = event["pull_request"]["base"]["sha"]
        assert re.fullmatch(r"[a-f0-9]{40}", base)
    _, errors = lifecycle.collect(
        registry.Repository(registry.ROOT),
        datetime.now(UTC).date(),
        base=base,
    )
    assert not errors, "\n".join(errors)


def test_eslint_baseline_grows_only_from_the_previous_config():
    path = "web/eslint-suppressions.json"
    source = registry.Source("eslint-bulk", path, registry.DEBT, 913)
    entry = {"complexity": {"count": 1}}
    outside, inside = "../scripts/smoke.cjs", "src/page.ts"

    def check(config, current, previous):
        repo = Mock(spec=registry.Repository, root=registry.ROOT)
        repo.paths = {"scripts/smoke.cjs", "web/src/page.ts"}
        repo.read.return_value = json.dumps(current).encode()
        repo.git.side_effect = [json.dumps(previous).encode(), config]
        with patch.object(lifecycle, "renamed_paths", return_value={}):
            return list(lifecycle.baseline(repo, source, "base"))

    line = "100644 blob {}\tweb/eslint.config.js\n"
    before = line.format(exception_debt.ESLINT_BEFORE_ENROLLMENT).encode()
    assert check(before, {outside: entry}, {})
    assert not check(before, {}, {inside: entry})
    for config, current in (
        (line.format("merged-config").encode(), {outside: entry}),
        (b"", {outside: entry}),
        (before, {inside: entry}),
    ):
        with pytest.raises(ValueError, match="baseline grew"):
            check(config, current, {})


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
        cwd=registry.ROOT,
        check=True,
        timeout=30,
    )


def test_ruff_file_exceptions_still_match():
    config = tomllib.loads((registry.ROOT / "ruff.toml").read_text())
    for path, rules in config["lint"]["per-file-ignores"].items():
        result = subprocess.run(
            [
                "ruff",
                "check",
                "--no-cache",
                "--config",
                "ruff.toml",
                "--config",
                "lint.per-file-ignores = {}",
                "--select",
                ",".join(rules),
                "--output-format",
                "json",
                "--exit-zero",
                path.removesuffix("/**"),
            ],
            cwd=registry.ROOT,
            check=True,
            capture_output=True,
            timeout=30,
        )
        observed = {row["code"] for row in json.loads(result.stdout)}
        assert observed == set(rules), f"Remove unused exceptions for {path}"


def test_extension_requires_fresh_review():
    original = {
        "reviewed": "2026-12-01",
        "expires": "2026-12-31",
        "reason": "Await upstream fix",
    }
    extended = original | {"expires": "2027-01-05", "reviewed": "2026-12-07"}
    with pytest.raises(ValueError, match="fresh review"):
        registry.check_renewal(extended, original)
    registry.check_renewal(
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
        registry.temporary("test", acceptance | change, TODAY, strict=True)
    assert (
        registry.temporary("test", acceptance, TODAY, strict=True).issue == 10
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


def test_ruff_exception_needs_a_reason_and_an_exact_scope(repo):
    for path in ("tests/fixture.py", "conftest.py", "tests/[ab].py"):
        add(repo, path, "state = {}\n")

    def check(lint, *reviews, top=""):
        add(repo, "ruff.toml", f"{top}\n[lint]\n{lint}\n")
        source = registry.Source(
            "ruff",
            "ruff.toml",
            registry.POLICY,
            913,
            reviews=dict.fromkeys(reviews, "Fixture reason."),
        )
        return list(lifecycle.ruff_entries(registry.Repository(repo), source))

    ignores = 'per-file-ignores = {{"{}" = ["{}"]}}'.format
    for path, rule in (("tests/fixture.py", "RUF024"), ("tests/**", "B023")):
        key = f"{path} {rule}"
        assert check(ignores(path, rule), key) == [registry.Entry(key, 913)]
    for path, rule in (
        ("tests/**", "F821"),
        ("tests/**", "RUF024"),
        ("search/**", "B023"),
        # These patterns also match other files.
        ("conftest.py", "RUF024"),
        ("tests/[ab].py", "RUF024"),
    ):
        with pytest.raises(ValueError, match="name one tracked file"):
            check(ignores(path, rule), f"{path} {rule}")
    for top in (
        'extend-exclude = ["search"]',
        '[format]\nexclude = ["search"]',
    ):
        with pytest.raises(ValueError, match="check every file"):
            check("per-file-ignores = {}", top=top)
    fixture = "tests/fixture.py"
    for lint, reviews, message in (
        (ignores(fixture, "RUF024"), (), "give a reason"),
        ("per-file-ignores = {}", (f"{fixture} RUF024",), "give a reason"),
        (ignores(fixture, "RUF"), (f"{fixture} RUF",), "exact Ruff code"),
        ('ignore = ["E501"]', (), "select exact Ruff rules"),
        ("isort = {force-sort-within-sections = true}", (), "select exact"),
    ):
        with pytest.raises(ValueError, match=message):
            check(lint, *reviews)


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
    tracked = registry.Repository(repo)
    source = registry.Source(
        "pytest-warnings", "pyproject.toml", registry.TEMPORARY, 913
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
    add(repo, "script.sh", "# shellcheck shell=dash disable=SC2086\n")
    tracked = registry.Repository(repo)
    errors = registry.discover(tracked, [], lifecycle.directives(tracked))
    assert len(errors) == 2
    assert any("shellcheck" in error for error in errors)
    assert any("example-allowlist.json" in error for error in errors)


@pytest.mark.parametrize(
    ("family", "path", "text", "rule", "line"),
    [
        ("noqa", "tests/a.pyi", "import os  # noqa: F401\n", "F401", 0),
        ("noqa", "tests/a.pyw", "import os  # noqa: F401\n", "F401", 0),
        (
            "shellcheck",
            "a.sh",
            "# shellcheck shell=dash disable=SC2086\n\nls $1\n",
            "SC2086",
            0,
        ),
        (
            "shellcheck",
            "b.sh",
            "# shellcheck disable=SC2086\nls $1\n",
            "SC2086",
            1,
        ),
    ],
)
def test_inline_exception_needs_a_review(repo, family, path, text, rule, line):
    add(repo, path, text)
    tracked = registry.Repository(repo)
    rows = lifecycle.directives(tracked)[family]
    digest = lifecycle.public_text.line_digest(text.splitlines()[line])
    key = f"{path} {rule} {digest}"
    source = registry.Source(family, ".", registry.POLICY, 913)
    with pytest.raises(ValueError, match="record a reason"):
        list(lifecycle.inline_entries(tracked, source, rows))
    source.reviews[key] = "Fixture reason."
    assert list(lifecycle.inline_entries(tracked, source, rows)) == [
        registry.Entry(key, 913)
    ]


def test_zizmor_review_tracks_matching_fingerprints_and_counts(repo):
    path = ".github/workflows/fixture.yml"
    line = "run: make lint # zizmor: ignore[github-env]"
    add(repo, path, f"{line}\n")
    tracked = registry.Repository(repo)
    digest = lifecycle.public_text.line_digest(line)
    key = f"{path} github-env {digest}"
    source = registry.Source(
        "zizmor: ignore", ".", registry.TEMPORARY, 10, reviews={key: 1}
    )
    review = registry.Entry("zizmor", 10, TODAY)
    rows = lifecycle.directives(tracked)[source.name]
    entries = list(lifecycle.zizmor_entries(tracked, source, rows, review))
    assert entries == [registry.Entry(key, 10, TODAY)]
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
    source = registry.Source("python-audit", path, registry.TEMPORARY, 10)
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
    tracked = registry.Repository(repo)
    entries = list(lifecycle.audit_entries(tracked, source, TODAY, None, True))
    assert entries == [registry.Entry("group 1", 10, date(2027, 1, 16))]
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
    source = registry.Source(
        "public-text", baseline, registry.FALSE_POSITIVE, 10
    )
    with pytest.raises(ValueError, match="stale public-text review"):
        list(lifecycle.public_text_entries(registry.Repository(repo), source))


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
    pending = registry.Source("pending", ".", registry.TEMPORARY, 10)
    layout = registry.Source("layout", ".", registry.DEBT, 11)
    entries = (
        registry.Entry("expires soon", 10, TODAY + timedelta(days=14)),
        registry.Entry("later", 11, TODAY + timedelta(days=15)),
        registry.Entry("expired", 10, TODAY - timedelta(days=1)),
    )
    report = weekly.render(
        {
            "pending": (pending, entries),
            "layout": (layout, (registry.Entry("fixture", 11),)),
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
