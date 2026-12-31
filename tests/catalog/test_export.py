"""Check the command that writes the catalog into one SQLite file."""

import hashlib
import json
import re
import sqlite3
from dataclasses import replace

import pytest

from depositarai.catalog import export
from depositarai.catalog.public_values import public_value
from tests.support.catalog_export import (
    SKILL,
    package,
    rows,
    saved_contents,
    write,
)


def test_previous_reader_matches_the_saved_copy():
    reader = SKILL.parent / "previous/catalog.py"
    assert hashlib.sha256(reader.read_bytes()).hexdigest() == (
        "66b2f3f35300addfa66dfa0c91e7f1c4a11eee83a393204a665381e09baa3fb5"
    )


def test_download_keeps_the_declaration_and_the_recognized_format(tmp_path):
    output = write(
        tmp_path,
        package(
            1,
            resources=[
                {"format": "application/x-netcdf"},
                {"format": "Excel XLSX"},
            ],
        ),
    )
    assert rows(
        output, "SELECT format, canonical_format FROM files ORDER BY format"
    ) == [("Excel XLSX", "XLSX"), ("application/x-netcdf", "NC")]


def test_private_and_deleted_datasets_stay_out(tmp_path):
    output = write(
        tmp_path,
        package(1),
        package(2, private=True),
        package(3, state="deleted"),
        package(4, private=None),
        package(5, state=None),
        package(6, private=0),
    )

    assert rows(output, "SELECT name FROM datasets") == [("dataset-1",)]
    assert rows(output, "SELECT value FROM site WHERE key = 'datasets'") == [
        (1,)
    ]


def test_only_active_files_and_their_contents_are_written(tmp_path):
    states = {"a": {"state": "active"}, "b": {}, "c": {"state": "deleted"}}
    states["d"] = {"state": None}
    output = write(
        tmp_path,
        package(1, resources=[{"id": k, **v} for k, v in states.items()]),
        contents=saved_contents(
            tmp_path,
            *(("id-0001", key, "PDF", [], f"Text {key}") for key in states),
        ),
    )

    assert rows(output, "SELECT id FROM files") == [("a",), ("b",)]
    assert rows(output, "SELECT text FROM file_contents") == [
        ("Text a",),
        ("Text b",),
    ]


def test_an_extra_cannot_restore_a_deleted_file(tmp_path):
    deleted = {"id": "gone", "state": "deleted"}
    output = write(
        tmp_path,
        package(
            1,
            resources=[deleted],
            extras=[{"key": "resources", "value": [deleted]}],
        ),
        contents=saved_contents(
            tmp_path, ("id-0001", "gone", "PDF", [], "Deleted text")
        ),
    )
    assert rows(output, "SELECT file_count FROM datasets") == [(0,)]
    assert rows(output, "SELECT id FROM files") == []
    assert rows(output, "SELECT text FROM file_contents") == []


def test_an_extra_cannot_refill_a_missing_mapped_field(tmp_path, monkeypatch):
    site = replace(export.SITE, fields={"notes": "extras.abstract"})
    monkeypatch.setattr(export, "SITE", site)
    record = site.translate(
        package(
            1,
            extras=[
                {"key": "notes", "value": "Old description"},
                {"key": "theme", "value": "Water"},
            ],
        )
    )
    output = write(tmp_path, record)
    assert rows(
        output,
        "SELECT description, json_extract(raw, '$.theme') FROM datasets",
    ) == [("", "Water")]


def test_an_extra_cannot_give_a_licence(tmp_path):
    wrong = {"isopen": True, "license_id": "cc-by", "license_title": "Free"}
    extras = [{"key": k, "value": v} for k, v in wrong.items()]
    output = write(
        tmp_path,
        package(1, extras=extras),
        package(2, license_id="local", isopen=False, extras=extras),
    )
    assert rows(
        output,
        "SELECT license, json_extract(raw, '$.isopen') FROM datasets"
        " ORDER BY id",
    ) == [(None, None), ("local", 0)]


@pytest.mark.parametrize("name", ["language", "organization", "license_id"])
def test_an_extra_named_like_a_filter_keeps_its_value(tmp_path, name):
    extra = {"key": name, "value": "River Office"}
    output = write(tmp_path, package(1, extras=[extra]))
    [(raw,)] = rows(output, "SELECT raw FROM datasets")
    record = json.loads(raw)
    assert record[f"extra_{name}"] == "River Office"
    assert record.get(name) != "River Office"


def test_an_extra_cannot_give_a_period(tmp_path):
    dates = {"start_time": "2020", "end_time": "2024"}
    extras = [{"key": k, "value": v} for k, v in dates.items()]
    output = write(tmp_path, package(1, extras=extras))
    assert rows(
        output,
        'SELECT start, "end", start_year, end_year,'
        " json_extract(raw, '$.extra_start_time'),"
        " json_extract(raw, '$.extra_end_time') FROM datasets",
    ) == [(None, None, None, None, "2020", "2024")]


ODD_VALUES = [None, {"en": "Water"}, ["x"], 7, 10**30, True, "\ud800"]


@pytest.mark.parametrize("value", ODD_VALUES, ids=repr)
def test_no_shape_of_a_field_stops_the_file(tmp_path, value):
    fields = [
        *("name", "title", "notes", "organization", "author", "license_id"),
        *("start_time", "metadata_created", "tags", "extras", "resources"),
    ]
    file_fields = ["name", "description", "url", "format", "size"]
    output = write(
        tmp_path,
        *(package(n, **{field: value}) for n, field in enumerate(fields)),
        package(98, extras=[{"key": value, "value": value}]),
        package(
            99, resources=[{"id": "f", **dict.fromkeys(file_fields, value)}]
        ),
    )

    [(count,)] = rows(output, "SELECT count(*) FROM datasets")
    assert count == len(fields) + 2


def test_a_link_has_the_whole_name_of_a_dataset_in_one_part(tmp_path):
    output = write(tmp_path, package(1, name="rain/wind"))
    [(link,)] = rows(output, "SELECT link FROM datasets")
    assert link == "https://ckan.example.test/dataset/rain%2Fwind"


def test_a_text_that_is_no_string_is_written_as_json(tmp_path):
    title = {"key": "title", "value": "From an extra"}
    output = write(
        tmp_path,
        package(1, notes={"zh": "水"}, title=None, extras=[title]),
        package(2, extras=[title]),
    )

    assert rows(
        output, "SELECT title, description FROM datasets ORDER BY id"
    ) == [("From an extra", '{"zh": "水"}'), ("Dataset 2", "")]


def test_every_query_of_the_skill_works(tmp_path):
    output = write(
        tmp_path,
        package(
            1,
            title="地下水 wells",
            start_time="2021",
            organization={"title": "Water Office"},
            resources=[
                {"id": "a", "format": "CSV"},
                {"id": "b", "format": "PDF"},
            ],
        ),
        contents=saved_contents(
            tmp_path, ("id-0001", "b", "PDF", [], "量測水溫 every hour")
        ),
    )
    text = SKILL.read_text(encoding="utf-8")
    queries = re.findall(r"```sql\n(.*?)```|`(SELECT [^`]*)`", text, re.S)

    found = [rows(output, block or inline) for block, inline in queries]
    assert len(found) == text.count("SELECT") == 6
    assert all(found)
    assert found[-1][0][-1] == "量測水溫 every hour"


def test_a_failed_export_keeps_the_older_file(tmp_path):
    older = tmp_path / "catalog.sqlite"
    older.write_text("older file")
    older.with_suffix(".sqlite.part").write_text("interrupted export")
    with pytest.raises(sqlite3.IntegrityError):
        write(tmp_path, package(1), package(1))

    assert older.read_text() == "older file"
    assert not (tmp_path / "catalog.sqlite.part").exists()


LABELS = {
    "publisher": ("水利署",),
    "licence": ("cc-by", "open"),
    "language": ("zho",),
    "data_type": (),
}


def test_missing_filter_facts_cannot_replace_a_good_copy(tmp_path):
    row = package(1, resources=[{"name": "rain.csv", "format": "CSV"}])
    output = write(tmp_path, row)
    before = output.read_bytes()
    years, formats = (2024, 2024), [({"CSV"}, True)]
    partial = {name: LABELS[name] for name in LABELS if name != "licence"}
    for filters in (
        {},
        {row["id"]: export.FilterFacts(years, (), [], LABELS)},
        {row["id"]: export.FilterFacts(years, (), formats, partial)},
    ):
        with pytest.raises((KeyError, ValueError)):
            export.export([row], output, filters=filters)
        assert output.read_bytes() == before


def test_filter_facts_follow_the_id_even_in_uppercase(tmp_path):
    row = package(1, id="ABCD", resources=[{"format": "CSV"}])
    facts = export.FilterFacts((2024, 2024), (), [({"CSV"}, True)], LABELS)
    output = tmp_path / "catalog.sqlite"
    export.export([row], output, filters={"abcd": facts})
    [(year, labels)] = rows(
        output, "SELECT start_year, filter_labels FROM datasets"
    )
    assert year == 2024
    assert json.loads(labels) == {k: list(v) for k, v in LABELS.items()}
    assert rows(output, "SELECT value FROM site WHERE key='filter_facts'") == [
        (2,)
    ]
    # The last dataset may have been withdrawn.
    export.export([], output, filters={})
    assert rows(output, "SELECT value FROM site WHERE key='filter_facts'") == [
        (2,)
    ]


def test_the_labels_pass_the_cleaning_of_the_other_columns(tmp_path):
    number = "0912-345-678"
    odd = {name: (*LABELS[name], f"Office {number}") for name in LABELS}
    output = tmp_path / "catalog.sqlite"
    facts = export.FilterFacts((None, None), (), [], odd)
    export.export([package(1)], output, filters={"id-0001": facts})
    [(labels,)] = rows(output, "SELECT filter_labels FROM datasets")
    assert json.loads(labels) == {k: list(v) for k, v in LABELS.items()}
    assert number.encode() not in output.read_bytes()


def test_contact_persons_and_addresses_stay_out(tmp_path):
    address = "somebody@example.test"
    output = write(
        tmp_path,
        package(
            1,
            author=f"Water Office/0912 345 678 ({address})",
            contact_person="Some Body",
            maintainer="Some Body",
            author_email=address,
            notes=f"Write to {address}, or to\uff1a{address}\u3002",
            extras=[{"key": "contact_name", "value": "Some Body"}],
            resources=[{"id": "f", "description": f"By {address}"}],
        ),
    )

    content = output.read_bytes()
    assert address.encode() not in content
    assert b"Some Body" not in content and b"345 678" not in content
    [(author, notes)] = rows(
        output, "SELECT author, description FROM datasets"
    )
    assert author == "Water Office"
    assert notes.count("[e-mail removed]") == 2


def test_a_broken_character_cannot_join_two_words():
    assert public_value("north\ud800south") == "north?south"


def test_an_integer_outside_sqlites_range_stays_in_the_download(tmp_path):
    output = write(tmp_path, package(1, resources=[{"size": 2**63}]))
    assert rows(output, "SELECT size FROM files") == [(float(2**63),)]


@pytest.mark.parametrize(
    "number",
    [
        "0912-345-678",
        "0912345678",
        "(02)2345-6789",
        "02-23456789",
        "+886-2-2345-6789",
        "聯絡人:0912345678",
        "電話：2345678",
        "Tel: 02 2345 6789",
        "Ann Lin 02 2345 6789",
    ],
)
def test_phone_numbers_are_replaced(number):
    text = public_value(f"Ask {number}, or write")

    assert "[phone number removed], or write" in text
    assert "345" not in text


@pytest.mark.parametrize(
    "text",
    [
        "環署綜字第 0910020491 號",
        "0960-1127",
        "2021-03-04T05:06:07.123456",
        "+121.5654321, 25.0329694",
        "https://ckan.example.test/files/0912345678.csv",
        "https://ckan.example.test/report#0912345678",
        "10.1234/report:0912345678",
        "4f0c0a5e-0912-4345-8678-020912345678",
        "0912345678901",
        # Ten digits alone are more often the number of a record.
        "Ecological check 0223456789",
        "02 1234 5678 90",
    ],
)
def test_other_numbers_stay(text):
    assert public_value(text) == text


def test_columns_cannot_publish_a_contact_number(tmp_path):
    output = write(
        tmp_path,
        package(1, resources=[{"id": "a"}]),
        contents=saved_contents(
            tmp_path, ("id-0001", "a", "CSV", ["Site", "0912-345-678"], "")
        ),
    )
    [(columns,)] = rows(output, "SELECT columns FROM file_contents")
    assert "Site" in columns
    assert "0912-345-678" not in columns


def test_contents_stand_beside_the_file_they_come_from(tmp_path):
    output = write(
        tmp_path,
        package(
            1,
            resources=[
                {"id": "a", "name": "Stations"},
                {"id": "b", "name": "Report"},
                {"id": "c", "name": "Not read"},
            ],
        ),
        contents=saved_contents(
            tmp_path,
            ("ID-0001", "A", "CSV", ["Site", "水溫"], "Site 水溫"),
            ("id-0001", "b", "PDF", [], "Depth 10 cm. Tel: 02-2345-6789"),
        ),
    )

    assert rows(output, "SELECT * FROM file_contents ORDER BY file_id") == [
        ("id-0001", "a", "Stations", "CSV", '["Site", "水溫"]', None, None),
        (
            "id-0001",
            "b",
            "Report",
            "PDF",
            None,
            None,
            "Depth 10 cm. Tel [phone number removed]",
        ),
    ]


def test_what_the_site_withdraws_is_gone_from_the_next_file(tmp_path):
    files = [{"id": "kept"}, {"id": "gone"}]
    contents = [
        ("id-0001", "kept", "PDF", [], "Kept text"),
        ("id-0001", "gone", "PDF", [], "Withdrawn file"),
        ("id-0002", "kept", "PDF", [], "Withdrawn dataset"),
    ]
    before = write(
        tmp_path,
        package(1, resources=files),
        package(2, resources=[{"id": "kept"}]),
        contents=saved_contents(tmp_path, *contents),
    )
    assert len(rows(before, "SELECT * FROM file_contents")) == 3

    after = write(
        tmp_path,
        package(1, resources=files[:1]),
        contents=saved_contents(tmp_path, *contents),
    )

    assert rows(after, "SELECT text FROM file_contents") == [("Kept text",)]
    assert b"Withdrawn" not in after.read_bytes()
    assert b"dataset-2" not in after.read_bytes()


def test_fields_of_another_site_stay_beside_the_clean_columns(tmp_path):
    output = write(
        tmp_path,
        package(
            1,
            start_time="2015-03",
            end_time="0280",
            license_id="cc-by",
            license_title="Attribution",
            organization={"title": "Water Office"},
            unused=[],
            metadata_created="2015-04-01",
            metadata_modified="2024-05-02",
            update_cycle="monthly",
            extras=[{"key": "river name", "value": "Tamsui"}],
            tags=[{"name": "water", "display_name": "Water"}],
            language=["zho"],
            resources=[
                {"id": "a", "format": "geotif", "size": 7},
                {"id": "b"},
            ],
        ),
        package(2),
    )

    assert rows(
        output,
        "SELECT start, start_year, end_year, license, created, modified,"
        " json_extract(raw, '$.update_cycle'),"
        " json_extract(raw, '$.\"river name\"'), link FROM datasets"
        " WHERE id = 'id-0001'",
    ) == [
        (
            "2015-03",
            2015,
            280,
            "Attribution",
            "2015-04-01",
            "2024-05-02",
            "monthly",
            "Tamsui",
            "https://ckan.example.test/dataset/dataset-1",
        )
    ]
    assert rows(output, "SELECT id, format, size FROM files") == [
        ("a", "geotif", 7),
        ("b", None, None),
    ]
    assert rows(output, "SELECT kind, value FROM labels ORDER BY 1") == [
        ("language", "zho"),
        ("tags", "Water"),
    ]
    use = dict(rows(output, "SELECT * FROM field_use"))
    assert "unused" not in use
    assert rows(
        output,
        "SELECT organization, file_count FROM datasets WHERE id = 'id-0001'",
    ) == [("Water Office", 2)]
    assert (use["river name"], use["title"]) == (1, 2)


def test_only_local_uploads_use_the_short_download_route(tmp_path):
    site = "https://ckan.example.test"
    route = site + "/en/dataset/id-0001/resource/a/download"
    url = route + "/%252525E6%252525B0%252525B4.pdf"
    upload = {"id": "a", "url_type": "upload", "url": url}
    others = [
        {**upload, "url_type": None},
        {**upload, "url": url.replace(site, "https://outside.example")},
        {**upload, "url": url.replace("/resource/a/", "/resource/b/")},
        {**upload, "url": url.replace("id-0001", "id-0002")},
        {**upload, "url": url + "?token=demo"},
        {**upload, "url": url + "/other"},
    ]
    output = write(tmp_path, package(1, resources=[upload, *others]))
    saved = rows(output, "SELECT link, raw FROM files ORDER BY rowid")
    assert saved[0][0] == route
    assert json.loads(saved[0][1])["url"] == url
    assert [link for link, _ in saved[1:]] == [r["url"] for r in others]


def test_each_copy_identifies_itself_and_keeps_both_formats(tmp_path):
    formats = ["CSV", ".csv", "text/csv; charset=utf-8", "other", None]
    record = package(
        1,
        resources=[{"format": fmt} for fmt in formats],
        start_time="0001-01-01",
        end_time="2024-12-31",
    )
    output = write(tmp_path, record)
    first = dict(rows(output, "SELECT * FROM site"))
    assert first["schema_version"] == 2
    assert first["snapshot_id"]
    assert rows(output, "SELECT format, canonical_format FROM files") == [
        (fmt, "CSV" if fmt in formats[:3] else None) for fmt in formats
    ]
    assert rows(output, "SELECT start_year, end_year FROM datasets") == [
        (None, 2024)
    ]
    write(tmp_path, record)
    assert (
        dict(rows(output, "SELECT * FROM site"))["snapshot_id"]
        != first["snapshot_id"]
    )
