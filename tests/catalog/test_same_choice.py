"""The page and the offline program choose the same datasets."""

import json
import runpy
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from itertools import combinations_with_replacement
from pathlib import Path
from typing import Any, get_args

import pytest

from depositarai.api.retrieval.index import condition_parts
from depositarai.catalog.build.builder import build_bundle
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CKAN_CHOICES
from depositarai.conditions.predicates import FormatName
from depositarai.operations.deployment.refresh.export import write_copy
from tests.support.catalog_export import SKILL
from tests.support.ckan import public_record


def file(name: str, kind: str = "", **fields: str):
    url = f"https://example.test/{name}"
    return {"name": name, "format": kind, "url": url, **fields}


def period(start: str | None, end: str | None, *names: str):
    """Leave a missing end out, as CKAN does."""
    dates = {"start_time": start, "end_time": end}
    fields: dict[str, Any] = {k: v for k, v in dates.items() if v is not None}
    if names:
        fields["resources"] = [file(name) for name in names]
    return fields


DATASETS: dict[str, dict[str, Any]] = {
    "both ends": period("2022-05", "2023-02-28"),
    "a start": period("2022", None),
    "an end": period(None, "2023-06"),
    "a far end": period("2025", "9999"),
    "spaces": period(" 2024 ", " 2024 "),
    "no such day": period("2024-02-30", "2024-02-30"),
    "a wrong order": period("2024", "2022"),
    "a wrong order in a year": period("2024-10", "2024-02"),
    "an unreadable end": period("2024", "bad"),
    "nothing": {},
    "named": {
        "organization": {"title": "Water Office"},
        "license_id": "cc-by",
        "license_title": "Attribution",
        "language": ["eng", "zho"],
        "data_type": ["table"],
    },
    "another": {
        "organization": {"title": "River Office"},
        "license_id": "cc-zero",
        "language": ["eng"],
        "data_type": ["map"],
    },
    "a doubled space": {"organization": {"title": "River  Office"}},
    "a full-width letter": {"organization": {"title": "Ｒiver Office"}},
    "an HTML entity": {"organization": {"title": "River &amp; Sea"}},
    "unspecified": {
        "license_id": "notspecified",
        "license_title": "Not specified",
    },
    "unknown": {"license_id": "UNKNOWN", "license_title": "Unknown"},
    "blank": {
        "organization": {"title": " "},
        "license_id": " ",
        "license_title": "Not specified",
    },
    "the open flag": {
        "license_id": "local",
        "license_title": "Free",
        "isopen": True,
    },
    "just the open flag": {"license_id": "UNKNOWN", "isopen": True},
    "an extra with the open flag": {
        "license_id": "local",
        "extras": [{"key": "isopen", "value": True}],
    },
    "extras named like filters": {
        "extras": [
            {"key": "language", "value": ["zho"]},
            {"key": "data_type", "value": "table"},
            {"key": "organization", "value": "Water Office"},
        ],
    },
    "a title named like another ID": {
        "license_id": "cc-zero",
        "license_title": "CC-BY",
    },
    "a title named open": {
        "license_id": "local",
        "license_title": "Open",
        "isopen": False,
    },
    "an ID named open": {"license_id": "open", "isopen": False},
    "a year in the title": {"title": "113年度雨量"},
    "a blank beside the title": {"title": "110年度雨量", "start_time": "  "},
    "an extra beside the title": {
        "title": "110年度雨量",
        "extras": [{"key": "start_time", "value": "2022"}],
    },
    "empty HTML beside the title": {
        "title": "113年度雨量",
        **period("<p></p>", "\u200b"),
    },
    "two years in the title": {"title": "108–109年度雨量"},
    "a distant file": {
        "title": "108年度雨量",
        **period(None, None, "2024.csv"),
    },
    "a wide range in the title": {"title": "２０２１–２０２３年度 rain"},
    "a title beside a start": {"title": "113年度雨量", **period("2021", None)},
    "a file of 2024": period("2020", "2020", "rain_2024.csv"),
    "a file of 2023": period("2020", "2020", "２０２３ rain", "a.csv"),
    "a day in a file name": period("2020", "2020", "rain20240101.csv"),
    "a plan": period("2020", "2020", "rain_2050.csv"),
    "a lot number": period("2020", "2020", "rain_9999.csv"),
    "no last change": {
        **period("2020", "2020", "rain_2024.csv"),
        "metadata_modified": "",
    },
    **{
        name: {"resources": files}
        for name, files in {
            "a MIME type": [file("rain", "text/csv")],
            "a zipped shapefile": [file("a.zip", "SHP")],
            "a shapefile named ZIP": [file("a.shp", "ZIP")],
            "a wrong format": [file("a.csv", "PDF", mimetype="text/csv")],
            "a doubtful format": [file("a.csv", "PDF")],
            "a map": [file("a.tif", "GeoTIFF")],
            "the address": [file("rain.csv")],
            "neither": [file("rain")],
            "other": [file("rain", "other")],
            "a web page": [
                file("video", url="https://www.youtube.com/watch?v=1")
            ],
            "no files": [],
            "one of two": [
                file("b", "PDF", description="Rain <b>chart</b>"),
                file("a", "CSV"),
            ],
            "two unlike files": [file("b", "PDF"), file("a", "other")],
        }.items()
    },
}


def licensed(identifier: str, title: str = "", *, is_open: bool = False):
    return {
        "license_id": identifier,
        "license_title": title,
        "isopen": is_open,
    }


ODD_LABELS: dict[str, dict[str, Any]] = {
    **{
        f"published by {title!r:.40}": {"organization": {"title": title}}
        for title in (
            "River Office",
            "RIVER OFFICE",
            "River\tOffice",
            "River\u200b Office",
            "River Of\u00adfice",
            "River\u00a0Office",
            "River\u3000Office（East）",
            "River Of\ufb01ce",
            "<b>River Office</b>",
            "River &amp;amp; Sea",
            "River & Sea",
            '"River", Sea',
            "River Office\n",
            "Ａ\u0301gua",
            "https://river.test",
            "river@example.test",
            "R" * 600,
        )
    },
    "a plain licence": licensed("cc-by", "Attribution"),
    "a licence in capitals": licensed("CC-BY", "Attribution"),
    "a licence with a line end": licensed("cc-by\n", "Attribution"),
    "a licence with an invisible sign": licensed("cc-\u200bby", "Attribution"),
    "a licence in bold": licensed("<b>cc-by</b>", "Attribution"),
    "a licence called unknown": licensed("unknown", "Unknown"),
    "an unreadable licence that is open": licensed(
        "cc-\tzero", "CC Zero", is_open=True
    ),
    "a licence with another ID as title": licensed("local", "cc-by"),
    "languages in several spellings": {
        "language": ["ENG", "zho\t", "en-GB", "zh_TW", "中文", "nan-Hant"]
    },
    "a language only in the text": {
        "title": "Rain in the river",
        "notes": "This is the rain that fell into the river in each year.",
    },
    "a type in bold": {
        "data_type": [
            "<i>map</i>",
            "table",
            "raw data",
            "地圖",
            "1:5000",
            "map (old)",
            "R&D",
        ]
    },
    "a type with an invisible sign": {"data_type": ["ma\u200bp"]},
    "a type in two spellings": {
        "data_type": ["map", "Map", "ＭＡＰ 1", "table/map"]
    },
}


@contextmanager
def offered(root: Path, datasets: Mapping[str, dict[str, Any]]):
    """Let both choose from the same records, each named by what it has."""
    packages = [
        public_record(
            number,
            name=f"rain-{number}",
        )
        | {"title": "rain", "metadata_modified": "2026-01-01", **fields}
        for number, fields in enumerate(datasets.values())
    ]
    source = root / "source.jsonl"
    source.write_text("".join(json.dumps(p) + "\n" for p in packages))
    (root / "bundle").mkdir(mode=0o700)
    built = build_bundle(source, root / "bundle")
    folder = Path(built["bundle_path"])
    sealed = CatalogBundle.load(
        folder, expected_manifest_sha256=built["manifest_sha256"]
    ).condition_metadata
    write_copy(folder, sealed, (), root / "catalog.sqlite")
    names = dict(zip((p["id"] for p in packages), datasets, strict=True))
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(root)
        program = runpy.run_path(str(SKILL.with_name("catalog.py")))
        yield sealed, names, program


@pytest.fixture(scope="module")
def choices(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    with offered(tmp_path_factory.mktemp("choices"), DATASETS) as both:
        yield both


def page(choices: Any, **conditions: Any):
    sealed, names, _ = choices
    [name] = conditions
    return {
        names[key]: condition_parts(key, row, conditions, None)[name]
        for key, row in sealed.items()
    }


def offline(choices: Any, **filters: Any):
    _, names, program = choices
    states, cursor = dict.fromkeys(names.values(), "outside"), None
    while True:
        found = program["search_datasets"](
            limit=10, cursor=cursor, include_uncertain=True, **filters
        )
        for item in found["items"]:
            state = "unknown" if item["unknown"] else "match"
            states[names[item["id"]]] = state
        cursor = found["next"]
        if cursor is None:
            return states


RANGES = [
    *combinations_with_replacement(range(2019, 2028), 2),
    (2024, 9999),
    (2025, 9999),
    (1000, 2020),
]


def test_both_choose_the_same_years(choices: Any):
    for first, last in RANGES:
        time = {"start": str(first), "end": str(last)}
        assert offline(choices, year=[first, last]) == page(
            choices, time=time
        ), (first, last)


@pytest.mark.parametrize("name", get_args(FormatName))
def test_both_choose_the_same_formats(choices: Any, name: str):
    wanted = {"mode": "any", "include": [name], "exclude": []}
    assert offline(choices, format=name) == page(choices, formats=wanted)


LABELS = [
    ("licence", "cc-by"),
    ("licence", "open"),
    ("publisher", "Water Office"),
    ("publisher", "River Office"),
    ("publisher", "River & Sea"),
    ("language", "zho"),
    ("data_type", "table"),
]


@pytest.mark.parametrize(("field", "value"), LABELS)
def test_both_choose_the_same_labels(choices: Any, field: str, value: str):
    wanted = {"mode": "any", "include": [value], "exclude": []}
    assert offline(choices, **{field: value}) == page(
        choices, **{field: wanted}
    )


def test_a_copy_without_the_labels_of_the_page(tmp_path: Path):
    path = tmp_path / "catalog.sqlite"
    with offered(tmp_path, DATASETS) as both:
        *_, program = both
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("ALTER TABLE datasets DROP COLUMN filter_labels")
            db.execute("UPDATE site SET value = 1 WHERE key = 'filter_facts'")
        program["validate"](path)
        for field, value in LABELS:
            wanted = {"mode": "any", "include": [value], "exclude": []}
            assert offline(both, **{field: value}) == page(
                both, **{field: wanted}
            ), (field, value)
        # Only here, a title finds its licence as before.
        assert offline(both, licence="Attribution")["named"] == "match"
        _, _, items = program["read_catalog"]()
        assert all(all(item["filter_labels"]["licence"]) for item in items)


def test_the_program_shows_what_its_filters_compare(tmp_path: Path):
    datasets = {
        name: ODD_LABELS[name]
        for name in (
            "published by 'River Office'",
            "published by 'River\\tOffice'",
            "a language only in the text",
        )
    }
    with offered(tmp_path, datasets) as both:
        _, names, program = both
        # The page offers no publisher whose name has a tab.
        publishers = program["overview"]()["publishers"]
        assert publishers["top"] == [["River Office", 1]]
        found = program["search_datasets"](publisher="River Office")
        assert [names[item["id"]] for item in found["items"]] == [
            "published by 'River Office'"
        ]
        [item] = program["search_datasets"](language="eng")["items"]
        shown = program["inspect_dataset"](item["ref"])
        assert shown["filter_labels"]["language"] == ["eng"]
        assert shown["unknown"] == [
            *("publisher", "licence", "data_type", "dates_missing")
        ]


def test_both_read_odd_labels_alike(tmp_path: Path):
    with offered(tmp_path, ODD_LABELS) as both:
        sealed, names, _ = both
        requests = {(choice.name, "None of these") for choice in CKAN_CHOICES}
        # The page knows a licence only by its ID, never by its title.
        requests.add(("licence", "Attribution"))
        for row in sealed.values():
            for choice in CKAN_CHOICES:
                requests.update((choice.name, v) for v in choice.values(row))
        assert min(len(names), len(requests)) >= 30
        for field, value in requests:
            # Only the program ignores upper and lower case.
            spellings = [
                other
                for name, other in requests
                if name == field and other.casefold() == value.casefold()
            ]
            wanted = {"mode": "any", "include": spellings, "exclude": []}
            assert offline(both, **{field: value}) == page(
                both, **{field: wanted}
            ), (field, value)


def test_a_missing_publisher_overrules_an_uncertain_licence(choices: Any):
    *_, program = choices
    by_licence = program["search_datasets"](
        licence="cc-by", include_uncertain=True
    )
    assert by_licence["uncertain_by_reason"] == {
        "licence_missing": len(DATASETS) - 7
    }
    result = program["search_datasets"](
        publisher="Water Office", licence="cc-by", include_uncertain=True
    )
    assert result["matched"] == 1
    assert result["uncertain"] == 0
    assert result["uncertain_by_reason"] == {}


@pytest.mark.parametrize(
    ("filters", "name", "state"),
    [
        ({"licence": "cc-by"}, "unspecified", "unknown"),
        ({"licence": "cc-by"}, "unknown", "unknown"),
        ({"licence": "cc-by"}, "blank", "unknown"),
        ({"licence": "cc-by"}, "nothing", "unknown"),
        ({"licence": "cc-by"}, "a title named like another ID", "outside"),
        ({"licence": "open"}, "the open flag", "match"),
        ({"licence": "open"}, "just the open flag", "match"),
        ({"licence": "open"}, "an extra with the open flag", "outside"),
        ({"licence": "open"}, "a title named open", "outside"),
        ({"licence": "open"}, "an ID named open", "unknown"),
        ({"publisher": "Water Office"}, "nothing", "outside"),
        ({"publisher": "Water Office"}, "blank", "outside"),
        ({"publisher": "River Office"}, "a doubled space", "match"),
        ({"publisher": "River Office"}, "a full-width letter", "match"),
        ({"publisher": "River & Sea"}, "an HTML entity", "match"),
        ({"language": "zho"}, "nothing", "unknown"),
        ({"language": "zho"}, "extras named like filters", "unknown"),
        ({"data_type": "table"}, "nothing", "outside"),
        ({"year": 2023}, "a year in the title", "unknown"),
        ({"year": 2023}, "a blank beside the title", "unknown"),
        ({"year": 2023}, "empty HTML beside the title", "unknown"),
        ({"year": 2023}, "two years in the title", "unknown"),
        ({"year": 2024}, "two years in the title", "outside"),
        ({"year": 2024}, "a distant file", "unknown"),
        ({"year": 2022}, "a year in the title", "outside"),
        ({"year": 2020}, "two years in the title", "match"),
        ({"year": 2020}, "a title beside a start", "outside"),
        ({"year": 2024}, "a year in the title", "match"),
        ({"year": 2024}, "spaces", "match"),
        ({"year": 2024}, "no such day", "unknown"),
        ({"year": 2024}, "a wrong order in a year", "unknown"),
        ({"year": 2024}, "an unreadable end", "unknown"),
        ({"year": [2025, 9999]}, "a wrong order", "unknown"),
        ({"year": 2024}, "a file of 2024", "unknown"),
        ({"year": [2024, 9999]}, "a plan", "outside"),
        ({"year": [2024, 9999]}, "a lot number", "outside"),
        ({"format": "ZIP"}, "a zipped shapefile", "match"),
        ({"format": "SHP"}, "a shapefile named ZIP", "match"),
        ({"format": "PDF"}, "a wrong format", "outside"),
        ({"format": "CSV"}, "a wrong format", "match"),
        ({"format": "CSV"}, "no files", "unknown"),
        ({"format": "CSV"}, "other", "unknown"),
    ],
)
def test_the_offline_program_gives_the_answer_of_the_page(
    choices: Any, filters: dict[str, Any], name: str, state: str
):
    """Hold on to the answers, so that both can't be wrong together."""
    assert offline(choices, **filters)[name] == state


def test_only_a_complete_period_can_come_from_the_title(choices: Any):
    _, names, program = choices
    _, _, items = program["read_catalog"]()
    assert {
        names[item["id"]] for item in items if program["from_title"](item)
    } == {
        "a year in the title",
        "a blank beside the title",
        "an extra beside the title",
        "empty HTML beside the title",
        "two years in the title",
        "a distant file",
    }


def test_each_file_has_its_own_formats(choices: Any):
    """The sealed catalog has the files of a dataset in another order."""
    _, names, program = choices
    [key] = [key for key, name in names.items() if name == "one of two"]
    files = program["inspect_dataset"](key, allow_id=True)["files"]
    assert {file["name"]: file["formats"] for file in files} == {
        "a": ["CSV"],
        "b": ["PDF"],
    }
    chart = next(file for file in files if file["name"] == "b")
    assert chart["description"] == "Rain <b>chart</b>"


def test_the_program_says_that_the_title_gives_the_years(
    choices: Any, capsys: pytest.CaptureFixture[str]
):
    *_, program = choices
    result = program["search_datasets"](year=[2022, 2024], limit=10)
    program["human"](result)
    text = capsys.readouterr().out
    assert "Period 2024 – 2024 (from the title)" in text
    assert "Period 2022-05 – 2023-02-28\n" in text
