"""Judge invented descriptions by the rules that the page explains."""

import json
from contextlib import closing

import pytest

from depositarai.api.retrieval.results import catalog_card
from depositarai.catalog.licences import licence_name
from depositarai.conditions.completeness import _tables, completeness
from tests.metadata_sync.sync_fixture import dataset
from tests.support.enrichment import resource_enrichment
from tests.support.sealed_catalog_fixture import SealedCatalogFixture

TAIWAN = [[119.9, 21.8], [122.1, 21.8], [122.1, 25.4], [119.9, 25.4]]


def _file(name="data.csv", **changes):
    return {
        "id": "00000000-0000-4000-9000-000000000001",
        "name": name,
        "format": "CSV",
        **changes,
    }


# The change of a record, the entry, its state, the English words and where
# the site found it. A tuple as the first value has the columns of a file.
CASES = {
    "no licence": ({"license_id": "notspecified"}, "licence", "missing"),
    "unknown licence": (
        {"license_id": "UNKNOWN", "license_title": "UNKNOWN"},
        "licence",
        "missing",
    ),
    # The mark alone names no terms.
    "open": (
        {"license_id": "notspecified", "isopen": True},
        "licence",
        "missing",
        "Only marked as open, no licence named",
    ),
    # The title contradicts the ID, so a card names only the ID.
    "other version": (
        {"license_id": "cc-by-nc-sa", "license_title": "CC BY 4.0"},
        "licence",
        "stated",
        "CC BY-NC-SA",
    ),
    "other terms": (
        {"license_id": "cc-by", "license_title": "All rights reserved"},
        "licence",
        "stated",
        "CC BY",
    ),
    "version": (
        {"license_id": "cc-by", "license_title": "CC BY 4.0"},
        "licence",
        "stated",
        "CC BY 4.0",
    ),
    "other": (
        {"license_id": "other", "license_title": "Other Licenses"},
        "licence",
        "stated",
        "Another licence",
    ),
    "own": ({"license_id": "house-rules"}, "licence", "stated", "house-rules"),
    "short title again": (
        {"title": "水雨水", "notes": "水雨水"},
        "notes",
        "missing",
        "Only repeats the title",
    ),
    "title again": (
        {"title": "River water", "notes": "River  Water."},
        "notes",
        "missing",
        "Only repeats the title",
    ),
    "title and little more": (
        {"title": "2024 bird survey", "notes": "Bird survey, v2"},
        "notes",
        "missing",
        "Adds little to the title",
    ),
    "two extra letters": (
        {"title": "Water", "notes": "Water pH"},
        "notes",
        "missing",
        "Adds little to the title",
    ),
    "isolated letters": (
        {"title": "aXbYc", "notes": "abc"},
        "notes",
        "stated",
        "abc",
    ),
    "short, but new": (
        {"title": "2024 bird survey", "notes": "Owls"},
        "notes",
        "stated",
        "Owls",
    ),
    "no words": ({"notes": "……"}, "notes", "missing"),
    "one character": (
        {"notes": "無"},
        "notes",
        "missing",
        "Adds little to the title",
    ),
    "only a contact": (
        {"notes": "me@example.org"},
        "notes",
        "stated",
        "Given",
    ),
    "long": ({"notes": "水" * 90}, "notes", "stated", "水" * 60 + "…"),
    "full width": (
        {"notes": "水文站" + "。" * 58},
        "notes",
        "stated",
        "水文站" + "。" * 57 + "…",
    ),
    "one word": ({"notes": "a" * 121}, "notes", "stated", "a" * 120 + "…"),
    "two lines": (
        {"notes": "Rain " + "a" * 111 + " stations"},
        "notes",
        "stated",
        "Rain " + "a" * 111 + "…",
    ),
    "number in Chinese": (
        {"notes": "水" * 58 + "123.4567公尺"},
        "notes",
        "stated",
        "水" * 58 + "…",
    ),
    "link": (
        {"notes": "水" * 50 + "[Map](https://example.test/river)"},
        "notes",
        "stated",
        "水" * 50 + "Map",
    ),
    "link label across a line": (
        {"notes": "水" * 55 + " [River stations](https://example.test/map)"},
        "notes",
        "stated",
        "水" * 55 + " River…",
    ),
    "short link": (
        {"process_step": "See [map](https://example.test/river)."},
        "process",
        "stated",
        "See map.",
    ),
    "space before punctuation": (
        {"notes": "a" * 119 + " !"},
        "notes",
        "stated",
        "a" * 119 + "…",
    ),
    "contact": (
        {"notes": "Call 02-1234-5678"},
        "notes",
        "stated",
        "Call",
    ),
    "formats": (
        {"resources": [_file(), _file("b", id="b", format="PDF")]},
        "formats",
        "stated",
        "CSV, PDF",
    ),
    "extension": (
        {
            "resources": [
                _file(format="", url="https://files.example.org/a.csv")
            ]
        },
        "formats",
        "read",
        "CSV",
        "files",
    ),
    # The name and the type of the file agree on CSV.
    "contradicted format": (
        {
            "resources": [
                _file(
                    format="PDF",
                    url="https://files.example.org/a.csv",
                    mimetype="text/csv",
                )
            ]
        },
        "formats",
        "read",
        "CSV",
        "files",
    ),
    "format of one file": (
        {
            "resources": [
                _file(),
                _file("b", id="b", format="", url="https://example.org/b.pdf"),
            ]
        },
        "formats",
        "stated",
        "CSV, PDF",
    ),
    "unknown format": (
        {"resources": [_file(format="")]},
        "formats",
        "missing",
    ),
    "publisher format": (
        {"resources": [_file(format="Lab sheet")]},
        "formats",
        "stated",
        "Lab sheet",
    ),
    "no files": (
        {"resources": []},
        "formats",
        "missing",
        "The dataset has no files",
    ),
    "start": ({"start_time": "2020"}, "time", "stated", "Since 2020"),
    "end": ({"end_time": "2020-05"}, "time", "stated", "Until 2020-05"),
    "period": (
        {"start_time": "2021-02", "end_time": "2023-05"},
        "time",
        "stated",
        "2021-02 to 2023-05",
    ),
    "one year": (
        {"start_time": "2020", "end_time": "2020"},
        "time",
        "stated",
        "2020",
    ),
    "wrong date": ({"start_time": "soon"}, "time", "unreadable"),
    "year in the title": (
        {"title": "民國110至112年"},
        "time",
        "read",
        "2021 to 2023",
        "title",
    ),
    # The name of a column doesn't tell the period.
    "date column": (("date", "rain_mm"), "time", "missing"),
    "shape": (
        {
            "spatial": json.dumps(
                {"type": "Polygon", "coordinates": [[*TAIWAN, TAIWAN[0]]]}
            )
        },
        "place",
        "stated",
        "Yilan, Hsinchu County, Miaoli, Changhua and 15 more",
    ),
    "abroad": (
        {"x_min": 2, "y_min": 48, "x_max": 3, "y_max": 49},
        "place",
        "stated",
        "Mapped area",
    ),
    "wrong shape": ({"spatial": "Taipei"}, "place", "unreadable"),
    "town in the title": (
        {"title": "臺北市北投區的溫泉"},
        "place",
        "read",
        "Taipei",
        "text",
    ),
    "county in the title and the tags": (
        {"title": "宜蘭縣雨量", "tags": [{"name": "宜蘭縣"}]},
        "place",
        "read",
        "Yilan",
        "text",
    ),
    "coordinate columns": (
        ("site", "decimalLatitude", "decimalLongitude"),
        "place",
        "read",
        "decimalLatitude, decimalLongitude",
        "coordinates",
    ),
    "both in one": (
        ("測站", "經緯度"),
        "place",
        "read",
        "經緯度",
        "coordinates",
    ),
    "grid": (
        ("測站", "X座標", "Y座標"),
        "place",
        "read",
        "X座標, Y座標",
        "coordinates",
    ),
    "grid with a contact": (
        ("X座標 02-2345-6789", "Y座標"),
        "place",
        "read",
        "X座標 ..., Y座標",
        "coordinates",
    ),
    "grid with height": (
        ("X座標", "Y座標", "Z座標"),
        "place",
        "read",
        "X座標, Y座標",
        "coordinates",
    ),
    "lowercase": (
        ("latitude", "longitude"),
        "place",
        "read",
        "latitude, longitude",
        "coordinates",
    ),
    "coordinates": (
        ("測站", "坐標"),
        "place",
        "read",
        "坐標",
        "coordinates",
    ),
    "abbreviations": (
        ("site", "lat_deg", "lng_deg"),
        "place",
        "read",
        "lat_deg, lng_deg",
        "coordinates",
    ),
    "not a latitude": (("flat", "longitude"), "place", "missing"),
    "outside": (("1.001", "2.002"), "place", "missing"),
    "file place": (
        ("station", "120.4512", "23.5034"),
        "place",
        "read",
        "Chiayi City",
        "files",
    ),
    "one axis": (("site", "latitude"), "place", "missing"),
    "one axis in Chinese": (("測站", "緯度座標"), "place", "missing"),
    "each axis in Chinese": (
        ("測站", "經度座標", "緯度座標"),
        "place",
        "read",
        "緯度座標, 經度座標",
        "coordinates",
    ),
    # A point in the sea has no town.
    "values": (
        ("1", "119.0512", "23.0034"),
        "place",
        "read",
        "119.0512, 23.0034",
        "coordinates",
    ),
    "other columns": (("site", "latency", "flat"), "place", "missing"),
    "tags": (
        {"tags": [{"name": "rain"}], "keywords": ["Q7925"]},
        "tags",
        "stated",
        "rain",
    ),
    "only topics": (
        {"keywords": ["Q7925", "Q42"]},
        "tags",
        "stated",
        "2 Wikidata topics",
    ),
    "one topic": (
        {"keywords": ["Q42"]},
        "tags",
        "stated",
        "1 Wikidata topic",
    ),
    "a keyword beginning with Q": (
        {"keywords": ["Q2-rain"]},
        "tags",
        "stated",
        "Q2-rain",
    ),
    "mixed": (
        {"tags": [{"name": "rain"}], "keywords": ["Q42", "wind"]},
        "tags",
        "stated",
        "rain, wind",
    ),
    "four": (
        {"keywords": ["rain", "mist", "wind", "snow"]},
        "tags",
        "stated",
        "mist, rain, snow, wind",
    ),
    "keyword shared with tags": (
        {
            "tags": [{"name": "rain"}, {"name": "mist"}],
            "keywords": ["rain", "snow", "wind"],
        },
        "tags",
        "stated",
        "mist, rain, snow, wind",
    ),
    "five": (
        {"keywords": ["rain", "mist", "wind", "snow", "hail"]},
        "tags",
        "stated",
        "hail, mist, rain, snow and 1 more",
    ),
    "long labels": (
        {"keywords": ["water", "w" * 120]},
        "tags",
        "stated",
        "water,…",
    ),
    "masked tags": (
        {"tags": [{"name": "02-1234-5678"}]},
        "tags",
        "stated",
        "Given",
    ),
    "language": (
        {"title": "河川水溫", "notes": "這份資料記錄河川的水溫。"},
        "language",
        "read",
        "Chinese",
        "text",
    ),
    "languages of the table": (
        {"language": ["jpn", "nld", "ind", "vie", "deu", "spa"]},
        "language",
        "stated",
        "German, Indonesian, Japanese, Dutch and 2 more",
    ),
    "unknown language": (
        {"language": ["tlh"]},
        "language",
        "stated",
        "tlh",
    ),
    "data type": (
        {"data_type": ["structured", "maps"]},
        "data_type",
        "stated",
        "maps, Structured data",
    ),
    "process": (
        {"process_step": "Read twice."},
        "process",
        "stated",
        "Read twice.",
    ),
    "publisher": (
        {"organization": {"title": "Rain Lab"}},
        "publisher",
        "stated",
        "Rain Lab",
    ),
    "publisher and author": (
        {"organization": {"title": "Rain Lab"}, "author": "Ann Example"},
        "publisher",
        "stated",
        "Rain Lab",
    ),
    "author": (
        {"author": "Ann Example, ann@example.org"},
        "publisher",
        "stated",
        "Author: Ann Example",
    ),
    "author instead of a contact": (
        {"organization": {"title": "02-1234-5678"}, "author": "Ann Example"},
        "publisher",
        "stated",
        "Author: Ann Example",
    ),
    "many authors": (
        {"author": "Ann Example, " * 20},
        "publisher",
        "stated",
        "Author: " + ", ".join(["Ann Example"] * 20),
    ),
    "neither organization nor author": ({}, "publisher", "missing"),
    "number as author": ({"author": "10-23"}, "publisher", "missing"),
    "contact as author": (
        {"author": "ann@example.org"},
        "publisher",
        "missing",
    ),
    "page as author": (
        {"author": "https://example.org/ann"},
        "publisher",
        "missing",
    ),
}


@pytest.fixture(scope="module")
def catalog():
    """Build one catalog with a dataset for each case."""
    rows, files = [], {}
    blank = {"notes": "", "metadata_modified": "2026-01-02T00:00:00"}
    for number, (name, case) in enumerate(CASES.items(), 1):
        changes = case[0]
        if isinstance(changes, tuple):
            row = dataset(
                number, name="dataset-one", resources=[_file()], notes=""
            )
            reading = resource_enrichment(
                resource_id=_file()["id"], columns=list(changes)
            )
            files[row["id"]] = [reading]
        else:
            row = dataset(number, **{**blank, **changes})
        rows.append({**row, "name": name.replace(" ", "-")})
        if row["id"] in files:
            url = files[row["id"]][0]["context"]["url"]
            files[row["id"]][0]["context"]["url"] = url.replace(
                "dataset-one", rows[-1]["name"]
            )
    with closing(SealedCatalogFixture(rows, files=files)) as built:
        bundle = built.bundle
        yield {
            name: (
                bundle.by_id[row["id"]],
                bundle.condition_metadata[row["id"]],
                bundle.display[row["id"]],
            )
            for name, row in zip(CASES, rows, strict=True)
        }


@pytest.fixture(scope="module")
def checks(catalog):
    return {name: completeness(*parts) for name, parts in catalog.items()}


@pytest.mark.parametrize("name", CASES)
def test_entry(checks, name):
    _, entry, state, *rest = CASES[name]
    words, source = [*rest, "", ""][:2]
    item = checks[name]["items"][entry]
    assert (item.state, item.words.en, item.source) == (state, words, source)
    # Both languages have words, or neither.
    assert bool(item.words.zh) == bool(words)


def test_points_and_what_is_missing(checks):
    check = checks["year in the title"]
    # A title with only years has no language.
    assert check["score"] == 0.5
    assert set(check["missing"]) == {*check["items"]} - {"time"}
    assert checks["period"]["score"] == 1
    assert checks["author"]["score"] == 1
    assert checks["wrong date"]["score"] == 0
    assert "time" in checks["wrong date"]["missing"]
    assert checks["period"]["items"]["time"].words.zh == "2021-02 到 2023-05"
    languages = checks["languages of the table"]["items"]["language"]
    assert languages.words.zh == "德文、印尼文、日文、荷蘭文等 6 個"


def test_the_second_file_can_give_a_place(catalog):
    doc, meta, display = catalog["coordinate columns"]
    files = [
        {"name": "rain.csv", "columns": ["station", "rain"]},
        *doc["resource_context"],
    ]
    check = completeness({**doc, "resource_context": files}, meta, display)
    assert check["items"]["place"].words.en == (
        "decimalLatitude, decimalLongitude"
    )
    # A pair of coordinates embedded in prose isn't a row of numbers.
    files[0]["columns"] = ["120.1234", "23.1234 m"]
    check = completeness({**doc, "resource_context": files[:1]}, meta, display)
    assert check["items"]["place"].state == "missing"


def test_columns(checks):
    [table] = checks["date column"]["tables"]
    assert table == {
        "files": ["measurements.csv"],
        "columns": ["date", "rain_mm"],
        "count": None,
        "named": True,
    }


@pytest.mark.parametrize("another_file", [False, True])
def test_a_reading_settles_a_disputed_format(another_file):
    file = _file(
        url="https://example.org/sheet.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument."
        "spreadsheetml.sheet",
    )
    resources = [file]
    if another_file:
        resources.append(_file("other.xlsx", id="b", format="XLSX"))
    row = dataset(1, name="dataset-one", resources=resources)
    files = {row["id"]: [resource_enrichment(resource_id=file["id"])]}
    with closing(SealedCatalogFixture([row], files=files)) as built:
        bundle = built.bundle
        doc = bundle.documents[0]
        meta = bundle.condition_metadata[row["id"]]
        display = bundle.display[row["id"]]
        labels = ["CSV", "XLSX"] if another_file else ["CSV"]
        assert list(doc["resource_formats"]) == labels
        check = completeness(doc, meta, display)
        assert check["rules"] == 2
        item = check["items"]["formats"]
        assert (item.state, item.words.en) == ("stated", ", ".join(labels))
        card = catalog_card(
            doc, meta, 1, display=display, wanted_formats={"CSV"}
        )
        assert card["resource_formats"] == labels
        assert card["format_match"] == {
            "name": "data.csv",
            "reason": "read",
            "format": "CSV",
        }
        card = catalog_card(
            doc, meta, 1, display=display, wanted_formats={"XLSX"}
        )
        assert "format_match" not in card


def test_an_archive_is_explained_in_a_search_for_its_content():
    file = _file("map", format="SHP", url="https://example.org/map.zip")
    row = dataset(1, resources=[file])
    with closing(SealedCatalogFixture([row])) as built:
        card = catalog_card(
            built.bundle.documents[0],
            built.bundle.condition_metadata[row["id"]],
            1,
            display=built.bundle.display[row["id"]],
            wanted_formats={"SHP"},
        )
    assert card["format_match"] == {
        "name": "map",
        "reason": "archive",
        "format": "ZIP",
        "declared": "SHP",
    }


def test_a_long_name_on_a_format_match_is_shortened_after_cleaning():
    name = "水" * 161
    file = _file(name, format="SHP", url="https://example.org/map.zip")
    row = dataset(1, resources=[file])
    with closing(SealedCatalogFixture([row])) as built:
        bundle = built.bundle
        card = catalog_card(
            bundle.documents[0],
            bundle.condition_metadata[row["id"]],
            1,
            display=bundle.display[row["id"]],
            wanted_formats={"ZIP"},
        )
        assert card["format_match"]["name"] == name[:157] + "..."


@pytest.mark.parametrize(
    ("file_name", "clean"),
    [("levels@raw", ""), ("Water 0912-345-678", "Water")],
)
def test_format_match_prefers_the_clean_file_name(file_name, clean):
    file = _file(
        "Water",
        file_name=file_name,
        format="Shapefile",
        url="https://example.org/map.zip",
    )
    row = dataset(1, resources=[file])
    with closing(SealedCatalogFixture([row])) as built:
        bundle = built.bundle
        card = catalog_card(
            bundle.documents[0],
            bundle.condition_metadata[row["id"]],
            1,
            display=bundle.display[row["id"]],
            wanted_formats={"ZIP"},
        )
        assert card["format_match"] == {
            "name": clean,
            "reason": "archive",
            "declared": "SHP",
            "format": "ZIP",
        }


@pytest.mark.parametrize(
    ("declared", "suffix", "label"),
    [
        ("CSV", "csv", "CSV"),
        ("CSV", "unknown", "CSV"),
    ],
)
def test_only_a_disputed_pair_changes_the_index_label(declared, suffix, label):
    file = _file(
        format=declared,
        url=f"https://example.org/sheet.{suffix}",
        mimetype="application/vnd.openxmlformats-officedocument."
        "spreadsheetml.sheet",
    )
    row = dataset(1, name="dataset-one", resources=[file])
    files = {row["id"]: [resource_enrichment(resource_id=file["id"])]}
    with closing(SealedCatalogFixture([row], files=files)) as built:
        bundle = built.bundle
        card = catalog_card(
            bundle.documents[0],
            bundle.condition_metadata[row["id"]],
            1,
            display=bundle.display[row["id"]],
            wanted_formats={"CSV"},
        )
        assert card["resource_formats"] == [label]
        assert "format_match" not in card


def test_a_disputed_reading_keeps_other_files_and_their_order():
    files = [
        _file(url="https://example.org/sheet.xlsx"),
        _file("notes", id="b", format="a report"),
        _file("map", id="c", format="SHP", url="https://example.org/a.zip"),
        _file("photo", id="d", format="JPEG", url="https://example.org/a.jpg"),
    ]
    row = dataset(1, name="dataset-one", resources=files)
    profiles = {row["id"]: [resource_enrichment(resource_id=files[0]["id"])]}
    with closing(SealedCatalogFixture([row], files=profiles)) as built:
        bundle = built.bundle
        card = catalog_card(
            bundle.documents[0],
            bundle.condition_metadata[row["id"]],
            1,
            display=bundle.display[row["id"]],
            wanted_formats={"ZIP"},
        )
        assert card["resource_formats"] == ["a report", "CSV", "JPEG", "SHP"]
        assert card["format_match"]["reason"] == "archive"


def test_a_second_conflict_can_still_supply_the_suffix():
    sheet = _file(
        url="https://example.org/sheet.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument."
        "spreadsheetml.sheet",
    )
    other = {**sheet, "id": "b", "name": "other"}
    row = dataset(1, name="dataset-one", resources=[sheet, other])
    files = {row["id"]: [resource_enrichment(resource_id=sheet["id"])]}
    with closing(SealedCatalogFixture([row], files=files)) as built:
        bundle = built.bundle
        card = catalog_card(
            bundle.documents[0],
            bundle.condition_metadata[row["id"]],
            1,
            display=bundle.display[row["id"]],
            wanted_formats={"XLSX"},
        )
        assert card["resource_formats"] == ["CSV", "XLSX"]


def test_the_first_matching_file_decides_whether_to_explain():
    archive = _file(
        "map", id="b", format="Shapefile", url="https://example.org/map.zip"
    )
    plain = _file("boundaries", id="a", format="SHP")
    dispute = _file(
        "sheet",
        id="c",
        url="https://example.org/sheet.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument."
        "spreadsheetml.sheet",
    )
    row = dataset(1, resources=[dispute, archive, plain])
    with closing(SealedCatalogFixture([row])) as built:
        bundle = built.bundle
        doc = bundle.documents[0]
        meta = bundle.condition_metadata[row["id"]]
        display = bundle.display[row["id"]]

        def match(*wanted):
            return catalog_card(
                doc, meta, 1, display=display, wanted_formats=set(wanted)
            ).get("format_match")

        assert match() is None
        assert match("SHP", "ZIP") is None
        assert match("CSV") is None
        assert match("SHP") is None
        assert match("ZIP", "XLSX") == {
            "name": "map",
            "reason": "archive",
            "format": "ZIP",
            "declared": "SHP",
        }
        assert match("XLSX") == {
            "name": "sheet",
            "reason": "conflict",
            "format": "XLSX",
            "declared": "CSV",
        }


def test_the_page_names_licence_and_formats_like_the_card(checks, catalog):
    for name, check in checks.items():
        document, metadata, _ = catalog[name]
        card = catalog_card(document, metadata, 1)
        words = check["items"]["formats"].words
        if card["resource_formats"]:
            assert words.en == ", ".join(card["resource_formats"]), name
        licence = check["items"]["licence"]
        if licence.state == "stated":
            assert licence.words == licence_name(card["licence"]), name
        else:
            assert card["licence"] in (None, {"id": "open"}), name


def test_columns_of_files_with_another_layout_stay_apart():
    columns = ["site", "rain"]
    # The line of the names, the number of columns, and where the names stand.
    layouts = (
        (2, 2, [1, 2]),
        (2, 2, [1, 2]),
        (2, 3, [1, 2]),
        (3, 2, [1, 2]),
        (2, 3, [1, 3]),
        None,
    )
    keys = "header_line", "column_count", "positions"
    contexts = [
        {
            "name": f"{number}.csv",
            "columns": columns,
            **({"csv_layout": dict(zip(keys, of))} if of else {}),
        }
        for number, of in enumerate(layouts)
    ]
    tables = _tables(contexts)
    assert [(table["files"], table["count"]) for table in tables] == [
        (["0.csv", "1.csv"], 2),
        (["2.csv"], 3),
        (["3.csv"], 2),
        (["4.csv"], 3),
        # The catalog can have left out a column without a name.
        (["5.csv"], None),
    ]


def test_a_clipped_table_keeps_its_own_identity():
    names = [f"station{i}" for i in range(31)]
    contexts = [
        {"name": "long.csv", "columns": [*names, "temperature"]},
        {"name": "other.csv", "columns": [*names, "wind"]},
    ]
    long, other = _tables(contexts)
    assert long["count"] is other["count"] is None
    assert long["columns"] == other["columns"] == names[:12]
    assert long["files"] == ["long.csv"]
    assert other["files"] == ["other.csv"]


@pytest.mark.parametrize(
    ("columns", "named"),
    [
        (["site", "year", "2024", "-3.5"], False),
        (["site", "year", "day", "2024", "3.5"], True),
        (["2022", "2023", "2024"], True),
        (["site", "rain", "3.5"], True),
        (["site"] * 12 + ["12.5"] * 12, False),
    ],
)
def test_a_row_of_values_is_distinct_from_column_names(columns, named):
    [table] = _tables([{"name": "rain.csv", "columns": columns}])
    assert table["named"] is named


def test_contacts_stay_out_of_the_table():
    phone = "02-1234-5678"
    [table] = _tables(
        [{"name": f"rain {phone}", "columns": [f"station {phone}"]}]
    )
    assert table["files"] == ["rain"]
    assert table["columns"] == ["station"]
