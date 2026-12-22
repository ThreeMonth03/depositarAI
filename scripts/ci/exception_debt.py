"""Read the per-tool debt formats used by exception lifecycle checks."""

import json
import re
from collections.abc import Iterator

import tomllib

from scripts.ci import public_text

TOKEN = re.compile(r"@?[a-zA-Z0-9][a-zA-Z0-9_.+:/@~-]*")


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def exact(value: str) -> None:
    require(
        isinstance(value, str) and TOKEN.fullmatch(value),
        "blanket or empty selector; provide an exact key",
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
    if name in {"layout", "ruff", "import-linter"}:
        yield from toml_debt_keys(name, tomllib.loads(data.decode()))
        return
    value = json.loads(data)
    if name == "dockerfile-style":
        yield from dockerfile_debt_keys(value)
        return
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
