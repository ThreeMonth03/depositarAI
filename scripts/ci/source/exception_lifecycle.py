"""Inventory and validate checked-in CI exceptions without network access."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tokenize
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime
from fnmatch import fnmatchcase
from io import BytesIO

import tomllib
import yaml

from depositarai.serialization import strict_json
from scripts.ci.images import chart_scan, container_scan, image_python_lock
from scripts.ci.source import (
    dependency_versions,
    public_text,
    python_audit,
    secret_scan,
)
from scripts.ci.source.duplication import renamed_paths
from scripts.ci.source.exception_debt import debt_keys, exact, require
from scripts.ci.source.exception_registry import (
    DEBT,
    KINDS,
    POLICY,
    REGISTRY,
    ROOT,
    TEMPORARY,
    Entry,
    Repository,
    Run,
    Source,
    discover,
    issue_number,
    reason,
)

# The rules that a directory of tests may skip. Every other Ruff exception
# names one file.
TEST_ONLY_RULES = {"ARG001", "B023", "SIM117"}
RUFF_FIELDS = {
    "line-length",
    "indent-width",
    "target-version",
    "lint",
    "format",
}
WILDCARD = re.compile(r"[*?\[\]{}|]")
INLINE = re.compile(
    r"^(noqa|ruff:\s*noqa|flake8:\s*noqa|eslint-disable(?:-(?:next-)?line)?|"
    r"type:\s*ignore|pyright:\s*ignore|@ts-(?:ignore|expect-error)|"
    r"zizmor:\s*ignore|shellcheck\s+(?:\S+\s+)*disable|hadolint\s+ignore|"
    r"yamllint\s+disable(?:-line)?|nosec|pragma:\s*no cover)\b(.*)"
)
# An inline exception lists exact rules, and nothing follows them.
INLINE_RULES = {
    "noqa": r"noqa:\s*([A-Z]+[0-9]{3,4}(?:,\s*[A-Z]+[0-9]{3,4})*)",
    "eslint-disable": (
        r"eslint-disable-(?:next-)?line\s+([@\w/-]+(?:,\s*[@\w/-]+)*)"
    ),
    "shellcheck": (
        r"shellcheck (?:shell=\w+ )?disable=(SC[0-9]{4}(?:,SC[0-9]{4})*)"
    ),
}
CHART_PROFILES = re.compile(r"^(?:k3s|observability) ([a-z0-9-]+)\b", re.M)
TIMED_SOURCES = {
    "ci-platform",
    "container",
    "charts",
    "dependabot-holds",
    "python-audit",
    "python-coverage",
    image_python_lock.SOURCE,
    "python-version-forks",
    "pytest-warnings",
    "zizmor: ignore",
}


def inventory(repo: Repository) -> set[str]:
    images = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.ci.images.container_inventory"],
        cwd=repo.root,
        capture_output=True,
        check=True,
        timeout=20,
    ).stdout
    return {row["name"] for row in json.loads(images)}


def package_group(group: dict, targets: set[str]) -> list:
    rows = group["packages"]
    require(group["images"] and rows, "provide image and package selectors")
    require(all(row["advisories"] for row in rows), "provide advisory IDs")
    require(all(row.get("files", True) for row in rows), "provide files")
    result = list(container_scan.exception_keys(group))
    for key in result:
        # A system package has no file.
        for part in key if key[-1] else key[:-1]:
            exact(part)
        require(
            key[0] in targets, "stale container image; remove its exception"
        )
    return result


def chart_group(group: dict, targets: set[str]) -> list:
    require(group["findings"], "provide chart findings")
    require(
        all(row["profiles"] for row in group["findings"]),
        "provide rendered chart profiles",
    )
    result = list(chart_scan.exception_keys(group))
    for profile, rule, message, image in result:
        exact(rule)
        require(
            profile in targets, "stale chart profile; remove its exception"
        )
        # The message is a literal Trivy key and can contain punctuation.
        require(
            re.search(r"[a-zA-Z0-9]{3}", message),
            "blanket or empty chart message",
        )
        if image:
            require(
                re.fullmatch(r"[^\s*?]+@sha256:[a-f0-9]{64}", image),
                "use an exact digest-pinned chart image",
            )
    return result


def scanner_entries(run: Run, source: Source) -> Iterator[Entry]:
    if source.name == "container":
        targets = inventory(run.repo)
        keys_for, native_keys = package_group, container_scan.exception_keys
    else:
        fixtures = run.repo.text("scripts/ci/images/render-chart-fixtures.sh")
        targets = set(CHART_PROFILES.findall(fixtures))
        keys_for, native_keys = chart_group, chart_scan.exception_keys
    old = {
        key: row
        for row in json.loads(run.previous(source.path) or b"[]")
        for key in native_keys(row)
    }
    seen = set()
    for index, row in enumerate(strict_json(run.repo.read(source.path)), 1):
        keys = keys_for(row, targets)
        total = len(seen) + len(keys)
        seen.update(keys)
        require(len(seen) == total, "remove duplicate scanner entries")
        renewed = [old[key] for key in keys if key in old]
        yield run.accept_group(source, index, row, *renewed)


def audit_entries(run: Run, source: Source) -> Iterator[Entry]:
    pins = python_audit.lock_pins(
        tomllib.loads(run.repo.text("dependencies/uv.lock"))
    )
    previous = {
        key: row
        for row in json.loads(run.previous(source.path) or b"[]")
        for key in python_audit.acceptance_keys(row["packages"])
    }
    seen = set()
    for index, row in enumerate(strict_json(run.repo.read(source.path)), 1):
        keys = list(python_audit.acceptance_keys(row["packages"]))
        entry = run.accept_group(source, index, row, *map(previous.get, keys))
        require(
            row["reviewed"] < row["expires"]
            and (
                not run.strict
                or run.today < date.fromisoformat(row["expires"])
            ),
            "Python audit expiry is exclusive; remove or review the entry",
        )
        for key in keys:
            for part in key:
                exact(part)
            require(key[:2] in pins, "stale Python audit pin; remove it")
            require(key not in seen, "remove duplicate Python audit entries")
            seen.add(key)
        yield entry


# GitHub runs these checks itself, so make ci-dev cannot repeat them.
PLATFORM_ACTIONS = {
    "dependency-review": "uses: actions/dependency-review-action@",
    "publish": "uses: github/codeql-action/upload-sarif@",
}


def platform_entries(run: Run, source: Source) -> Iterator[Entry]:
    workflows = "".join(
        run.repo.text(path)
        for path in run.repo.paths
        if path.startswith(".github/workflows/")
    )
    expected = {"codeql-default", *PLATFORM_ACTIONS}
    require(source.reviews.keys() == expected, "review each platform check")
    previous = run.previous_source(source.name).get("reviews", {})
    for key, review in source.reviews.items():
        action = PLATFORM_ACTIONS.get(key, "")
        require(action in workflows, f"{key}: no workflow uses it; remove it")
        row = {**review, "issue": source.issue}
        yield run.accept(key, row, previous.get(key))


def zizmor_entries(run: Run, source: Source) -> Iterator[Entry]:
    review = run.accept(
        source.name,
        {**source.review, "issue": source.issue},
        run.previous_source(source.name).get("review"),
    )
    observed: Counter[str] = Counter()
    for path, number, text in run.inline.get(source.name, []):
        match = re.fullmatch(r"zizmor: ignore\[([a-z][a-z0-9-]*)\]", text)
        if match is None:
            raise ValueError(f"use a single zizmor rule at {path}:{number}")
        digest = public_text.line_digest(
            run.repo.text(path).splitlines()[number - 1]
        )
        observed[f"{path} {match[1]} {digest}"] += 1
    require(
        all(
            type(count) is int and count > 0
            for count in source.reviews.values()
        ),
        "use positive counts for zizmor fingerprints",
    )
    require(
        dict(observed) == source.reviews,
        "review new or remove stale zizmor fingerprints",
    )
    for key, count in observed.items():
        yield Entry(key, review.issue, review.expires, count)


def public_text_entries(run: Run, source: Source) -> Iterator[Entry]:
    repo = run.repo
    for paths in json.loads(repo.read(source.path)).values():
        require(
            paths
            and all(rules and all(rules.values()) for rules in paths.values()),
            "empty public-text review; remove it",
        )
    reviewed = public_text.load_reviewed(repo.root / source.path)
    cache = {}
    for path, rule, digest in sorted(reviewed):
        if path not in cache:
            cache[path] = {
                (category, public_text.line_digest(line))
                for line in repo.text(path).split("\n")
                for category in public_text.categories(line)
            }
        require(
            (rule, digest) in cache[path],
            f"stale public-text review in {path}; remove its fingerprint",
        )
        yield Entry(f"{path} {rule} {digest}", source.issue)


def gitleaks_entries(run: Run, source: Source) -> Iterator[Entry]:
    repo = run.repo
    # The native validator checks the reason code, historical object, path and
    # exact line. A review of an old commit remains valid after a source edit.
    entries, _ = secret_scan._reviewed_entries(
        repo.root,
        "HEAD",
        {source.path},
    )
    require(
        entries
        == [
            row["fingerprint"]
            for row in json.loads(repo.read(source.path))["entries"]
        ],
        "commit Gitleaks review edits so Git history can validate them",
    )
    yield from (Entry(key, source.issue) for key in entries)


def baseline(run: Run, source: Source) -> Iterator[Entry]:
    repo, base = run.repo, run.base
    current = Counter()
    data = repo.read(source.path)
    for path, key, count in debt_keys(source.name, data):
        require(type(count) is int and count > 0, "provide a positive count")
        check_debt_target(repo, source.name, path, key)
        current[path, key] += count
        yield Entry(f"{path} {key}".strip(), source.issue, count=count)
    # The lint lane compares the Dockerfile findings with the base.
    if base and source.name != "dockerfile-style":
        previous = Counter()
        moved = renamed_paths(repo.root, base)
        old_names = {new: old for old, new in moved.items()}
        blob = repo.git(
            "show", f"{base}:{old_names.get(source.path, source.path)}"
        )
        for path, key, count in debt_keys(source.name, blob):
            previous[moved.get(path, path), key] += count
        require(not current - previous, "baseline grew; fix the new debt")


def check_debt_target(
    repo: Repository, name: str, path: str, key: str
) -> None:
    if path:
        exact(path)
        require(path in repo.paths, f"stale baseline path {path}; remove it")
    if name == "import-linter":
        require(
            key in imports(repo.text(path)),
            f"stale import exception in {path}; remove it",
        )
    if name == "eslint-bulk":
        exact(key)


def imports(text: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom) and node.module:
            yield from (f"{node.module}.{alias.name}" for alias in node.names)


def comments(repo: Repository, path: str) -> Iterator[tuple[int, str]]:
    if path.endswith((".py", ".pyi", ".pyw")):
        for token in tokenize.tokenize(BytesIO(repo.read(path)).readline):
            if token.type == tokenize.COMMENT:
                yield token.start[0], token.string[1:].strip()
    elif path.endswith(
        (
            ".js",
            ".cjs",
            ".mjs",
            ".ts",
            ".tsx",
            ".jsx",
            ".sh",
            ".bash",
            ".yml",
            ".yaml",
            "Dockerfile",
        )
    ):
        for number, line in enumerate(repo.text(path).splitlines(), 1):
            if match := re.search(r"(?:/\*+|//|#)\s*([^\n]+)", line):
                yield number, match[1].removesuffix("*/").strip()


def directives(repo: Repository) -> dict[str, list[tuple[str, int, str]]]:
    found = {}
    for path in sorted(repo.paths):
        for line, text in comments(repo, path):
            if match := INLINE.match(text):
                family = match[1]
                if family.startswith("eslint-disable"):
                    family = "eslint-disable"
                elif family.startswith("shellcheck"):
                    family = "shellcheck"
                found.setdefault(family, []).append((path, line, match[0]))
    return found


def inline_entries(run: Run, source: Source) -> Iterator[Entry]:
    observed = set()
    for path, line, text in run.inline.get(source.name, []):
        match = re.fullmatch(INLINE_RULES[source.name], text)
        if match is None:
            raise ValueError(f"blanket or empty directive at {path}:{line}")
        lines = run.repo.text(path).splitlines()
        covers_next = ("eslint-disable-next-line", "shellcheck disable")
        target = line if text.startswith(covers_next) else line - 1
        require(
            target < len(lines) and lines[target].strip(),
            f"stale directive at {path}:{line}; remove it",
        )
        for rule in match[1].split(","):
            digest = public_text.line_digest(lines[target])
            key = f"{path} {rule.strip()} {digest}"
            require(
                reason(source.reviews.get(key)),
                f"review fingerprint {key} and record a reason",
            )
            observed.add(key)
            yield Entry(key, source.issue)
    require(
        observed == source.reviews.keys(),
        "stale directive fingerprint; remove or review it",
    )


def python_fork_entries(run: Run, source: Source) -> Iterator[Entry]:
    lock = tomllib.loads(run.repo.text(source.path))
    forks = dependency_versions.multi_versions(
        dependency_versions.python_packages(lock)
    )
    previous = run.previous_source(source.name).get("reviews", {})
    for name, versions in forks.items():
        shown = ", ".join(versions)
        row = source.reviews.get(name)
        if not isinstance(row, dict):
            raise ValueError(f"unregistered Python fork {name} ({shown})")
        require(
            row.get("versions") == list(versions),
            f"Python fork {name} versions changed ({shown})",
        )
        exact(name)
        yield run.accept(f"{name} ({shown})", row, previous.get(name))
    stale = source.reviews.keys() - forks.keys()
    require(not stale, f"remove stale Python fork reviews: {sorted(stale)}")


def coverage_entries(run: Run, source: Source) -> Iterator[Entry]:
    previous = run.previous_source(source.name).get("reviews", {})
    for key, review in source.reviews.items():
        pull, _, path = key.partition(" ")
        require(
            re.fullmatch(r"[1-9][0-9]*", pull),
            "specify an exact pull request number",
        )
        exact(path)
        require(
            path.startswith(("scripts/", "src/depositarai/"))
            and path.endswith(".py"),
            "specify one Python source path",
        )
        run.repo.read(path)
        blob = run.repo.git("hash-object", "--", path).decode().strip()
        require(blob == review.get("blob"), "stale coverage source blob")
        row = {"issue": source.issue, **review}
        yield run.accept(key, row, previous.get(key))


def npm_fork_reason(
    source: Source, name: str, versions: tuple[str, ...]
) -> str:
    row = source.reviews.get(name, {})
    if row.get("versions") == list(versions) and reason(row.get("reason")):
        return row["reason"]
    return ""


def npm_fork_entries(run: Run, source: Source) -> Iterator[Entry]:
    locks = map(run.repo.read, dependency_versions.NPM_LOCKS)
    for name, versions in dependency_versions.npm_forks(locks).items():
        if npm_fork_reason(source, name, versions):
            yield Entry(f"{name} ({', '.join(versions)})", source.issue)


def dependabot(run: Run, source: Source) -> Iterator[Entry]:
    previous = run.previous_source(source.name).get("reviews", {})
    observed = set()
    for update in yaml.safe_load(run.repo.read(source.path))["updates"]:
        ecosystem = update["package-ecosystem"]
        for row in update.get("ignore", []):
            key = f"{ecosystem}/{row['dependency-name']}"
            exact(key)
            temporary_hold = ecosystem == "uv" or key == "npm/typescript"
            if temporary_hold != (source.kind == TEMPORARY):
                continue
            require(
                row.get("versions") or row.get("update-types"),
                "narrow a Dependabot ignore to a version or update type",
            )
            require(
                not any(
                    WILDCARD.search(pattern)
                    for pattern in row.get("versions", [])
                    + row.get("update-types", [])
                ),
                "blanket Dependabot version selector",
            )
            observed.add(key)
            if source.kind == TEMPORARY:
                row = source.reviews.get(key, {})
                yield run.accept(key, row, previous.get(key))
            else:
                require(
                    reason(source.reviews.get(key)),
                    f"review the permanent Dependabot exception {key}",
                )
                yield Entry(key, source.issue)
    require(observed == source.reviews.keys(), "stale Dependabot review")


def scope_keys(name: str, text: str) -> list[str]:
    if name == "hadolint":
        rules = yaml.safe_load(text)["ignored"]
        require(rules == ["DL3008"], "review Hadolint ignores before widening")
        return rules
    if name == "prettier-scope":
        return [
            row.strip()
            for row in text.splitlines()
            if row.strip() and not row.startswith("#")
        ]
    if name == "yamllint-scope":
        return yaml.safe_load(text)["ignore"].split()
    if name == "knip-scope":
        return json.loads(text)["ignore"]
    if name == "eslint-scope":
        (ignore,) = re.findall(r"\bignores:\s*\[([^\]]*)\]", text)
        return json.loads(f"[{ignore}]")
    if name == "typescript-scope":
        return (
            ["skipLibCheck"]
            if json.loads(text)["compilerOptions"].get(
                "skipLibCheck",
            )
            is True
            else []
        )
    if name == "vulture":
        (block,) = re.findall(r"framework_arguments=\((.*?)\n\)", text, re.S)
        return re.findall(r'"([^"]+)"', block)
    return []


def policy_entries(run: Run, source: Source) -> Iterator[Entry]:
    text = run.repo.text(source.path)
    keys = scope_keys(source.name, text)
    if source.name == "dependabot-description":
        require(re.search(r"dependabot=True", text), "stale Dependabot policy")
        keys = ["verified Dependabot identity"]
    for key in keys:
        if source.name in {
            "prettier-scope",
            "yamllint-scope",
            "eslint-scope",
            "knip-scope",
            "vulture",
        }:
            verify_scope(run.repo, source.name, key)
        yield Entry(key, source.issue)


def ruff_entries(run: Run, source: Source) -> Iterator[Entry]:
    """Read the reviewed exceptions of one policy for the whole tree."""
    config = tomllib.loads(run.repo.text(source.path))
    lint = config["lint"]
    require(
        config.keys() <= RUFF_FIELDS
        and "exclude" not in config.get("format", {})
        and lint.keys()
        <= {"select", "mccabe", "per-file-ignores", "isort", "pyupgrade"}
        and lint.get("isort", {}).keys() <= {"known-first-party"},
        "select exact Ruff rules and check every file",
    )
    keys = {
        f"{path} {rule}"
        for path, rules in lint["per-file-ignores"].items()
        for rule in rules
    }
    require(
        keys == source.reviews.keys()
        and all(map(reason, source.reviews.values())),
        "give a reason for each Ruff per-file exception, and only for those",
    )
    for key in sorted(keys):
        path, rule = key.split(" ")
        # A name without a folder would match files in every folder.
        require(
            (
                path in run.repo.paths
                and "/" in path
                and not WILDCARD.search(path)
            )
            or (path == "tests/**" and rule in TEST_ONLY_RULES),
            f"name one tracked file for {rule} instead of {path}",
        )
        require(
            re.fullmatch(r"[A-Z]+[0-9]{3,4}", rule),
            f"provide an exact Ruff code for {path}",
        )
        yield Entry(key, source.issue)


def validate_pytest_warning(key: str) -> None:
    fields = key.split(":")
    require(
        len(fields) == 4 and fields[0] == "ignore",
        "use ignore with a message, warning category and module",
    )
    _, message, category, module = fields
    require(
        re.fullmatch(r"\^(?:[\w ,='/!-]|\\[.()?+*^$\\]|\[0-9\]\+)+\$", message)
        and re.search(r"[A-Za-z]{3}", message),
        "use an anchored literal warning message, with [0-9]+ for numbers",
    )
    require(
        re.fullmatch(r"(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*Warning", category)
        and re.fullmatch(r"\^(?:[A-Za-z_]\w*\\\.)*[A-Za-z_]\w*\$", module),
        "name a specific warning category and one anchored module",
    )


def pytest_warning_entries(run: Run, source: Source) -> Iterator[Entry]:
    config = tomllib.loads(run.repo.text(source.path))["tool"]["pytest"]
    filters = config["ini_options"].get("filterwarnings", [])
    require(filters[:1] == ["error"], "start pytest filterwarnings with error")
    exceptions = filters[1:]
    require(
        len(exceptions) == len(set(exceptions)), "remove duplicate filters"
    )
    require(
        set(exceptions) == source.reviews.keys(),
        "match pytest warning filters to current exception reviews",
    )
    previous = run.previous_source(source.name).get("reviews", {})
    for key in exceptions:
        validate_pytest_warning(key)
        row = {"issue": source.issue, **source.reviews[key]}
        yield run.accept(key, row, previous.get(key))


def verify_scope(repo: Repository, name: str, key: str) -> None:
    require(re.search(r"[a-zA-Z0-9].*[/.:]", key), "blanket or empty scope")
    path = key.removesuffix("/**").rsplit(":", 1)[0].rstrip("/")
    if name in {"prettier-scope", "eslint-scope", "knip-scope"}:
        path = "web/" + path
    matched = any(
        candidate == path or fnmatchcase(candidate, path + "/*")
        for candidate in repo.paths
    )
    require(matched, f"stale scope {key}; remove it")


READERS = {
    "ci-platform": platform_entries,
    "container": scanner_entries,
    "charts": scanner_entries,
    "dependabot-description": policy_entries,
    "dependabot-holds": dependabot,
    "dependabot-policy": dependabot,
    "eslint-disable": inline_entries,
    "eslint-scope": policy_entries,
    "gitleaks": gitleaks_entries,
    "hadolint": policy_entries,
    "knip-scope": policy_entries,
    "noqa": inline_entries,
    "npm-version-forks": npm_fork_entries,
    "prettier-scope": policy_entries,
    "public-text": public_text_entries,
    "pytest-warnings": pytest_warning_entries,
    "python-audit": audit_entries,
    "python-coverage": coverage_entries,
    "python-version-forks": python_fork_entries,
    "ruff": ruff_entries,
    "shellcheck": inline_entries,
    "typescript-scope": policy_entries,
    "vulture": policy_entries,
    "yamllint-scope": policy_entries,
    "zizmor: ignore": zizmor_entries,
    image_python_lock.SOURCE: image_python_lock.lifecycle_entries,
}


def entries_for(run: Run, source: Source) -> Iterator[Entry]:
    reader = READERS.get(source.name)
    if reader is None and source.kind == DEBT:
        reader = baseline
    if reader is None:
        raise ValueError("add a reader for this source")
    return reader(run, source)


def load_sources(repo: Repository) -> list[Source]:
    sources = [
        Source(**item) for item in tomllib.loads(repo.text(REGISTRY))["source"]
    ]
    require(
        sources and len({row.name for row in sources}) == len(sources),
        "register each exception source exactly once",
    )
    require(
        {"python-version-forks", "npm-version-forks"}
        <= {row.name for row in sources},
        "register dependency version checks",
    )
    for row in sources:
        require(
            (row.kind == TEMPORARY) == (row.name in TIMED_SOURCES),
            f"{row.name}: wrong temporary acceptance classification",
        )
        require(
            row.kind in KINDS and issue_number(row.issue),
            f"{row.name}: provide a valid kind and tracking Issue",
        )
        if row.name == "python-version-forks":
            require(
                row.path == dependency_versions.PYTHON_LOCK,
                "use the repository Python dependency lock",
            )
        if row.kind == POLICY and row.name not in INLINE_RULES:
            require(reason(row.reason), f"{row.name}: add a policy reason")
        if row.path != ".":
            repo.read(row.path)
    return sources


def collect(
    repo: Repository,
    today: date,
    *,
    base: str | None = None,
    strict: bool = True,
) -> tuple[dict[str, tuple[Source, tuple[Entry, ...]]], list[str]]:
    sources = load_sources(repo)
    run = Run(repo, today, base, strict, directives(repo))
    errors = discover(repo, sources, run.inline)
    result = {}
    for source in sources:
        try:
            rows = tuple(entries_for(run, source))
        except ValueError as error:
            errors.append(f"{source.name}: {error}")
        except (
            KeyError,
            OSError,
            TypeError,
            subprocess.SubprocessError,
            secret_scan.ScanError,
            yaml.YAMLError,
        ):
            errors.append(f"{source.name}: invalid or stale source; review it")
        else:
            result[source.name] = (source, rows)
    return result, errors


def dependency_version_check(repo: Repository, base: str | None) -> int:
    sources = {row.name: row for row in load_sources(repo)}
    python = sources["python-version-forks"]
    npm = sources["npm-version-forks"]
    failed = False
    try:
        run = Run(repo, datetime.now(UTC).date(), base)
        entries = tuple(python_fork_entries(run, python))
    except ValueError as error:
        print(error)
        failed = True
    else:
        print(f"Python multi-version packages: {len(entries)}")
        for entry in entries:
            print(
                f"  {entry.key} (Issue #{entry.issue}, "
                f"expires {entry.expires})"
            )
    locks = map(repo.read, dependency_versions.NPM_LOCKS)
    versions = dependency_versions.npm_forks(locks)
    print(f"npm multi-version packages across both locks: {len(versions)}")
    for name, pins in versions.items():
        note = npm_fork_reason(npm, name, pins) or "unreviewed version split"
        print(f"  {name} ({', '.join(pins)}): {note}")
    return int(failed)


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base")
    parser.add_argument("--dependency-versions", action="store_true")
    parser.add_argument("--eslint-baseline", action="store_true")
    args = parser.parse_args()
    if args.dependency_versions:
        return dependency_version_check(Repository(ROOT), args.base)
    if args.eslint_baseline:
        if not args.base:
            parser.error("--eslint-baseline requires --base")
        return check_eslint_baseline(Repository(ROOT), args.base)
    values, errors = collect(
        Repository(ROOT), datetime.now(UTC).date(), base=args.base
    )
    for name, (source, rows) in values.items():
        issues = sorted({source.issue, *(entry.issue for entry in rows)})
        print(
            name,
            source.kind,
            sum(row.count for row in rows),
            ", ".join(f"#{issue}" for issue in issues),
            sep="\t",
        )
    for error in errors:
        print(error)
    return bool(errors)


def check_eslint_baseline(repo: Repository, base: str) -> int:
    source = next(
        row for row in load_sources(repo) if row.name == "eslint-bulk"
    )
    try:
        run = Run(repo, datetime.now(UTC).date(), base)
        count = sum(row.count for row in baseline(run, source))
    except ValueError as error:
        print(f"{source.path}: {error}")
        return 1
    print(f"ESLint bulk suppressions: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
