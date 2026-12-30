"""Check that every exception from a check still has a reason and a use."""

import json
import os
import re
import subprocess
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from textwrap import indent
from unittest import mock

import pytest
import tomllib
import yaml

from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json
from scripts.ci.images import container_inventory
from scripts.ci.source import exception_list

ROOT = repository_root()
TODAY = datetime.now(UTC).date()
CONTAINER_LIST = "scripts/ci/images/container-allowlist.json"
LISTS = (
    CONTAINER_LIST,
    "scripts/ci/images/chart-config-allowlist.json",
    "scripts/ci/images/python-lock-allowlist.json",
    "scripts/ci/source/python-audit-allowlist.json",
)
ESLINT_LIST = "web/eslint-suppressions.json"
DEPENDABOT = ".github/dependabot.yml"
PUBLIC_TEXT = ".github/security/public-text.toml"
OLD_FINDINGS = ".gitleaksignore"
# These stay behind on purpose. The comment beside each hold says why.
HELD_FOR_GOOD = {
    "@types/node",
    "astral-sh/uv",
    "eclipse-temurin",
    "nginx",
    "node",
    "python",
    "redis",
    "ubuntu",
}
# A line with an end date, and the comment lines right above it.
REVIEW = re.compile(
    r"(?P<reason>(?:^ *#.*\n)*^.*)Review by (?P<day>\d{4}-\d\d-\d\d)", re.M
)


def git(*command):
    return subprocess.run(
        ["git", *command], cwd=ROOT, check=True, capture_output=True
    ).stdout.decode()


def base():
    """Name the commit where this branch left its target branch."""
    target = os.environ.get("BASE_SHA") or "refs/remotes/origin/main"
    return git("merge-base", target, "HEAD").strip()


def at_base(path):
    """Read a file there. Only a file that didn't exist yet is empty."""
    commit = base()
    if not git("ls-tree", commit, "--", path):
        return ""
    return git("show", f"{commit}:{path}")


def untouched(entry, old):
    """A pull request answers only for the dates that it changes."""
    return entry in old and not exception_list.today()


def group_errors(path, old_groups, today):
    """Check the reviews of one list of security exceptions."""
    text = (ROOT / path).read_text()
    lines = [
        number
        for number, line in enumerate(text.splitlines(), 1)
        if line.lstrip().startswith('"expires":')
    ]
    old = {row["reason"]: row["expires"] for row in old_groups}
    for line, group in zip(lines, strict_json(text.encode()), strict=True):
        place = f"{path}:{line}"
        if untouched(group, old_groups):
            continue
        try:
            expires = exception_list.review_expiry(place, group)
        except ValueError as error:
            yield str(error)
            continue
        if expires <= today:
            yield f"{place} expired on {expires}. Fix or renew it."
        if date.fromisoformat(group["reviewed"]) > today:
            yield f"{place} was reviewed after today."
        if group["expires"] > old.get(group["reason"], group["expires"]):
            yield f"{place} needs a new reason for its new end date."


def comment_errors(path, old_text, today):
    """Check the end dates in the comments of one file."""
    old = {row["reason"]: row["day"] for row in REVIEW.finditer(old_text)}
    text = (ROOT / path).read_text()
    for row in REVIEW.finditer(text):
        line = text.count("\n", 0, row.end()) + 1
        place = f"{path}:{line}"
        day = row["day"]
        if untouched((row["reason"], day), old.items()):
            continue
        left = date.fromisoformat(day) - today
        if left <= timedelta(0):
            yield f"{place} expired on {day}. Fix or renew it."
        elif left > timedelta(30):
            yield f"{place} needs an end date within 30 days."
        if day > old.get(row["reason"], day):
            yield f"{place} needs a new reason for its new end date."


def hold_errors(text):
    """Check the updates that Dependabot leaves out."""
    updates = yaml.safe_load(text)["updates"]
    holds = [hold for update in updates for hold in update.get("ignore", [])]
    above = re.findall(r"^(.*)\n *- dependency-name:", text, re.M)
    for hold, comment in zip(holds, above, strict=True):
        name = hold["dependency-name"]
        if not re.match(r" *#.*\w", comment):
            yield f"{DEPENDABOT}: {name} needs a reason above it."
        if "*" in str(hold) or not hold.keys() & {"versions", "update-types"}:
            yield f"{DEPENDABOT}: {name} must say which updates it leaves out."
        if name not in HELD_FOR_GOOD and not REVIEW.search(comment):
            yield f"{DEPENDABOT}: {name} needs an end date above it."


def leak_errors(public_text, old_findings):
    """Check the public values and the old findings of Gitleaks."""
    for rule in tomllib.loads(public_text)["rules"]:
        for group in rule.get("allowlists", []):
            if not group.get("description", "").strip():
                yield (
                    f"{PUBLIC_TEXT}: a group of {rule['id']} needs a "
                    f"description with the reason: {group}"
                )
    # One comment can stand above several findings.
    unexplained = r"^\W*\n([0-9a-f]{40}:.*)"
    for finding in re.findall(unexplained, f"\n{old_findings}", re.M):
        yield f"{OLD_FINDINGS}: {finding} needs a reason above it."


def test_exceptions_have_a_current_review():
    errors = ["These exceptions need a review:"]
    for path in LISTS:
        old_groups = json.loads(at_base(path) or "[]")
        errors += group_errors(path, old_groups, TODAY)
    for path in git("ls-files", ".github", "*.toml", "*.y*ml").splitlines():
        errors += comment_errors(path, at_base(path), TODAY)
    errors += hold_errors((ROOT / DEPENDABOT).read_text())
    leaks = (PUBLIC_TEXT, OLD_FINDINGS)
    errors += leak_errors(*((ROOT / path).read_text() for path in leaks))
    if len(errors) > 1:
        pytest.fail("\n".join(errors), pytrace=False)


def test_a_failed_reading_is_no_new_file(monkeypatch):
    assert at_base("no/such/file") == ""
    assert at_base(DEPENDABOT)
    run = subprocess.run

    def broken(command, **options):
        return run(["false"] if "show" in command else command, **options)

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(subprocess.CalledProcessError):
        at_base(DEPENDABOT)


REVIEWED = {
    "owner": "owner",
    "reviewed": "2026-12-01",
    "expires": "2026-12-20",
    "reason": "No fixed release yet.",
}


@pytest.fixture(params=["pull_request", "schedule"])
def event(request, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", request.param)
    return request.param


def test_a_review_expires_and_a_renewal_needs_a_new_reason(tmp_path, event):
    old = REVIEWED
    renewed = {**old, "reviewed": "2026-12-19", "expires": "2027-01-10"}
    again = {**renewed, "reason": "Release 2.1 has no fix either."}
    path = tmp_path / "list.json"

    def errors(group):
        path.write_text(json.dumps([group], indent=2))
        return list(group_errors(path, [old], date(2026, 12, 20)))

    expired = [f"{path}:5 expired on 2026-12-20. Fix or renew it."]
    assert errors(old) == (expired if event == "schedule" else [])
    assert errors({**old, "packages": []}) == expired
    assert not errors(again)
    assert errors(renewed) == [
        f"{path}:5 needs a new reason for its new end date."
    ]
    assert errors({**again, "owner": ""})
    assert errors({**again, "expires": "2027-01-19"})
    assert errors({**again, "reviewed": "2026-12-21"})


def test_scans_forget_an_expired_exception_on_main(tmp_path, event, capsys):
    path = tmp_path / "list.json"
    current = {**REVIEWED, "expires": "2026-12-21", "key": "b"}
    path.write_text(json.dumps([{**REVIEWED, "key": "a"}, current]))

    class Day(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026, 12, 20, tzinfo=tz)

    with mock.patch.object(exception_list, "datetime", Day):
        listed = exception_list.read(path, lambda group: [(group["key"], "")])
    assert listed == {("a", ""): event == "pull_request", ("b", ""): True}
    error = capsys.readouterr().err
    assert ("group 1 expired on 2026-12-20." in error) == (event == "schedule")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"reason": " "}, "needs an owner and a reason"),
        ({"owner": "two words"}, "needs an owner and a reason"),
        ({"expires": "tomorrow"}, "Invalid isoformat"),
        ({"expires": "20261220"}, "isn't a date like"),
        ({"expires": "2027-01-01"}, "within 30 days"),
        ({"expires": "2026-12-01"}, "within 30 days"),
        ({"keys": [("lib", ""), ("lib", "")]}, r"repeats \('lib', ''\)"),
        ({"keys": [(" ", "")]}, "needs an exact finding"),
        ({"keys": [("lib", None)]}, "needs an exact finding"),
    ],
)
def test_a_list_with_a_wrong_group_is_refused(tmp_path, change, message):
    group = {**REVIEWED, "keys": [("lib", "")], **change}
    path = tmp_path / "list.json"
    path.write_text(json.dumps([group]))
    with pytest.raises(ValueError, match=message):
        exception_list.read(path, lambda group: map(tuple, group["keys"]))
    path.write_text('[{"owner": "a", "owner": "b"}]')
    with pytest.raises(ValueError, match="duplicate JSON key"):
        exception_list.read(path, lambda group: ())


def test_a_date_in_a_comment_ends_on_that_day(tmp_path, event):
    path = tmp_path / "ci.yml"
    old = "a: 1\n# No fix\n# yet. Review by 2026-12-20.\n"

    def errors(text, day):
        path.write_text(text)
        return list(comment_errors(path, old, date(2026, 12, day)))

    assert not errors(old, 19)
    expired = [f"{path}:3 expired on 2026-12-20. Fix or renew it."]
    assert errors(old, 20) == (expired if event == "schedule" else [])
    assert errors(old.replace("No fix", "2.1 has no fix"), 20) == expired
    renewed = old.replace("2026-12-20", "2027-01-18")
    assert errors(renewed, 19) == [
        f"{path}:3 needs a new reason for its new end date."
    ]
    assert not errors(renewed.replace("No fix", "2.1 has no fix"), 19)
    assert len(errors(renewed.replace("No fix", "2.1 has no fix"), 18)) == 1


@pytest.mark.parametrize(
    ("hold", "errors"),
    [
        ("# Too new.\n- dependency-name: node\n  update-types: [a]", 0),
        ("# Review by 2027-01-22.\n- dependency-name: a\n  versions: [b]", 0),
        ("# Too new.\n- dependency-name: a\n  update-types: [b]", 1),
        ("\n- dependency-name: node\n  update-types: [a]", 1),
        ("#\n- dependency-name: node\n  update-types: [a]", 1),
        ("# Too new.\n- dependency-name: node", 1),
        ("# Too new.\n- dependency-name: node\n  versions: ['*']", 1),
    ],
)
def test_a_hold_has_a_reason_a_limit_and_an_end_date(hold, errors):
    text = "updates:\n- ignore:\n" + indent(hold, "  ")
    assert len(list(hold_errors(text))) == errors


@pytest.mark.parametrize(
    ("description", "comment", "errors"),
    [
        ('description = "Made-up."', "# The name of an argument.", 0),
        ("", "", 2),
        ('description = " "', "#", 2),
        ('description = "Made-up."', "# This is about nothing.\n", 1),
    ],
)
def test_each_leak_exception_has_a_reason(description, comment, errors):
    rules = "[[rules]]\nid = 'email'\n[[rules.allowlists]]\n" + description
    finding = "a" * 40 + ":file.py:generic-api-key:"
    findings = f"{comment}\n{finding}1\n{finding}2\n"
    assert len(list(leak_errors(rules, findings))) == errors


def test_container_exceptions_name_images_that_we_ship():
    shipped = {row["name"] for row in container_inventory.inventory()}
    groups = json.loads((ROOT / CONTAINER_LIST).read_text())
    assert shipped >= {name for group in groups for name in group["images"]}


def test_ruff_file_exceptions_are_narrow_and_still_match():
    lint = tomllib.loads((ROOT / "ruff.toml").read_text())["lint"]
    previous = tomllib.loads(at_base("ruff.toml"))["lint"]["per-file-ignores"]
    # Only the first rollout can introduce the list, even if it later empties.
    established = "ANN001" in at_base(".pre-commit-config.yaml")
    for path, rules in lint["per-file-ignores"].items():
        if established and "ANN001" in rules:
            assert "ANN001" in previous.get(path, ()), path
        assert path == "tests/**" or (ROOT / path).is_file()
        command = ["ruff", "check", "--no-cache", "--config", "ruff.toml"]
        command += ["--config", "lint.per-file-ignores = {}", "--exit-zero"]
        command += ["--select", ",".join(rules), "--output-format", "json"]
        report = subprocess.check_output(
            [*command, path.removesuffix("/**")], cwd=ROOT
        )
        assert {row["code"] for row in json.loads(report)} == set(rules), path


def test_ignored_paths_exist():
    web = ROOT / "web"
    eslint = (web / "eslint.config.js").read_text()
    ignored = [
        (ROOT, yaml.safe_load((ROOT / ".yamllint.yml").read_text())["ignore"]),
        (web, re.sub(r"(?m)^#.*", "", (web / ".prettierignore").read_text())),
        (web, " ".join(json.loads((web / "knip.json").read_text())["ignore"])),
        (web, " ".join(re.findall(r'ignores: \["(.+)"\]', eslint))),
    ]
    for folder, paths in ignored:
        assert paths
        for path in paths.split():
            assert any(folder.glob(path)), f"{path} is ignored but not there"


def suppressed(files, moved=None):
    return Counter(
        {
            ((moved or {}).get(path, path), rule): row["count"]
            for path, rules in files.items()
            for rule, row in rules.items()
        }
    )


def test_the_list_of_old_eslint_findings_only_gets_shorter():
    files = json.loads((ROOT / ESLINT_LIST).read_text())
    assert all(Path(ROOT, "web", path).is_file() for path in files)
    status = ("--diff-filter=R", "--name-status", "--relative=web")
    renames = git("diff", "-M", *status, base()).splitlines()
    moved = dict(line.split("\t")[1:] for line in renames)
    old = suppressed(json.loads(at_base(ESLINT_LIST)), moved)
    assert not suppressed(files) - old
    rules = {"no-console": {"count": 1}}
    old = suppressed({"a.ts": rules}, {"a.ts": "b.ts"})
    assert not suppressed({"b.ts": rules}) - old
    assert suppressed({"a.ts": rules}) - old
    assert suppressed({"b.ts": {"no-console": {"count": 2}}}) - old
