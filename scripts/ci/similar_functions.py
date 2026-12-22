"""List functions that resemble the Python functions a branch adds or changes.

The reviewer decides for each pair whether both must change together. The list
decides nothing.

Two functions are alike when they share words (names, strings and numbers) and
structure (the order of their syntax nodes). What few functions share counts
more (TF-IDF). The structure alone misses a rule that is written in another
way, and the words alone miss a copy with other names. A copy that shares no
word at all stays below the limit.

On the source of #838, 27 functions with a known duplicate were judged by
hand, and this finds a real partner for each. They were first found by their
structure, so nobody knows how many differently written duplicates it misses.
"""

from __future__ import annotations

import argparse
import ast
import math
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from scripts.ci import python_size

MIN_LINES = 5
# With equal weights, the example of #1206 would just reach the limit below.
WORDS, STRUCTURE = 0.6, 0.4
# In ten merged pull requests, 14 of the 21 pairs above this limit were worth a
# look. A limit of 0.45 would add 15 pairs, and only four of those were.
MIN_SIMILARITY = 0.5
SHOWN = 3
# Nobody reads the list of a rename that touches every function.
MAX_CHANGED = 300
# A test runner or a program calls these by name, and they look alike anyway.
CALLED_BY_NAME = re.compile(r"main|test.*|setUp.*|tearDown.*")
WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
Bags = list[Counter[object]]


@dataclass(frozen=True, eq=False)
class Function:
    path: str
    node: python_size.Definition

    def __str__(self) -> str:
        return f"{self.path}:{self.node.lineno} {self.node.name}"


def functions(path: str, source: str) -> Iterator[Function]:
    for node in python_size.Definitions(path, source).nodes.values():
        lines = (node.end_lineno or node.lineno) - node.lineno + 1
        if lines >= MIN_LINES and not CALLED_BY_NAME.fullmatch(node.name):
            yield Function(path, node)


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


def changed(repo: Path, base: str, everything: list[Function]) -> set[int]:
    """Choose the functions that the base has nowhere in the changed files."""
    names = python_size.git(
        repo, "diff", "--name-only", "--no-renames", "-z", base, "--"
    )
    paths = set(names.decode().split("\0"))
    before = {
        ast.dump(function.node)
        for path in paths & python_size.python_paths(repo, base)
        for function in functions(
            path, python_size.git(repo, "show", f"{base}:{path}").decode()
        )
    }
    return {
        index
        for index, function in enumerate(everything)
        if function.path in paths and ast.dump(function.node) not in before
    }


def report(everything: list[Function], chosen: set[int]) -> Iterator[str]:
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
        new = [other for other in partners if {index, other} not in listed]
        if new:
            yield str(function)
        for other in new:
            listed.add(frozenset({index, other}))
            yield f"  {scores[other]:.2f}  {everything[other]}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    repo = Path.cwd()
    base = python_size.comparison_base(repo, parser.parse_args().base)
    everything = [
        function
        for path in sorted(python_size.python_paths(repo))
        for function in functions(path, python_size.working_source(repo, path))
    ]
    chosen = changed(repo, base, everything)
    print(f"Similar functions: compared {len(chosen)} new or changed ones.")
    if len(chosen) > MAX_CHANGED:
        print(f"No list, because these are more than {MAX_CHANGED}.")
        return 0
    lines = list(report(everything, chosen))
    if lines:
        print("Must both of a pair change together? Then share the code.")
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
