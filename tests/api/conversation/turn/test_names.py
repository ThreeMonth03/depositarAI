"""Exercise the examples beside each value through the question reader."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import tomllib

from depositarai.api.conversation.cues import (
    _ENGLISH_PLACE,
    _KNOWN_PLACE,
    stated_rank,
)
from depositarai.api.conversation.dates.civil_dates import _date_matches, _era
from depositarai.api.conversation.dates.time import (
    literal_spec,
    relative_literals,
)
from depositarai.api.conversation.overview.sentences import _numbers
from depositarai.api.conversation.places.english_regions import (
    stated_region_name,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.catalog.names import WORDS
from depositarai.catalog.regions import lookup_query_place
from tests.api.conversation.turn.test_mentions import CLOCK


def examples():
    for path in sorted(WORDS.glob("*/*.toml")):
        rows = tomllib.loads(path.read_text(encoding="utf-8"))
        for value, row in rows.items():
            yield pytest.param(
                path.stem,
                value,
                row["match"],
                row["miss"],
                id=f"{path.parent.name}/{path.stem}/{value}",
            )


def _dates(field: str, query: str):
    for mention in read_mentions(query, CLOCK):
        if mention.field != "time" or not mention.values:
            continue
        start, end = mention.values
        if len(start) == len(end) == 7:
            month = str(int(start[5:]))
            yield month if field == "month" else f"{month} {int(end[5:])}"


def _relative(field: str, query: str):
    periods = relative_literals(query)
    for text in periods:
        _, unit, offset = literal_spec(text)
        yield f"{unit}_{offset}" if field == "period" else str(offset)
    if field == "number" and not periods:
        yield from _numbers(query)


def _places(field: str, query: str):
    if field == "county":
        for place in _ENGLISH_PLACE.finditer(query):
            yield " ".join(lookup_query_place(place[0])) or "notice"
    elif field == "domestic":
        if re.search(_KNOWN_PLACE, query):
            yield "notice"
    else:
        for mention in read_mentions(query, CLOCK):
            if mention.field == "place" and (
                name := stated_region_name(mention.text)
            ):
                yield name


def values(field: str, query: str):
    if field in {"month", "season"}:
        yield from _dates(field, query)
    elif field in {"period", "fiscal", "number"}:
        yield from _relative(field, query)
    elif field == "ordinal":
        if rank := stated_rank(query):
            yield str(rank)
    elif field == "era":
        yield from filter(None, map(_era, _date_matches(query)))
    elif field in {"domestic", "county", "region"}:
        yield from _places(field, query)
    else:
        for mention in read_mentions(query, CLOCK):
            if mention.field == field:
                yield " ".join(mention.values) or "notice"


@pytest.mark.parametrize(("field", "value", "match", "miss"), list(examples()))
def test_value_in_its_own_language(
    field: str, value: str, match: str, miss: str
):
    field = {
        "format": "formats",
        "program": "formats",
        "archive": "formats",
        "informal": "place",
        "place": "domestic",
    }.get(field, field)
    assert list(values(field, match)) == [value]
    assert value not in values(field, miss)


def _read(folder: Path, *questions: str):
    # The readers compile their patterns at import. Give the trial its own
    # interpreter so it can't change the readers of another test.
    script = """
import json
import sys
from pathlib import Path
from depositarai.catalog import names

names.WORDS = Path(sys.argv[1])
from depositarai.api.conversation.turn.mentions import read_mentions

print(json.dumps([
    [(m.field, m.values, m.cue) for m in read_mentions(question)]
    for question in sys.argv[2:]
]))
"""
    output = subprocess.check_output(
        [sys.executable, "-c", script, str(folder), *questions],
        text=True,
        env={**os.environ, "PYTHONPATH": str(WORDS.parents[1])},
    )
    return json.loads(output)


def test_a_folder_can_name_a_format_and_refuse_it(tmp_path: Path):
    folder = tmp_path / "ja"
    folder.mkdir()
    (folder / "format.toml").write_text(
        '[CSV]\nliteral = ["カンマ区切り"]\n', encoding="utf-8"
    )

    refusal = folder / "exclusion.toml"
    refusal.write_text(
        '[exclude]\nprefix = ["除外する"]\nsuffix = ["は除く"]\n',
        encoding="utf-8",
    )
    question = "2020年のカンマ区切りの水質データ、PDFは除く"
    year = ["time", ["2020", "2020"], ""]
    csv = ["formats", ["CSV"], ""]
    pdf = ["formats", ["PDF"], "exclude"]
    assert _read(
        tmp_path, question, "除外するPDF", "PDFは除く予定", "水質データ"
    ) == [
        [year, csv, pdf],
        [pdf],
        [["formats", ["PDF"], "unclear_refusal"]],
        [],
    ]

    (folder / "format.toml").unlink()
    assert _read(tmp_path, question, "逗號分隔", "yesterday", "last year") == [
        [year, pdf],
        [],
        [],
        [["time", [], ""]],
    ]
    refusal.unlink()
    assert _read(tmp_path, "PDFは除く", "除外するPDF") == [
        [["formats", ["PDF"], "unclear_refusal"]],
        [["formats", ["PDF"], "unclear_refusal"]],
    ]
