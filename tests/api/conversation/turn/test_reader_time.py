"""Keep every pattern that reads a message fast at the longest message."""

import importlib
import pkgutil
import re
import time

import pytest

from search.api import conversation
from search.api.conversation.turn.mentions import read_mentions
from search.catalog.query import MAX_QUERY_CHARS
from search.planning.contract import checked_query

# Repeated words are the worst case for a pattern that can split a list or a
# run of filler in many ways.
FRAGMENTS = (
    "CSV和",
    "CSV、.zip 或 ",
    "PDF and ",
    "a, ",
    "a_b.",
    "和a",
    "的",
    "不",
    "不要",
    "no ",
    "not the ",
    "所有的限制",
    "取消",
    "all the ",
    "2015年到",
    "2015-",
    "1",
    "一",
    "十年",
    "近三年的",
    "last year of the ",
    "January 2015 to ",
    "以前",
    "最近的",
    "台北和",
    "台北市的附近",
    "24.5, 120.5 ",
    "格式",
    "資料",
    "「",
    "「a」",
    "(",
    "水質",
    "中文的",
)
LIMIT_S = 0.25


def message(fragment, size=MAX_QUERY_CHARS):
    return checked_query((fragment * size)[: size - 1] + "!")


def patterns():
    for module in pkgutil.walk_packages(
        conversation.__path__, conversation.__name__ + "."
    ):
        members = vars(importlib.import_module(module.name)).items()
        for name, value in members:
            if isinstance(value, re.Pattern) and isinstance(
                value.pattern, str
            ):
                yield pytest.param(value, id=f"{module.name}:{name}")


def seconds(read, text):
    started = time.process_time()
    read(text)
    return time.process_time() - started


@pytest.mark.parametrize("pattern", list(patterns()))
def test_a_pattern_reads_the_longest_message_quickly(pattern):
    for fragment in FRAGMENTS:
        # Grow the text, so that a slow pattern fails before it hangs.
        for size in (32, 64, 128, 256, MAX_QUERY_CHARS):
            taken = seconds(
                lambda text: list(pattern.finditer(text)),
                message(fragment, size),
            )
            assert taken < LIMIT_S, (fragment, size, taken)


@pytest.mark.parametrize("fragment", FRAGMENTS)
def test_the_longest_message_is_read_quickly(fragment):
    clock = {"reference_date": "2026-10-21", "timezone": "Asia/Taipei"}
    for size in (32, 128, MAX_QUERY_CHARS):
        text = message(fragment, size)
        taken = seconds(lambda text: read_mentions(text, clock), text)
        assert taken < 8 * LIMIT_S, (size, taken)
