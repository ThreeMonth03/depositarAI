"""Help and the handbook show how a condition is read. All examples work."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from depositarai.api.conversation.places.matching import resolve_area
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.catalog.choices import CHOICES
from tests.support.handbook import commands_under

WEB = Path(__file__).parents[4] / "web/src"
HELP = WEB / "help"
CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}
ROWS = {
    "zh-tw.tsx": (
        {
            "時間": "time",
            "地區": "place",
            "格式": "formats",
        },
        "、",
        "zh",
    ),
    "en.tsx": (
        {
            "Period": "time",
            "Place": "place",
            "Format": "formats",
        },
        ", ",
        "en",
    ),
}


def _examples():
    for file, (names, comma, language) in ROWS.items():
        page = (HELP / file).read_text(encoding="utf-8")
        rows = dict(re.findall(r'\["([^"]+)", "([^"]+)"\]', page))
        for name, field in names.items():
            for example in rows[name].split(comma):
                yield file, field, example
        # The page takes the others from the table.
        for choice in CHOICES:
            if choice.examples:
                text = getattr(choice.examples, language)
                for example in text.split(comma):
                    yield file, choice.name, example


@pytest.mark.parametrize(("file", "field", "example"), list(_examples()))
def test_the_server_reads_each_example_of_a_condition(file, field, example):
    topic = {"zh-tw.tsx": "河川水質，", "en.tsx": "river water quality, "}
    found = read_mentions(topic[file] + example, CLOCK)
    assert {item.field for item in found} == {field}
    assert all(item.values for item in found)


@pytest.mark.parametrize(
    ("question", "area"),
    [
        ("河川水質，淡水區附近", "near:65000100"),
        # The page asks for the Chinese name, because it knows no English one.
        ("river water quality near 淡水區", "near:65000100"),
        ("river water quality near Tamsui District", None),
    ],
)
def test_near_works_with_the_chinese_name_of_a_district(question, area):
    assert resolve_area(question)[0] == area


@pytest.mark.parametrize("file", ROWS)
def test_the_first_example_has_all_three_conditions(file):
    # The help page prefers the second example of the active site.
    # Only the built-in examples promise these three conditions.
    catalog = (WEB / f"locale-{Path(file).stem}.ts").read_text(
        encoding="utf-8"
    )
    examples = catalog.split("searchExamples: [", 1)[1].split("]", 1)[0]
    queries = re.findall(r'query:\s*"([^"]+)"', examples)
    found = read_mentions(queries[1], CLOCK)
    assert {item.field for item in found} == {"time", "place", "formats"}


@pytest.mark.parametrize(
    ("page", "heading"),
    [
        ("reading-the-code.md", "See what the program reads"),
        ("reading-the-code.zh-TW.md", "看程式讀出哪些條件"),
    ],
)
def test_the_handbook_shows_what_its_example_prints(page, heading):
    command = commands_under(f"../{page}", heading)
    program = re.fullmatch("python - <<'END'\n(.*)END\n", command, re.S)[1]
    printed = subprocess.check_output([sys.executable, "-c", program])
    assert printed.decode() == commands_under(f"../{page}", heading, "text")
