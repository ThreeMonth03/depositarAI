"""Move or rewrite files from a branch that predates the Python test move."""

import argparse
import re
from pathlib import Path

from scripts.ci.compare_test_tree import PATH_MAP, read_moves

# New files on pending branches that need a narrower destination.
ADDED_PATHS = {
    "tests/unit/deployment/fixtures/edge_tls_runbook.sh": (
        "tests/deployment/edge_tls/fixtures/edge_tls_runbook.sh"
    ),
}
DIRECTORIES = {
    "tests/unit/operations/metadata": "tests/metadata_sync",
    "tests/unit/jobs": "tests/operations/jobs",
    "search/tests/fixtures": "tests/support/fixture_data",
    "search/tests/public_entry": "tests/support/public_entry",
    "tests/unit": "tests",
}
HISTORICAL = {
    "search/tests/compare_conversation.py",
    "tests/unit/catalog/fixtures/produce_fess_v8.py",
    "tests/unit/catalog/test_legacy_query.py",
    "tests/catalog/fixtures/produce_fess_v8.py",
    "tests/catalog/test_legacy_query.py",
    "tests/support/compare_conversation.py",
}


def destination(path, moves):
    name = Path(path)
    if path in moves:
        return moves[path]
    if path.startswith("search/tests/test_conversation_"):
        return "tests/api/conversation/" + name.name
    if name.parent == Path("tests/unit/deployment") and name.name.startswith(
        "test_ci_"
    ):
        return "tests/ci/" + name.name
    for old, new in DIRECTORIES.items():
        if path.startswith(old + "/"):
            return new + path[len(old) :]
    if path.startswith("search/tests/") or (
        name.parent == Path("tests") and name.match("test_*.py")
    ):
        raise ValueError(
            f"{path}: specify its subject folder with --to OLD=NEW"
        )
    return path


def replacements(moves):
    mapping = {**DIRECTORIES, **moves}
    for old, new in DIRECTORIES.items():
        mapping[old.replace("/", ".")] = new.replace("/", ".")
    for old, new in moves.items():
        if not old.endswith(".py") or not new.endswith(".py"):
            continue
        old_module = old.removesuffix(".py").replace("/", ".")
        new_module = new.removesuffix(".py").replace("/", ".")
        mapping[old_module] = new_module
        old_parent, _, old_name = old_module.rpartition(".")
        new_parent, _, new_name = new_module.rpartition(".")
        mapping[f"from {old_parent} import {old_name}"] = (
            f"from {new_parent} import {new_name}"
        )
    return mapping


def rewrite(path, new, pattern, mapping):
    if new.as_posix() in HISTORICAL:
        return
    with path.open(
        encoding="utf-8", errors="surrogateescape", newline=""
    ) as stream:
        source = stream.read()
    updated = pattern.sub(lambda match: mapping[match[0]], source)
    if updated != source:
        with path.open(
            "w", encoding="utf-8", errors="surrogateescape", newline=""
        ) as stream:
            stream.write(updated)


def relative_path(value):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"{value!r}: use a checkout-relative file path")
    return path.as_posix()


def read_pairs(values):
    pairs = {}
    for value in values:
        old, separator, new = value.partition("=")
        if not separator:
            raise ValueError("--to expects OLD=NEW")
        pairs[relative_path(old)] = relative_path(new)
    return pairs


def file_plan(mode, files, moves):
    targets = set()
    for name in dict.fromkeys(files):
        old = Path(relative_path(name))
        if mode == "move":
            new = Path(relative_path(destination(old.as_posix(), moves)))
        else:
            new = old
        if not old.is_file() or old.is_symlink():
            raise ValueError(f"{old}: expected a regular file")
        if new in targets or (
            new != old and (new.exists() or new.is_symlink())
        ):
            raise ValueError(f"{new}: destination already exists")
        targets.add(new)
        yield old, new


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("move", "rewrite"))
    parser.add_argument("files", nargs="+")
    parser.add_argument("--map", type=Path, default=PATH_MAP)
    parser.add_argument("--to", action="append", default=[], metavar="OLD=NEW")
    args = parser.parse_args()
    try:
        moves = {**read_moves(args.map), **ADDED_PATHS, **read_pairs(args.to)}
        plan = list(file_plan(args.mode, args.files, moves))
        moves.update(
            (old.as_posix(), new.as_posix()) for old, new in plan if old != new
        )
        mapping = replacements(moves)
        alternatives = "|".join(
            re.escape(name) for name in sorted(mapping, key=len, reverse=True)
        )
        pattern = re.compile(rf"(?<![\w/])(?:{alternatives})(?![\w-])")
        for old, new in plan:
            rewrite(old, new, pattern, mapping)
            if old != new:
                new.parent.mkdir(parents=True, exist_ok=True)
                old.rename(new)
                print(f"{old} -> {new}")
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
