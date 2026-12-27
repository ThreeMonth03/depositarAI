"""Interleave two sequences while preserving each one's order."""

from collections.abc import Iterator


def orders(
    first: tuple[str, ...], second: tuple[str, ...]
) -> Iterator[tuple[str, ...]]:
    if not first or not second:
        yield first + second
        return
    for tail in orders(first[1:], second):
        yield (first[0], *tail)
    for tail in orders(first, second[1:]):
        yield (second[0], *tail)
