"""The page and the offline program choose the same datasets."""

import json
import runpy
from itertools import combinations_with_replacement
from pathlib import Path
from typing import Any, get_args

import pytest

from depositarai.api.retrieval.index import condition_parts
from depositarai.catalog.build.builder import build_bundle
from depositarai.catalog.bundle import CatalogBundle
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


@pytest.fixture(scope="module")
def choices(tmp_path_factory: pytest.TempPathFactory):
    """Let both choose from the same records, each named by what it has."""
    root = tmp_path_factory.mktemp("choices")
    packages = [
        public_record(
            number,
            name=f"rain-{number}",
        )
        | {"title": "rain", "metadata_modified": "2026-01-01", **fields}
        for number, fields in enumerate(DATASETS.values())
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
    names = dict(zip((p["id"] for p in packages), DATASETS, strict=True))
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(root)
        program = runpy.run_path(str(SKILL.with_name("catalog.py")))
        yield sealed, names, program


def page(choices: Any, **conditions: Any):
    sealed, names, _ = choices
    [name] = conditions
    return {
        names[key]: condition_parts(key, row, conditions, None)[name]
        for key, row in sealed.items()
    }


def offline(choices: Any, **filters: Any):
    _, names, program = choices
    states, cursor = dict.fromkeys(DATASETS, "outside"), None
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


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("licence", "cc-by"),
        ("licence", "open"),
        ("publisher", "Water Office"),
        ("publisher", "River Office"),
        ("publisher", "River & Sea"),
        ("language", "zho"),
        ("data_type", "table"),
    ],
)
def test_both_choose_the_same_labels(choices: Any, field: str, value: str):
    wanted = {"mode": "any", "include": [value], "exclude": []}
    assert offline(choices, **{field: value}) == page(
        choices, **{field: wanted}
    )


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
