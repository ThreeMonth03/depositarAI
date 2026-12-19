"""Inventory and validate checked-in CI exceptions without network access."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tokenize
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path

import tomllib
import yaml

from scripts.ci import (
    catalog_summary,
    chart_scan,
    container_scan,
    dependency_versions,
    duplication,
    programs_in_strings,
    public_text,
    python_audit,
)
from search.operations.shared import source_artifact

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = "scripts/ci/exception-registry.toml"
TEMPORARY = "temporary risk acceptance"
FALSE_POSITIVE = "confirmed false positive"
POLICY = "confirmed policy exception"
DEBT = "debt baseline"
KINDS = {TEMPORARY, FALSE_POSITIVE, POLICY, DEBT}
TOKEN = re.compile(r"@?[a-zA-Z0-9][a-zA-Z0-9_.+:/@~-]*")
WILDCARD = re.compile(r"[*?\[\]{}|]")
SUPPRESSION_FILE = re.compile(
    r"(?:^|[-_.])(?:allowlist|reviewed|baseline|suppressions?|waivers?|"
    r"exceptions?|ignored)(?:[-_.]|$)",
    re.I,
)
SUPPRESSION_FIELD = re.compile(
    r"(?m)^\s*(?:ignore(?:s|_imports|-paths|-deps)?|per-file-ignores|"
    r"extend-ignore|extend-per-file-ignores|skipLibCheck|allowlist|"
    r"suppressions?|extend-unsafe-fixes)\s*[:=]"
)
INLINE = re.compile(
    r"^(noqa|ruff:\s*noqa|flake8:\s*noqa|eslint-disable(?:-(?:next-)?line)?|"
    r"type:\s*ignore|pyright:\s*ignore|@ts-(?:ignore|expect-error)|"
    r"zizmor:\s*ignore|shellcheck\s+disable|hadolint\s+ignore|"
    r"yamllint\s+disable(?:-line)?|nosec|pragma:\s*no cover)\b(.*)"
)
CHART_PROFILES = re.compile(r"^(?:k3s|observability) ([a-z0-9-]+)\b", re.M)
CONFIG_SECTIONS = {
    "ruff.toml": {"ruff", "ruff-recipe-imports", "ruff-temporary"},
    "pyproject.toml": {
        "import-linter",
        "basedpyright-scope",
        "pytest-warnings",
    },
    ".github/dependabot.yml": {"dependabot-holds", "dependabot-policy"},
    "web/tsconfig.json": {"typescript-scope"},
    ".yamllint.yml": {"yamllint-scope"},
    ".hadolint.yaml": {"hadolint"},
    "web/knip.json": {"knip-scope"},
    "web/eslint.config.js": {"eslint-scope"},
    "web/.prettierignore": {"prettier-scope"},
    "scripts/ci/python-unused.sh": {"vulture"},
    "scripts/ci/contribution.py": {"dependabot-description"},
}
SHELL_LIMIT = 100
# Issue #913 enrolls this measured baseline when the web rules are enabled.
ESLINT_PRE_ENROLLMENT_CONFIG = b"d4b648a2de33c10446edd7d305b19292403543da"
ESLINT_ENROLLMENT = (
    "922b8a56f97e6ab59a0131790443f874a597351abc1e0cd36fc6b5c0af715534",
    "37e32467bbb46ef4daaf256e0b99ea187f4dbbe5c94614ce6b4200beb33bf23f",
)
TIMED_SOURCES = {
    "ci-platform",
    "container",
    "charts",
    "dependabot-holds",
    "python-audit",
    "python-coverage",
    "python-version-forks",
    "pytest-warnings",
    "ruff-temporary",
    "zizmor: ignore",
}


@dataclass(frozen=True)
class Source:
    name: str
    path: str
    kind: str
    issue: int
    reason: str = ""
    reviews: dict = field(default_factory=dict)
    review: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Entry:
    key: str
    issue: int
    expires: date | None = None
    count: int = 1


class Repository:
    def __init__(self, root: Path):
        self.root = root.resolve()
        files = self.git("ls-files", "--stage", "-z").split(b"\0")[:-1]
        self.paths = {
            os.fsdecode(row.split(b"\t", 1)[1])
            for row in files
            if row.startswith(b"100")
            and row.split(b"\t", 1)[0].endswith(b" 0")
        }

    def git(self, *args: str) -> bytes:
        return subprocess.run(
            ["git", *args],
            cwd=self.root,
            capture_output=True,
            check=True,
            timeout=20,
        ).stdout

    def read(self, path: str) -> bytes:
        target = self.root / path
        require(
            path in self.paths and target.resolve() == target, "stale path"
        )
        return target.read_bytes()

    def text(self, path: str) -> str:
        return self.read(path).decode("utf-8", errors="surrogateescape")


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def issue_number(value: object) -> bool:
    return type(value) is int and value > 0


def reason(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def exact(value: str) -> None:
    require(
        isinstance(value, str) and TOKEN.fullmatch(value),
        "blanket or empty selector; provide an exact key",
    )


def temporary(key: str, row: dict, today: date, *, strict: bool) -> Entry:
    require(issue_number(row.get("issue")), "add a tracking Issue")
    require(reason(row.get("reason")), "add a reason")
    require(reason(row.get("owner")), "add an owner")
    exact(row["owner"])
    for date_field in ("reviewed", "expires"):
        require(
            re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row.get(date_field, "")
            ),
            f"add an ISO date for {date_field}",
        )
    reviewed, expires = (
        date.fromisoformat(row[field]) for field in ("reviewed", "expires")
    )
    require(
        reviewed <= today
        and reviewed <= expires
        and (expires - reviewed).days <= 30,
        "review and expiry must define a window of at most 30 days",
    )
    if strict:
        require(today <= expires, "expired acceptance; remove or review it")
    return Entry(key, row["issue"], expires)


def check_renewal(row: dict, previous: dict) -> None:
    # Older native allowlists predate the lifecycle fields.
    if previous.get("reviewed") and row["expires"] > previous["expires"]:
        require(
            row["reviewed"] > previous["reviewed"]
            and row["reason"].strip() != previous["reason"].strip(),
            "renewal needs a fresh review date and reason",
        )


def base_blob(repo: Repository, base: str | None, path: str) -> bytes | None:
    if base and repo.git("ls-tree", base, "--", path):
        return repo.git("show", f"{base}:{path}")
    return None


def inventory(repo: Repository) -> set[str]:
    images = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.ci.container_inventory"],
        cwd=repo.root,
        capture_output=True,
        check=True,
        timeout=20,
    ).stdout
    return {row["name"] for row in json.loads(images)}


def package_group(group: dict, targets: set[str]) -> set:
    rows = group["packages"]
    require(group["images"] and rows, "provide image and package selectors")
    require(all(row["advisories"] for row in rows), "provide advisory IDs")
    result = set(container_scan.exception_keys(group))
    for key in result:
        for part in key:
            exact(part)
        require(
            key[0] in targets, "stale container image; remove its exception"
        )
    return result


def chart_group(group: dict, targets: set[str]) -> set:
    require(group["findings"], "provide chart findings")
    require(
        all(row["profiles"] for row in group["findings"]),
        "provide rendered chart profiles",
    )
    result = set(chart_scan.exception_keys(group))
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


def scanner_entries(
    repo: Repository,
    source: Source,
    today: date,
    strict: bool,
    base: str | None,
) -> Iterator[Entry]:
    if source.name == "container":
        targets = inventory(repo)
        keys_for = package_group
    else:
        targets = set(
            CHART_PROFILES.findall(
                repo.text("scripts/ci/scan-chart-config.sh")
            )
        )
        keys_for = chart_group
    previous_data = base_blob(repo, base, source.path)
    native_keys = (
        container_scan.exception_keys
        if source.name == "container"
        else chart_scan.exception_keys
    )
    old = {
        key: row
        for row in json.loads(previous_data or b"[]")
        for key in native_keys(row)
    }
    seen = set()
    for index, row in enumerate(json.loads(repo.read(source.path)), 1):
        keys = keys_for(row, targets)
        require(
            not seen.intersection(keys), "remove duplicate scanner entries"
        )
        seen.update(keys)
        entry = temporary(f"group {index}", row, today, strict=strict)
        for key in keys & old.keys():
            check_renewal(row, old[key])
        yield entry


def audit_entries(
    repo: Repository,
    source: Source,
    today: date,
    base: str | None,
    strict: bool,
) -> Iterator[Entry]:
    pins = python_audit.lock_pins(
        tomllib.loads(repo.text("dependencies/uv.lock"))
    )
    previous = {
        key: row
        for row in json.loads(base_blob(repo, base, source.path) or b"[]")
        for key in python_audit.acceptance_keys(row["packages"])
    }
    seen = set()
    for index, row in enumerate(json.loads(repo.read(source.path)), 1):
        entry = temporary(f"group {index}", row, today, strict=strict)
        require(
            row["reviewed"] < row["expires"]
            and (not strict or today < date.fromisoformat(row["expires"])),
            "Python audit expiry is exclusive; remove or review the entry",
        )
        for key in python_audit.acceptance_keys(row["packages"]):
            for part in key:
                exact(part)
            require(key[:2] in pins, "stale Python audit pin; remove it")
            require(key not in seen, "remove duplicate Python audit entries")
            seen.add(key)
            if key in previous:
                check_renewal(row, previous[key])
        yield entry


def source_review(
    repo: Repository,
    source: Source,
    today: date,
    base: str | None,
    strict: bool,
) -> Entry:
    row = {**source.review, "issue": source.issue}
    review = temporary(source.name, row, today, strict=strict)
    blob = base_blob(repo, base, REGISTRY)
    if blob:
        for old in tomllib.loads(blob.decode())["source"]:
            if old["name"] == source.name:
                check_renewal(row, old.get("review", {}))
                break
    return review


def platform_entries(
    repo: Repository,
    source: Source,
    today: date,
    strict: bool,
    base: str | None,
) -> Iterator[Entry]:
    jobs = tomllib.loads(repo.text(source.path))["jobs"]
    expected = {"codeql-default", "dependency-review", "publish"}
    require(source.reviews.keys() == expected, "review each platform check")
    previous = previous_reviews(repo, base, source.name)
    for key, review in source.reviews.items():
        if key != "codeql-default":
            require("hosted" in jobs[key], f"{key}: no hosted exception")
        row = {**review, "issue": source.issue}
        yield temporary(key, row, today, strict=strict)
        check_renewal(row, previous.get(key, {}))


def embedded_entries(
    repo: Repository,
    source: Source,
    today: date,
    base: str | None,
    strict: bool,
) -> Iterator[Entry]:
    review = source_review(repo, source, today, base, strict)
    listed = programs_in_strings.read_baseline(repo.read(source.path))
    inherited = (
        programs_in_strings.inherited(repo.root, base, listed)
        if base
        else listed
    )
    snippets = list(programs_in_strings.inventory(repo.root))
    errors = programs_in_strings.ratchet(snippets, listed, inherited)
    require(not errors, "\n".join(errors))
    for key, entry in listed.items():
        yield Entry(
            f"{key.path} {key.kind} {key.sha256}",
            review.issue,
            review.expires,
            entry.count,
        )


def zizmor_entries(
    repo: Repository, source: Source, rows, review: Entry
) -> Iterator[Entry]:
    observed: Counter[str] = Counter()
    for path, number, text in rows:
        match = re.fullmatch(r"zizmor: ignore\[([a-z][a-z0-9-]*)\]", text)
        if match is None:
            raise ValueError(f"use a single zizmor rule at {path}:{number}")
        digest = public_text.line_digest(
            repo.text(path).splitlines()[number - 1]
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


def public_text_entries(repo: Repository, source: Source) -> Iterator[Entry]:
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


def gitleaks_entries(repo: Repository, source: Source) -> Iterator[Entry]:
    # The native validator checks the reason code, historical object, path and
    # exact line. A review of an old commit remains valid after a source edit.
    entries, _ = source_artifact._reviewed_entries(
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


def debt_keys(name: str, data: bytes) -> Iterator[tuple[str, str, int]]:
    """Read the native baseline as path, identity and multiplicity."""
    if name in {"layout", "ruff", "import-linter"}:
        yield from toml_debt_keys(name, tomllib.loads(data.decode()))
        return
    value = json.loads(data)
    if name == "typecheck":
        for path, rows in value["files"].items():
            for row in rows:
                yield (
                    path.removeprefix("./"),
                    json.dumps(row, sort_keys=True),
                    1,
                )
        return
    for path, rows in value.items():
        for key, count in rows.items():
            if name == "eslint-bulk":
                yield f"web/{path}", key, count["count"]
            else:
                require(
                    public_text.DIGEST.fullmatch(key), "invalid clone hash"
                )
                yield path, key, count


def toml_debt_keys(name: str, value: dict) -> Iterator[tuple[str, str, int]]:
    if name == "layout":
        yield from ((path, "top level", 1) for path in value["top_level"])
        yield from (
            (path, "shell ceiling", limit)
            for path, limit in value["shell_exceptions"].items()
        )
    elif name == "ruff":
        lint = value["lint"]
        require(
            set(lint) <= {"select", "ignore", "mccabe", "per-file-ignores"},
            "register new Ruff exclusion fields",
        )
        for rule in lint.get("ignore", []):
            require(
                re.fullmatch(r"[A-Z]+[0-9]{3,4}", rule),
                "blanket or empty Ruff rule",
            )
            yield "", rule, 1
    elif name == "import-linter":
        for contract in value["tool"]["importlinter"]["contracts"]:
            for edge in contract.get("ignore_imports", []):
                caller, callee = edge.split(" -> ")
                exact(caller)
                exact(callee)
                yield caller.replace(".", "/") + ".py", callee, 1


def baseline(
    repo: Repository, source: Source, base: str | None
) -> Iterator[Entry]:
    current = Counter()
    data = repo.read(source.path)
    for path, key, count in debt_keys(source.name, data):
        require(type(count) is int and count > 0, "provide a positive count")
        check_debt_target(repo, source.name, path, key)
        current[path, key] += count
        visible_count = 1 if key == "shell ceiling" else count
        yield Entry(f"{path} {key}".strip(), source.issue, count=visible_count)
    if base:
        previous = Counter()
        blob = repo.git("show", f"{base}:{source.path}")
        for path, key, count in debt_keys(source.name, blob):
            previous[path, key] += count
        added = current - previous
        if added:
            require(
                (
                    source.name == "eslint-bulk"
                    and eslint_enrollment(repo, base, blob, data)
                )
                or (
                    source.name == "jscpd"
                    and duplication.is_expansion_base(repo.root, base)
                    and all(
                        duplication.is_expanded_scope(Path(path))
                        for path, _ in added
                    )
                ),
                "baseline grew; fix the new debt",
            )


def eslint_enrollment(
    repo: Repository, base: str, previous: bytes, current: bytes
) -> bool:
    files = (
        hashlib.sha256(previous).hexdigest(),
        hashlib.sha256(current).hexdigest(),
    )
    return (
        files == ESLINT_ENROLLMENT
        and repo.git("rev-parse", f"{base}:web/eslint.config.js").strip()
        == ESLINT_PRE_ENROLLMENT_CONFIG
    )


def check_debt_target(
    repo: Repository, name: str, path: str, key: str
) -> None:
    if path:
        selector = path.removeprefix(".github/") if name == "jscpd" else path
        exact(selector)
        require(path in repo.paths, f"stale baseline path {path}; remove it")
    if name == "layout" and key == "shell ceiling":
        require(
            len(repo.read(path).splitlines()) > SHELL_LIMIT,
            f"stale shell ceiling for {path}; remove it",
        )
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
    if path.endswith(".py"):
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
                found.setdefault(family, []).append((path, line, match[0]))
    return found


def inline_entries(repo: Repository, source: Source, rows) -> Iterator[Entry]:
    observed = set()
    for path, line, text in rows:
        match = (
            re.fullmatch(
                r"noqa:\s*([A-Z]+[0-9]{3,4}(?:,\s*[A-Z]+[0-9]{3,4})*)",
                text,
            )
            if source.name == "noqa"
            else re.fullmatch(
                r"eslint-disable-(?:next-)?line\s+([@\w/-]+(?:,\s*[@\w/-]+)*)",
                text,
            )
        )
        if match is None:
            raise ValueError(f"blanket or empty directive at {path}:{line}")
        lines = repo.text(path).splitlines()
        target = (
            line if text.startswith("eslint-disable-next-line") else line - 1
        )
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


def previous_reviews(repo: Repository, base: str | None, name: str) -> dict:
    raw_base = base_blob(repo, base, REGISTRY)
    return next(
        (
            row.get("reviews", {})
            for row in tomllib.loads(
                raw_base.decode() if raw_base else ""
            ).get("source", [])
            if row["name"] == name
        ),
        {},
    )


def python_fork_entries(
    repo: Repository,
    source: Source,
    today: date,
    base: str | None,
    strict: bool,
) -> Iterator[Entry]:
    lock = tomllib.loads(repo.text(source.path))
    forks = dependency_versions.multi_versions(
        dependency_versions.python_packages(lock)
    )
    previous = previous_reviews(repo, base, source.name)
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
        entry = temporary(f"{name} ({shown})", row, today, strict=strict)
        check_renewal(row, previous.get(name, {}))
        yield entry
    stale = source.reviews.keys() - forks.keys()
    require(not stale, f"remove stale Python fork reviews: {sorted(stale)}")


def coverage_entries(
    repo: Repository,
    source: Source,
    today: date,
    strict: bool,
    base: str | None,
) -> Iterator[Entry]:
    previous = previous_reviews(repo, base, source.name)
    for key, review in source.reviews.items():
        pull, _, path = key.partition(" ")
        require(
            re.fullmatch(r"[1-9][0-9]*", pull),
            "specify an exact pull request number",
        )
        exact(path)
        require(
            path.startswith(("scripts/", "search/")) and path.endswith(".py"),
            "specify one Python source path",
        )
        repo.read(path)
        blob = repo.git("hash-object", "--", path).decode().strip()
        require(blob == review.get("blob"), "stale coverage source blob")
        row = {"issue": source.issue, **review}
        yield temporary(key, row, today, strict=strict)
        check_renewal(row, previous.get(key, {}))


def npm_forks(repo: Repository) -> dict[str, tuple[str, ...]]:
    return dependency_versions.multi_versions(
        pair
        for path in dependency_versions.NPM_LOCKS
        for pair in dependency_versions.npm_packages(
            json.loads(repo.read(path))
        )
    )


def npm_fork_reason(
    source: Source, name: str, versions: tuple[str, ...]
) -> str:
    row = source.reviews.get(name, {})
    if row.get("versions") == list(versions) and reason(row.get("reason")):
        return row["reason"]
    return ""


def dependency_entries(
    repo: Repository,
    source: Source,
    today: date,
    base: str | None,
    strict: bool,
) -> Iterator[Entry]:
    if source.name == "python-audit":
        yield from audit_entries(repo, source, today, base, strict)
    elif source.name == "python-version-forks":
        yield from python_fork_entries(repo, source, today, base, strict)
    else:
        for name, versions in npm_forks(repo).items():
            if npm_fork_reason(source, name, versions):
                yield Entry(f"{name} ({', '.join(versions)})", source.issue)


def dependabot(
    repo: Repository,
    source: Source,
    today: date,
    strict: bool,
    base: str | None,
) -> Iterator[Entry]:
    previous = previous_reviews(repo, base, source.name)
    observed = set()
    for update in yaml.safe_load(repo.read(source.path))["updates"]:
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
                entry = temporary(key, row, today, strict=strict)
                check_renewal(row, previous.get(key, {}))
                yield entry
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
    if name == "basedpyright-scope":
        return tomllib.loads(text)["tool"]["basedpyright"]["ignore"]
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


def policy_entries(repo: Repository, source: Source) -> Iterator[Entry]:
    if source.name == "ruff-recipe-imports":
        yield from ruff_recipe_entries(repo, source)
        return
    text = repo.text(source.path)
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
            "basedpyright-scope",
            "vulture",
        }:
            verify_scope(repo, source.name, key)
        yield Entry(key, source.issue)


def ruff_file_ignores(
    repo: Repository, path: str
) -> Iterator[tuple[str, str]]:
    lint = tomllib.loads(repo.text(path))["lint"]
    for target, rules in lint.get("per-file-ignores", {}).items():
        exact(target)
        require(
            "/" in target and target in repo.paths,
            f"Ruff ignore must name an exact tracked path: {target}",
        )
        require(
            rules and len(rules) == len(set(rules)),
            f"provide distinct Ruff rules for {target}",
        )
        for rule in rules:
            require(
                re.fullmatch(r"[A-Z]+[0-9]{3,4}", rule),
                f"provide an exact Ruff code for {target}",
            )
            yield target, rule


def ruff_recipe_entries(repo: Repository, source: Source) -> Iterator[Entry]:
    recipes = catalog_summary.recipe_paths(repo.read(catalog_summary.RECIPE))
    for path, rule in ruff_file_ignores(repo, source.path):
        if rule == "I001":
            require(
                path in recipes, "Ruff I001 ignores require a catalog recipe"
            )
            yield Entry(f"{path} {rule}", source.issue)


def ruff_temporary_entries(
    repo: Repository,
    source: Source,
    today: date,
    strict: bool,
    base: str | None,
) -> Iterator[Entry]:
    configured = {
        f"{path} {rule}"
        for path, rule in ruff_file_ignores(repo, source.path)
        if rule != "I001"
    }
    missing = configured - source.reviews.keys()
    stale = source.reviews.keys() - configured
    require(not missing, f"review Ruff per-file ignores: {sorted(missing)}")
    require(not stale, f"remove stale Ruff reviews: {sorted(stale)}")
    previous = previous_reviews(repo, base, source.name)
    for key in sorted(configured):
        row = {"issue": source.issue, **source.reviews[key]}
        yield temporary(key, row, today, strict=strict)
        check_renewal(row, previous.get(key, {}))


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


def pytest_warning_entries(
    repo: Repository,
    source: Source,
    today: date,
    strict: bool,
    base: str | None,
) -> Iterator[Entry]:
    config = tomllib.loads(repo.text(source.path))["tool"]["pytest"]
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
    previous = previous_reviews(repo, base, source.name)
    for key in exceptions:
        validate_pytest_warning(key)
        row = {"issue": source.issue, **source.reviews[key]}
        yield temporary(key, row, today, strict=strict)
        check_renewal(row, previous.get(key, {}))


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


def discover(
    repo: Repository, sources: list[Source], inline: dict
) -> list[str]:
    paths = {REGISTRY, *(source.path for source in sources)}
    names = {source.name for source in sources}
    missing = set(inline) - names
    for path in repo.paths:
        file = Path(path)
        missing.update(CONFIG_SECTIONS.get(path, set()) - names)
        if path not in paths and is_candidate(file, repo):
            missing.add(path)
        if file.name == "eslint.config.js" and re.search(
            r":\s*(?:\[\s*)?['\"]off['\"]", repo.text(path)
        ):
            missing.add(f"{path} rule overrides")
    return [
        f"unregistered exception source {name}; register and validate it"
        for name in sorted(missing)
    ]


def is_candidate(file: Path, repo: Repository) -> bool:
    if file.name in {
        ".gitleaksignore",
        ".trivyignore",
        ".eslintignore",
        ".hadolint.yaml",
        ".semgrepignore",
        ".shellcheckrc",
    }:
        return True
    if file.suffix not in {".json", ".yaml", ".yml", ".toml", ".txt"}:
        return False
    if not str(file).startswith(
        ".github/workflows/"
    ) and SUPPRESSION_FILE.search(file.name):
        return True
    config = file.name.startswith(".") or "config" in file.stem
    return config and bool(SUPPRESSION_FIELD.search(repo.text(str(file))))


def entries_for(
    repo: Repository,
    source: Source,
    today: date,
    *,
    inline: dict,
    base: str | None,
    strict: bool,
) -> Iterator[Entry]:
    name = source.name
    timed_reader = {
        "ci-platform": platform_entries,
        "container": scanner_entries,
        "charts": scanner_entries,
        "python-coverage": coverage_entries,
        "ruff-temporary": ruff_temporary_entries,
        "pytest-warnings": pytest_warning_entries,
    }.get(name)
    if timed_reader is not None:
        return timed_reader(repo, source, today, strict, base)
    if name in {"python-audit", "python-version-forks", "npm-version-forks"}:
        return dependency_entries(repo, source, today, base, strict)
    if name == "embedded-programs":
        return embedded_entries(repo, source, today, base, strict)
    if name == "zizmor: ignore":
        review = source_review(repo, source, today, base, strict)
        return zizmor_entries(repo, source, inline.get(name, []), review)
    if name in {"dependabot-holds", "dependabot-policy"}:
        return dependabot(repo, source, today, strict, base)
    if name in {"noqa", "eslint-disable"}:
        return inline_entries(repo, source, inline.get(name, []))
    if name == "public-text":
        return public_text_entries(repo, source)
    if name == "gitleaks":
        return gitleaks_entries(repo, source)
    if source.kind == DEBT:
        return baseline(repo, source, base)
    require(
        name
        in {
            "basedpyright-scope",
            "dependabot-description",
            "eslint-scope",
            "hadolint",
            "knip-scope",
            "prettier-scope",
            "ruff-recipe-imports",
            "typescript-scope",
            "vulture",
            "yamllint-scope",
        },
        "add a reader for this source",
    )
    return policy_entries(repo, source)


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
        if row.name == "embedded-programs":
            require(row.kind == DEBT, "classify embedded programs as debt")
        if row.kind == POLICY and row.name not in {"noqa", "eslint-disable"}:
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
    inline = directives(repo)
    errors = discover(repo, sources, inline)
    result = {}
    for source in sources:
        try:
            rows = tuple(
                entries_for(
                    repo,
                    source,
                    today,
                    inline=inline,
                    base=base,
                    strict=strict,
                )
            )
        except ValueError as error:
            errors.append(f"{source.name}: {error}")
        except (
            KeyError,
            OSError,
            TypeError,
            subprocess.SubprocessError,
            source_artifact.ArtifactError,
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
        entries = tuple(
            python_fork_entries(
                repo, python, datetime.now(UTC).date(), base, True
            )
        )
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
    versions = npm_forks(repo)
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
        count = sum(row.count for row in baseline(repo, source, base))
    except ValueError as error:
        print(f"{source.path}: {error}")
        return 1
    print(f"ESLint bulk suppressions: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
