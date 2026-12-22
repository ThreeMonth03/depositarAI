"""Read the per-tool debt formats used by exception lifecycle checks."""

import json
import posixpath
import re
from collections.abc import Iterable, Iterator

import tomllib

from scripts.ci import public_text

TOKEN = re.compile(r"@?[a-zA-Z0-9][a-zA-Z0-9_.+:/@~-]*")


# Issue #913 widens the rules in this version of web/eslint.config.js. Findings
# that they add may enter the baseline once. Remove this after the merge.
ESLINT_BEFORE_ENROLLMENT = "a6a471ccf89f4fb2cdd5633727242e094c57237e"
ESLINT_ENROLLED_RULES = {
    "jsx-a11y-x/no-noninteractive-element-interactions",
    "jsx-a11y-x/no-noninteractive-tabindex",
    "max-lines",
    "sonarjs/deprecation",
    "sonarjs/super-linear-regex",
}


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def exact(value: str) -> None:
    require(
        isinstance(value, str) and TOKEN.fullmatch(value),
        "blanket or empty selector; provide an exact key",
    )


def enrolls_eslint(config: str, added: Iterable[tuple[str, str]]) -> bool:
    """Accept new rules, and any rule outside the former strict scope."""
    return config == ESLINT_BEFORE_ENROLLMENT and all(
        rule in ESLINT_ENROLLED_RULES or not path.startswith("web/src/")
        for path, rule in added
    )


def dockerfile_debt_keys(value: list) -> Iterator[tuple[str, str, int]]:
    seen = set()
    for path, rule, digest, count in value:
        exact(rule)
        require(public_text.DIGEST.fullmatch(digest), "invalid finding hash")
        identity = (path, rule, digest)
        require(identity not in seen, "duplicate Dockerfile finding")
        require(type(count) is int and count > 0, "invalid finding count")
        seen.add(identity)
        yield path, f"{rule} {digest}", count


def debt_keys(name: str, data: bytes) -> Iterator[tuple[str, str, int]]:
    """Read the native baseline as path, identity and multiplicity."""
    if name in {"ruff", "import-linter"}:
        yield from toml_debt_keys(name, tomllib.loads(data.decode()))
        return
    value = json.loads(data)
    if name == "dockerfile-style":
        yield from dockerfile_debt_keys(value)
        return
    for path, rows in value.items():
        for key, count in rows.items():
            # ESLint runs in web/ and names other files relative to it.
            target = posixpath.normpath(f"web/{path}")
            yield target, key, count["count"]


def toml_debt_keys(name: str, value: dict) -> Iterator[tuple[str, str, int]]:
    if name == "ruff":
        lint = value["lint"]
        require(
            set(lint)
            <= {"select", "ignore", "mccabe", "per-file-ignores", "isort"},
            "register new Ruff exclusion fields",
        )
        # Import-root names change sort order but suppress nothing.
        require(
            set(lint.get("isort", {})) <= {"known-first-party"},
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
