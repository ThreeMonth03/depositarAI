"""List functions that resemble the Python functions a branch adds or changes.

The reviewer decides for each pair whether both must change together. The list
decides nothing.

Two functions are alike when they share words (names, strings and numbers) and
structure (the order of their syntax nodes). What few functions share counts
more (TF-IDF). The structure alone misses a rule that is written in another
way, and the words alone miss a copy with other names. A copy that shares no
word at all stays below the limit.

A manual review of 27 functions with known duplicates found a real partner
for each. The sample was selected by structure, so nobody knows how many
differently written duplicates the check misses.
"""

from __future__ import annotations

import argparse
import ast
import math
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOTS = ("src", "scripts", "tests", "deploy")
MIN_LINES = 5
# The two dataset URL checks share words but differ in structure.
# Equal weights would put this pair just at the threshold.
WORDS, STRUCTURE = 0.6, 0.4
# In ten merged pull requests, 14 of the 21 pairs above this limit were worth a
# look. A limit of 0.45 would add 15 pairs, and only four of those were.
MIN_SIMILARITY = 0.5
SHOWN = 3
# A test runner or a program calls these by name, and they look alike anyway.
CALLED_BY_NAME = re.compile(r"main|test.*|setUp.*|tearDown.*")
# Other names could start a GitHub command or imitate a line of the log.
PLAIN = re.compile(r"[\w./-]+:\d+ \w+", re.ASCII)
WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
Bags = list[Counter[object]]
Definition = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True, eq=False)
class Function:
    path: str
    node: Definition

    def __str__(self) -> str:
        text = f"{self.path}:{self.node.lineno} {self.node.name}"
        return text if PLAIN.fullmatch(text) else "a function with other signs"


def functions(
    paths: set[str], source: Callable[[str], str], skipped: set[str]
) -> list[Function]:
    """Collect the functions of all files that Python can read."""
    found = []
    for path in sorted(paths):
        try:
            nodes = list(ast.walk(ast.parse(source(path), path)))
        except (OSError, RecursionError, SyntaxError, ValueError):
            skipped.add(path)
            continue
        for node in nodes:
            if not isinstance(node, Definition):
                continue
            lines = (node.end_lineno or node.lineno) - node.lineno + 1
            if lines >= MIN_LINES and not CALLED_BY_NAME.fullmatch(node.name):
                found.append(Function(path, node))
    return found


def syntax_nodes(function: Function) -> Iterator[ast.AST]:
    """Yield the nodes in source order, without docstrings."""
    waiting: list[ast.AST] = [function.node]
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if not isinstance(node, ast.expr_context):
            yield node
            waiting.extend(reversed(list(ast.iter_child_nodes(node))))


def words(node: ast.AST) -> Iterator[str]:
    if isinstance(node, ast.Constant):
        yield repr(node.value)
    for field in ("name", "id", "arg", "attr"):
        name = getattr(node, field, None)
        if isinstance(name, str):
            yield from (word.lower() for word in WORD.findall(name))


def features(function: Function) -> tuple[Counter, Counter]:
    nodes = list(syntax_nodes(function))
    kinds = [type(node).__name__ for node in nodes]
    return (
        Counter(word for node in nodes for word in words(node)),
        Counter(zip(*(kinds[start:] for start in range(5)), strict=False)),
    )


def weighted(bags: Bags) -> Iterator[dict[object, float]]:
    """Turn each bag into a vector of length 1. Rare terms weigh more."""
    spread = Counter(term for bag in bags for term in bag)
    for bag in bags:
        vector = {
            term: (1 + math.log(count)) * math.log(len(bags) / spread[term])
            for term, count in bag.items()
        }
        length = math.hypot(*vector.values()) or 1
        yield {term: weight / length for term, weight in vector.items()}


def products(bags: Bags, chosen: set[int]) -> Iterator[tuple[int, int, float]]:
    """Yield what each shared term adds to the score of a pair."""
    vectors = list(weighted(bags))
    holders = defaultdict(list)
    for index in chosen:
        for term, weight in vectors[index].items():
            holders[term].append((index, weight))
    for other, vector in enumerate(vectors):
        for term in holders.keys() & vector.keys():
            for index, weight in holders[term]:
                yield index, other, weight * vector[term]


def similarities(
    everything: list[Function], chosen: set[int]
) -> dict[int, dict[int, float]]:
    """Score each chosen function against all functions, from 0 to 1."""
    scores = {index: defaultdict[int, float](float) for index in chosen}
    kinds = zip(*map(features, everything), strict=True)
    for share, bags in zip((WORDS, STRUCTURE), kinds, strict=True):
        for index, other, product in products(list(bags), chosen):
            scores[index][other] += share * product
    return dict(scores)


def new(now: list[Function], before: list[Function]) -> set[int]:
    """Choose the functions that occur more often than before.

    A moved function isn't new, but a copy is, also if the original stays.
    """
    old = [(function.path, ast.dump(function.node)) for function in before]
    stayed, left = set(old), Counter(text for _, text in old)
    chosen = set()
    rows = [
        ((function.path, ast.dump(function.node)), index)
        for index, function in enumerate(now)
    ]
    # A function that stayed in its file counts before its copies.
    for (_, text), index in sorted(rows, key=lambda row: row[0] not in stayed):
        if left[text]:
            left[text] -= 1
        else:
            chosen.add(index)
    return chosen


def pairs(everything: list[Function], chosen: set[int]) -> Iterator[str]:
    listed = set()
    for index, scores in sorted(similarities(everything, chosen).items()):
        function = everything[index]
        # Neighbours in one file are often alike, and their author sees them.
        partners = [
            other
            for other in sorted(scores, key=scores.__getitem__, reverse=True)
            if scores[other] >= MIN_SIMILARITY
            and everything[other].path != function.path
        ][:SHOWN]
        unlisted = [row for row in partners if {index, row} not in listed]
        if unlisted:
            yield str(function)
        for other in unlisted:
            listed.add(frozenset({index, other}))
            yield f"  {scores[other]:.2f}  {everything[other]}"


def git(*args: str) -> str:
    return os.fsdecode(subprocess.check_output(["git", *args]))


def python_paths(*listing: str) -> set[str]:
    paths = git(*listing, "--", *ROOTS).split("\0")
    return {path for path in paths if path.endswith(".py")}


def report(base: str) -> Iterator[str]:
    touched = python_paths("diff", "--name-only", "--no-renames", "-z", base)
    paths = python_paths("ls-files", "-z")
    skipped: set[str] = set()

    def old_source(path: str) -> str:
        return git("show", f"{base}:{path}")

    def source(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    now = functions(paths & touched, source, skipped)
    old_paths = touched & python_paths("ls-tree", "-rz", "--name-only", base)
    chosen = new(now, functions(old_paths, old_source, skipped))
    yield f"Similar functions: compared {len(chosen)} new or changed ones."
    if chosen:
        rest = functions(paths - touched, source, skipped)
        lines = list(pairs(now + rest, chosen))
        if lines:
            yield "Must both of a pair change together? Then share the code."
        yield from lines
    if skipped:
        yield f"Skipped {len(skipped)} files that Python can't read."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    for line in report(parser.parse_args().base):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
