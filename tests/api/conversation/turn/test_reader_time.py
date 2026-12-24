"""Keep the work of every pattern that reads a message in proportion."""

import importlib
import pkgutil
import re
from functools import lru_cache
from re import _constants as codes  # ty: ignore
from re import _parser as parser  # ty: ignore
from types import SimpleNamespace

import pytest

from depositarai.api import conversation
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.query_text import checked_query
from tests.support.growth import cost_ratio

# Repeated words are the worst case for a reader that can split a list or a
# run of filler in many ways.
FRAGMENTS = (
    "CSV和",
    "CSV、.zip 或 ",
    "PDF and ",
    "a, ",
    "a_b.",
    "和a",
    "的",
    "不要",
    "not the ",
    "drop exclusion exclusion ",
    "所有的限制",
    "all the ",
    "2015年到",
    "2015-",
    "1",
    "十年",
    "近三年的",
    "last year of the ",
    "January 2015 to ",
    "最近的",
    "台北和",
    "台北市的附近",
    "near the ",
    "24.5, 120.5 ",
    "資料",
    "「a」",
    "(",
)


def patterns():
    seen = set()
    for module in pkgutil.walk_packages(
        conversation.__path__, conversation.__name__ + "."
    ):
        members = vars(importlib.import_module(module.name)).items()
        for name, value in members:
            if isinstance(value, re.Pattern) and value not in seen:
                seen.add(value)
                yield pytest.param(value, id=f"{module.name}:{name}")


def words(nodes, repeated=False):
    """Yield the literal words of a pattern and whether a loop holds each."""
    run = ""
    for code, value in nodes:
        if code is codes.IN and value[0][0] is codes.LITERAL:
            code, value = value[0]
        if code is codes.LITERAL:
            run += chr(value)
            continue
        yield run, repeated
        run = ""
        for inner, loops in inside(code, value):
            yield from words(inner, repeated or loops)
    yield run, repeated


def inside(code, value):
    if code is codes.BRANCH:
        return [(branch, False) for branch in value[1]]
    if code in {codes.MAX_REPEAT, codes.MIN_REPEAT, codes.POSSESSIVE_REPEAT}:
        return [(value[2], value[1] > 1)]
    if code is codes.SUBPATTERN:
        return [(value[-1], False)]
    if code in {codes.ASSERT, codes.ASSERT_NOT}:
        return [(value[1], False)]
    return [(value, False)] if code is codes.ATOMIC_GROUP else []


def hostile(pattern):
    """Return each word that starts the pattern and each one that it loops."""
    found = sorted(set(words(parser.parse(pattern.pattern, pattern.flags))))
    firsts = {word.strip() for word, _ in found} - {""}
    loops = {word.strip() for word, repeated in found if repeated} - {""}
    return sorted(firsts), sorted(loops)


@pytest.mark.parametrize("pattern", list(patterns()))
def test_a_pattern_does_not_retry_repeated_words(pattern):
    """A second way to read a word doubles the work for each repetition."""
    firsts, loops = hostile(pattern)
    # Among hundreds of synonyms, every few of them are enough.
    firsts = firsts[:: 1 + len(firsts) * len(loops) // 500]

    def scan(count, ending):
        for loop in loops:
            run = (loop + " " * loop.isascii()) * count + "!" + ending
            for first in firsts:
                pattern.search(f"{first} {run}")

    if loops:
        # Twice the words cost at most eight times as much when no word is
        # read in two ways, and over thirty times when one is.
        assert cost_ratio(scan, 8, 16, rounds=2) < 12


@pytest.mark.parametrize(
    "keep", [lambda search: search, lru_cache], ids=["plain", "cached"]
)
def test_a_pattern_that_reads_a_word_in_two_ways_fails(keep):
    slow = re.compile("not (?:the |the )*all")
    pattern = SimpleNamespace(
        pattern=slow.pattern, flags=slow.flags, search=keep(slow.search)
    )
    with pytest.raises(AssertionError):
        test_a_pattern_does_not_retry_repeated_words(pattern)


@pytest.mark.parametrize("fragment", FRAGMENTS)
def test_the_longest_message_is_read_in_proportion(fragment):
    clock = {"reference_date": "2026-10-21", "timezone": "Asia/Taipei"}

    def read(size, ending):
        message = (fragment * size)[: size - len(ending) - 1] + "!" + ending
        return read_mentions(checked_query(message), clock)

    ratio = cost_ratio(read, MAX_QUERY_CHARS // 4, MAX_QUERY_CHARS)
    assert ratio < 16
