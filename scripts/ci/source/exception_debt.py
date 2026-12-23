"""Read the per-tool debt formats used by exception lifecycle checks."""

import posixpath
import re
from collections.abc import Iterator

import tomllib

from depositarai.serialization import strict_json

TOKEN = re.compile(r"@?[a-zA-Z0-9][a-zA-Z0-9_.+:/@~-]*")


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def exact(value: str) -> None:
    require(
        isinstance(value, str) and TOKEN.fullmatch(value),
        "blanket or empty selector; provide an exact key",
    )


def debt_keys(name: str, data: bytes) -> Iterator[tuple[str, str, int]]:
    """Read the native baseline as path, identity and multiplicity."""
    if name == "import-linter":
        yield from import_debt_keys(tomllib.loads(data.decode()))
        return
    for path, rows in strict_json(data).items():
        for key, count in rows.items():
            # ESLint runs in web/ and names other files relative to it.
            target = posixpath.normpath(f"web/{path}")
            yield target, key, count["count"]


def import_debt_keys(value: dict) -> Iterator[tuple[str, str, int]]:
    for contract in value["tool"]["importlinter"]["contracts"]:
        for edge in contract.get("ignore_imports", []):
            caller, callee = edge.split(" -> ")
            exact(caller)
            exact(callee)
            root = "" if caller.startswith("scripts.") else "src/"
            yield root + caller.replace(".", "/") + ".py", callee, 1
