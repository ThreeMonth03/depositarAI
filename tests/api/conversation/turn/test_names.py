"""Exercise the examples beside each value through the question reader."""

import json
import os
import re
import shutil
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
from depositarai.api.conversation.overview.evidence import Evidence
from depositarai.api.conversation.overview.numbers import _numbers
from depositarai.api.conversation.places.english_regions import (
    stated_region_name,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.catalog.names import WORDS
from depositarai.catalog.regions import lookup_query_place
from depositarai.operations.shared.paths import repository_root
from tests.api.conversation.fixtures.mentions import CLOCK


def examples(root: Path = WORDS):
    for path in sorted(root.glob("*/*.toml")):
        rows = tomllib.loads(path.read_text(encoding="utf-8"))
        for value, row in rows.items():
            if "match" not in row and "miss" not in row:
                continue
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
        yield from _numbers([Evidence(None, query)])


def _places(field: str, query: str):
    if field == "county":
        for place in _ENGLISH_PLACE.finditer(query):
            yield " ".join(lookup_query_place(place[0])) or "notice"
    elif field == "domestic":
        if re.search(_KNOWN_PLACE, query):
            yield "places"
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
            if mention.field == field and not mention.bare:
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


def _read_each(
    folder: Path, *questions: tuple[str, str], package: Path = WORDS.parent
):
    program = repository_root() / "tests/api/conversation/fixtures"
    output = subprocess.check_output(
        [
            sys.executable,
            program / "read_words.py",
            folder,
            json.dumps(questions),
        ],
        text=True,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": str(package.parent)},
    )
    return json.loads(output)


def _read(folder: Path, *questions: str):
    return _read_each(folder, *(("mentions", text) for text in questions))


def _japanese_folder(root: Path):
    folder = root / "ja"
    folder.mkdir()
    (folder / "format.toml").write_text(
        '[CSV]\nliteral = ["カンマ区切り"]\n', encoding="utf-8"
    )
    return folder


def test_a_folder_can_name_a_format(tmp_path: Path):
    folder = _japanese_folder(tmp_path)
    question = "2020年のカンマ区切りの水質データ"
    year = ["time", ["2020", "2020"], ""]
    csv = ["formats", ["CSV"], "unclear_refusal"]
    assert _read(tmp_path, question, "水質データ") == [[year, csv], []]
    (folder / "format.toml").unlink()
    assert _read(tmp_path, question, "逗號分隔", "yesterday", "last year") == [
        [year],
        [],
        [],
        [["time", [], ""]],
    ]


@pytest.mark.parametrize("suffix", [".txt", ".tsv"])
def test_a_language_with_only_a_word_list_opens_the_choice(tmp_path, suffix):
    shutil.copytree(WORDS, tmp_path, dirs_exist_ok=True)
    folder = tmp_path / "de"
    folder.mkdir()
    (folder / f"extra{suffix}").write_text("Wasser")
    assert _read(tmp_path, "Wasser nicht als PDF") == [
        [["formats", ["PDF"], "unclear_refusal"]]
    ]


def test_only_an_installed_language_opens_the_choice(tmp_path: Path):
    shutil.copytree(WORDS, tmp_path, dirs_exist_ok=True)
    question = "Wasser 2020 nicht als PDF"
    year = ["time", ["2020", "2020"], ""]
    pdf = ["formats", ["PDF"], ""]
    assert _read(tmp_path, question) == [[year, pdf]]
    folder = tmp_path / "de"
    folder.mkdir()
    (folder / "month.toml").write_text('[5]\nnames=["Mai"]')
    pdf = ["formats", ["PDF"], "unclear_refusal"]
    assert _read(tmp_path, question) == [[year, pdf]]


@pytest.mark.parametrize(
    ("file", "original", "added", "word"),
    [
        (
            "county.toml",
            '[63000]\nnames=["Taipei"]',
            '[64000]\nnames=["Tai pei"]',
            "Tai pei",
        ),
        (
            "region.toml",
            '["北部"]\ndirection=["north east"]',
            '["南部"]\ndirection=["northeast"]',
            "northeast",
        ),
        (
            "romanizations.tsv",
            "63000\tcity\ttaibei",
            "64000\t-\tTAIBEI CITY",
            "TAIBEI CITY",
        ),
        (
            "romanizations.tsv",
            "63000\t-\ttaibei",
            "64000\t-\ttaibei",
            "taibei",
        ),
    ],
)
def test_ambiguous_place_stops_import(
    tmp_path: Path, file: str, original: str, added: str, word: str
):
    for language, content in (("en", original), ("ja", added)):
        path = tmp_path / language / file
        path.parent.mkdir()
        path.write_text(content, encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError) as error:
        _read(tmp_path, "near Taipei")
    message = error.value.stderr
    assert word in message
    assert f"en/{file}" in message and f"ja/{file}" in message


def test_unknown_romanization_code(tmp_path: Path):
    path = tmp_path / "ja/romanizations.tsv"
    path.parent.mkdir()
    path.write_text("99999\t-\ttaibei", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError) as error:
        _read(tmp_path, "near Taibei")
    assert "ja/romanizations.tsv" in error.value.stderr
    assert "code" in error.value.stderr


def test_latin_words_do_not_match_inside_other_words(tmp_path: Path):
    folder = tmp_path / "es"
    folder.mkdir()
    (folder / "informal.toml").write_text(
        '[notice]\nnames = ["nord"]\n', encoding="utf-8"
    )
    assert _read(tmp_path, "Nordic data", "Nord data") == [
        [],
        [["place", [], ""]],
    ]


def test_ranking_uses_only_english_counties(tmp_path: Path):
    for language, name in (("de", "Taipeh"), ("en", "Taipei")):
        folder = tmp_path / language
        folder.mkdir()
        (folder / "county.toml").write_text(
            f'[63000]\nnames = ["{name}"]\n', encoding="utf-8"
        )
    [(_, english)] = _read_each(tmp_path, ("area", "63000"))
    assert english == "Taipei"


@pytest.mark.parametrize("query", ["fırst result", "fİrst result"])
def test_unknown_ordinal(query: str):
    assert stated_rank(query) is None


def test_names_use_the_same_key_at_import_and_lookup(tmp_path: Path):
    folder = tmp_path / "de"
    folder.mkdir()
    for file, content in {
        "era": '[ce]\nnames=["A.D."]',
        "period": '[year_-1]\nnames=["Año pasado"]',
        "fiscal": '[-1]\nnames=["ejercicio anterior"]',
        "format": '[PDF]\nnames=["fichier-pdf"]\n'
        '["CSV XLSX"]\nspreadsheet=["hoja"]',
        "month": '[5]\nnames=["Mai"]',
    }.items():
        (folder / f"{file}.toml").write_text(content, encoding="utf-8")
    assert _read(
        tmp_path,
        "AD 2020年",
        "Año pasado",
        "ejercicio anterior",
        "fichier-pdf",
        "hoja",
        "Mai 2020",
    ) == [
        [["time", ["2020", "2020"], ""]],
        [["time", ["2024", "2024"], ""]],
        [["time", ["2024", "2024"], ""]],
        [["formats", ["PDF"], ""]],
        [["formats", ["CSV", "XLSX"], ""]],
        [["time", ["2020-05", "2020-05"], ""]],
    ]


def test_year_with_known_month_or_unread_season(tmp_path: Path):
    folder = tmp_path / "de"
    folder.mkdir()
    (folder / "month.toml").write_text('[5]\nnames=["Mai"]', encoding="utf-8")
    month = ["time", ["2020-05", "2020-05"], ""]
    year = ["time", ["2020", "2020"], ""]
    assert _read(tmp_path, "Mai 2020", "2020年冬季", "Foobar 2020") == [
        [month],
        [["time", [], ""]],
        [year],
    ]


@pytest.mark.parametrize(
    "question", ["floods in 2020 may explain it", "2020 march flies"]
)
def test_a_word_after_the_year_does_not_narrow_it(question: str):
    year = read_mentions(question, CLOCK)[0]
    assert (year.text, year.values) == ("2020", ("2020", "2020"))


def test_one_source_for_positions_eras_and_programs(tmp_path: Path):
    folder = tmp_path / "fr"
    folder.mkdir()
    for field, text in {
        "ordinal": '[1]\nnames = ["premier"]',
        "era": '[ce]\nnames = ["AD"]',
        "program": '[notice]\nfile = ["octave"]',
    }.items():
        (folder / f"{field}.toml").write_text(text, encoding="utf-8")
    assert _read_each(
        tmp_path,
        ("rank", "premier result"),
        ("contents", "how many rows in the premier result"),
        ("period", "premier half of that year"),
        ("series", "Rain AD 2020年"),
        ("programs", "Octave data"),
    ) == [
        1,
        True,
        ["2020-01", "2020-06"],
        ["rain", "ce", "2020"],
        ["OCTAVE"],
    ]


@pytest.mark.parametrize(
    ("file", "row", "expected"),
    [
        ("territories.txt", "France|", "name"),
        ("romanizations.tsv", "63000\t-\tTaipei|", "name"),
        ("romanizations.tsv", "63000\t-\t", "name"),
        ("romanizations.tsv", "63000\tTaipei", "fields"),
        ("month.toml", "[1]\nnames = [1]", "name"),
        ("season.toml", '[3]\nnames = ["spring"]', "two months"),
    ],
)
def test_bad_word_line(tmp_path: Path, file: str, row: str, expected: str):
    path = tmp_path / "ja" / file
    path.parent.mkdir()
    path.write_text("# heading\n" + row, encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError) as error:
        _read(tmp_path, "water")
    message = error.value.stderr
    line = 3 if file == "month.toml" else 2
    assert f"ja/{file}, line {line}" in message
    assert expected in message


def test_japanese_folder_in_the_api_package(tmp_path: Path):
    folder = _japanese_folder(tmp_path)
    package = tmp_path / "src/depositarai"
    shutil.copytree(WORDS.parent, package)
    shutil.copytree(folder, package / "words/ja")
    assert list(examples(package / "words"))
    names = ("カンマ区切り", "comma-separated values", "逗號分隔")
    questions = [("mentions", name) for name in names]
    read = _read_each(package / "words", *questions, package=package)
    assert read == [[["formats", ["CSV"], ""]]] * 3
    subprocess.run(
        [sys.executable, "-c", "import depositarai.api.conversation.app"],
        env={**os.environ, "PYTHONPATH": str(package.parent)},
        check=True,
    )


def test_romanization_cannot_redirect_a_county(tmp_path: Path):
    (tmp_path / "en").mkdir()
    (tmp_path / "ja").mkdir()
    (tmp_path / "en/county.toml").write_text(
        '[63000]\nnames = ["Taipei"]', encoding="utf-8"
    )
    (tmp_path / "ja/romanizations.tsv").write_text(
        "64000\t-\tTai pei", encoding="utf-8"
    )
    with pytest.raises(subprocess.CalledProcessError) as error:
        _read(tmp_path, "near Taipei")
    message = error.value.stderr
    assert "en/county.toml" in message
    assert "ja/romanizations.tsv" in message
    assert "Tai pei" in message
