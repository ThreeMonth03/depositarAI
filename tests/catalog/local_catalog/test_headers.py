"""Check how saved column names and positions establish header completeness."""

import gzip
import json

import pytest

from depositarai.catalog import export, provenance
from depositarai.catalog.build import normalize
from tests.support.catalog_export import package, saved_contents, write

from .fixtures import file


def write_header(tmp_path, names, *, certain=True):
    digest = "a" * 64
    report = {
        "csv_read": {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 1,
            "column_count": len(names),
            "certain": certain,
            "input_sha256": digest,
        }
    }
    prepared = normalize.resource_profile_content(
        "CSV", name="readings", columns=names, text="", counters={}
    )
    evidence = normalize.csv_evidence(report, prepared)
    key = "11111111-1111-4111-8111-111111111111"
    entry = {
        "context": {
            "resource_id": key,
            "format": "CSV",
            "name": "readings",
            "url": export.SITE.address + "/dataset/test/resource/" + key,
            "columns": prepared["columns"],
            "excerpt": "",
            **evidence["context"],
        },
        **evidence["private"],
        "index_text": prepared["index_text"],
        "truncated": prepared["truncated"],
        "content_sha256": digest,
        "profile_sha256": digest,
        "source_manifest_sha256": digest,
        "extractor_image_id": "sha256:" + digest,
        "extractor_source_sha256": digest,
        "acquired_at": 1700000000,
    }
    bundle = tmp_path / "contents.gz"
    with gzip.open(bundle, "wt") as stream:
        resources = provenance.validate_enrichment_resources([entry])
        json.dump({"dataset_id": "id-0001", "resources": resources}, stream)
    return write(
        tmp_path,
        package(1, resources=[file(key, "text/csv")]),
        contents=export.read_contents(bundle),
    )


@pytest.mark.parametrize("width", [3, 32, 33, 40])
def test_header_width(catalog, tmp_path, width):
    names = [f"field{i}" for i in range(width)]
    write_header(tmp_path, names)
    search = catalog["search_datasets"]
    absent = search(columns_any=["absent"])
    assert absent["matched"] == 0
    assert absent["uncertain"] == int(width > 32)
    detail = catalog["inspect_dataset"](search()["items"][0]["ref"])
    assert detail["files"][0]["header_complete"] == int(width <= 32)
    assert search(columns_any=[names[-1]])["matched"] == 1
    if width > 32:
        assert search(columns_any=[names[29]])["uncertain"] == 1
        assert search(columns_all=[names[29], names[-1]])["uncertain"] == 1


@pytest.mark.parametrize("name", ["x" * 129, "a@example.test", "0912-345-678"])
def test_lost_name(catalog, tmp_path, name):
    write_header(tmp_path, ["site", "date", name])
    search = catalog["search_datasets"]
    result = search(columns_any=[name])
    assert (result["matched"], result["uncertain"]) == (0, 1)
    assert result["uncertain_by_reason"] == {"header_incomplete": 1}
    assert search(columns_any=["site"])["matched"] == 1


@pytest.mark.parametrize(
    "name",
    [
        "Depth <mean> m",
        "<b>Depth</b><br/>(m)",
        "A&amp;B",
        "a < b",
        "depth <5 m",
        "水 溫",
        "水溫 ［°C］",
        "編號\u200b ．𠮷 野",
        "A&amp;lt;b&amp;gt; m",
        "<i>水</i>溫",
        "Sea\n level",
        "Pare\u200b\u0301",
    ],
)
def test_a_name_as_it_stands_in_the_file(catalog, tmp_path, name):
    write_header(tmp_path, ["site", name])
    search = catalog["search_datasets"]
    result = search(columns_any=[name])
    assert (result["matched"], result["uncertain"]) == (1, 0)
    [saved] = result["items"][0]["files"][0]["columns_matched"]
    assert search(columns_all=[saved, "site"])["matched"] == 1
    absent = search(columns_any=["absent"])
    assert (absent["matched"], absent["uncertain"]) == (0, 0)


def test_uncertain_reading(catalog, tmp_path):
    write_header(tmp_path, ["site", "date", "depth"], certain=False)
    result = catalog["search_datasets"](columns_any=["absent"])
    assert result["uncertain"] == 1


def test_old_summary_without_layout(catalog, tmp_path):
    write(
        tmp_path,
        package(1, resources=[file("table")]),
        contents=saved_contents(
            tmp_path, ("id-0001", "table", "CSV", ["site", "date"], "")
        ),
    )
    search = catalog["search_datasets"]
    result = search(columns_any=["absent"])
    assert result["uncertain_by_reason"] == {"header_unknown": 1}
    assert search(columns_any=["site"])["matched"] == 1


def test_search_names(catalog, tmp_path):
    write_header(tmp_path, ["Ｐ Ｈ", "PH", "站號"])
    search = catalog["search_datasets"]
    result = search(columns_any=[" ｐｈ "], terms=["ＰＨ"])
    assert result["matched"] == 1
    item = result["items"][0]
    assert item["files"][0]["columns_matched"] == ["P H", "PH"]
    assert item["files"][0]["hits"] == {"columns": ["ph"]}
    assert item["files"][0]["column_collisions"] == [[1, 2]]
    detail = catalog["inspect_dataset"](item["ref"])
    assert detail["files"][0]["column_collisions"] == [[1, 2]]
    assert search(columns_any=["absent"])["uncertain"] == 0


def test_collisions_use_saved_positions(catalog, tmp_path, capsys):
    names = [f"field{i}" for i in range(40)]
    names[-2:] = ["Straße", "STRASSE"]
    write_header(tmp_path, names)
    result = catalog["search_datasets"](columns_any=["strasse"])
    (file_match,) = result["items"][0]["files"]
    assert file_match["column_collisions"] == [[31, 32]]
    catalog["human"](result)
    assert "31 32" in capsys.readouterr().out
