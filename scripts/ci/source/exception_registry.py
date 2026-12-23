"""Read tracked exception sources and validate shared registry metadata."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import tomllib

from depositarai.operations.shared.paths import repository_root
from scripts.ci.source.exception_debt import exact, require

ROOT = repository_root()
REGISTRY = "scripts/ci/source/exception-registry.toml"
TEMPORARY = "temporary risk acceptance"
FALSE_POSITIVE = "confirmed false positive"
POLICY = "confirmed policy exception"
DEBT = "debt baseline"
KINDS = {TEMPORARY, FALSE_POSITIVE, POLICY, DEBT}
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
CONFIG_SECTIONS = {
    "ruff.toml": {"ruff"},
    "pyproject.toml": {
        "import-linter",
        "pytest-warnings",
    },
    ".github/dependabot.yml": {"dependabot-holds", "dependabot-policy"},
    "web/tsconfig.json": {"typescript-scope"},
    ".yamllint.yml": {"yamllint-scope"},
    ".hadolint.yaml": {"hadolint"},
    "web/knip.json": {"knip-scope"},
    "web/eslint.config.js": {"eslint-scope"},
    "web/.prettierignore": {"prettier-scope"},
    "scripts/ci/source/python-unused.sh": {"vulture"},
    "scripts/ci/github/contribution.py": {"dependabot-description"},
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


def issue_number(value: object) -> bool:
    return type(value) is int and value > 0


def reason(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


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


@dataclass(frozen=True)
class Run:
    """One reading of the sources on a date, compared with a base commit."""

    repo: Repository
    today: date
    base: str | None = None
    # The weekly report also lists expired acceptances.
    strict: bool = True
    inline: dict = field(default_factory=dict)

    def previous(self, path: str) -> bytes | None:
        """Read a file at the base commit, if there is one."""
        # Before the rename, these lists were directly in scripts/ci/.
        # Delete the second path in the first pull request after the rename.
        moved = path.startswith("scripts/ci/")
        old = (f"scripts/ci/{Path(path).name}",) if moved else ()
        for name in (path, *old):
            if self.base and self.repo.git("ls-tree", self.base, "--", name):
                return self.repo.git("show", f"{self.base}:{name}")
        return None

    def previous_source(self, name: str) -> dict:
        text = (self.previous(REGISTRY) or b"").decode()
        return next(
            (
                row
                for row in tomllib.loads(text).get("source", [])
                if row["name"] == name
            ),
            {},
        )

    def accept(self, key: str, row: dict, *previous: dict | None) -> Entry:
        """Validate an acceptance that expires, and each renewal of it."""
        entry = temporary(key, row, self.today, strict=self.strict)
        for old in previous:
            check_renewal(row, old or {})
        return entry

    def accept_group(
        self, source: Source, index: int, row: dict, *previous: dict | None
    ) -> Entry:
        """Accept one group of a list. Every group names the list's Issue.

        The weekly review reports that Issue when it is closed.
        """
        require(
            row.get("issue") == source.issue,
            f"group {index} needs #{source.issue}, the Issue of this list in "
            f"{REGISTRY}",
        )
        return self.accept(f"group {index}", row, *previous)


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
