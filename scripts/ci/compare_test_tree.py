"""Compare per-profile test ID and outcome manifests across test-tree moves."""

import argparse
import csv
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from search.operations.shared.paths import repository_root

PATH_MAP = repository_root() / "docs/development/test-tree-paths.tsv"
FIELDS = ("tier", "job", "profile", "status", "test_id")
STATUSES = {"selected", "passed", "skipped", "failed", "xfailed", "xpassed"}


def rows(
    path: Path, fields: tuple[str, ...], *, run_id: str | None = None
) -> Iterator[list[str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream, delimiter="\t")
        if run_id is not None and next(reader, None) != ["run_id", run_id]:
            raise ValueError(f"{path}: missing or stale manifest run ID")
        if next(reader, None) != list(fields):
            raise ValueError(
                f"{path}: expected TSV columns {', '.join(fields)}"
            )
        for row in reader:
            if len(row) != len(fields) or not all(row):
                raise ValueError(f"{path}:{reader.line_num}: invalid record")
            yield row


def read_moves(path):
    entries = [(old, new) for old, new in rows(path, ("old_path", "new_path"))]
    moves = dict(entries)
    if len(moves) != len(entries) or len(set(moves.values())) != len(entries):
        raise ValueError(f"{path}: path map must be one-to-one")
    return moves


def normalize(test_id, moves, unittest_modules):
    path, separator, name = test_id.partition("::")
    if separator:
        return moves.get(path, path) + separator + name
    module, dot, name = test_id.rpartition(".")
    path, class_dot, cls = module.rpartition(".")
    if dot and class_dot and path in unittest_modules:
        return f"{unittest_modules[path]}::{cls}::{name}"
    return test_id


def manifest(path, moves, run_id):
    modules = {
        old.removesuffix(".py").replace("/", "."): new
        for old, new in moves.items()
        if old.endswith(".py")
    }
    collected = Counter()
    for tier, job, profile, status, test_id in rows(
        path, FIELDS, run_id=run_id
    ):
        if status not in STATUSES:
            raise ValueError(f"{path}: unknown outcome {status!r}")
        row = tier, job, profile, status, normalize(test_id, moves, modules)
        collected[row] += 1
    if not collected:
        raise ValueError(f"{path}: empty test manifest")
    return collected


def report(before, after):
    counts = Counter()
    for row, count in after.items():
        counts[row[:4]] += count
    print("tier\tjob\tprofile\tstatus\tcount")
    for fields, count in sorted(counts.items()):
        print(*fields, count, sep="\t")

    for label, diff in (
        ("only before", before - after),
        ("only after", after - before),
    ):
        for row, count in sorted(diff.items()):
            print(label, *row, count, sep="\t", file=sys.stderr)
    if before != after:
        return 1
    print(f"Equal: {before.total()} test records")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--map", type=Path, default=PATH_MAP)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    try:
        moves = read_moves(args.map)
        return report(
            manifest(args.before, moves, args.run_id),
            manifest(
                args.after, {new: new for new in moves.values()}, args.run_id
            ),
        )
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
