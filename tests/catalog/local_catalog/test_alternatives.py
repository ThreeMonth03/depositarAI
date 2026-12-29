"""Check counts for individual filters and searches with one filter removed."""

from tests.support.catalog_export import package, write

from .fixtures import file


def test_individual_counts_when_no_removal_helps(catalog, tmp_path, capsys):
    write(
        tmp_path,
        package(1, title="River", organization={"title": "A"}),
        package(2, organization={"title": "B"}, resources=[file("table")]),
        package(3, title="River", organization={"title": "A"}),
        package(4, resources=[file("unread")]),
        contents=[("CSV", '["level"]', True, None, "id-0002", "table")],
    )
    search = catalog["search_datasets"]
    filters = {"terms": ["river"], "publisher": "C", "columns_any": ["level"]}
    result = search(**filters)
    assert result["matched"] == 0
    assert result["without"] == {}
    assert result["alone"] == {
        "terms": {"matched": 2, "uncertain": 0},
        "publisher": {"matched": 0, "uncertain": 0},
        "columns_any": {"matched": 1, "uncertain": 1},
    }
    catalog["human"](result)
    assert "Alone terms Matches 2 Uncertain 0" in capsys.readouterr().out
    assert search(**filters, year=2024)["alone"]["year"] == {
        "matched": 0,
        "uncertain": 4,
    }
    assert search(**filters, year=2024, format="CSV")["alone"] == {}


def test_individual_counts_reuse_removals(catalog, monkeypatch):
    search = catalog["search_datasets"]
    original = search.__globals__["match"]
    calls = []

    def record(row, query):
        calls.append(tuple(query))
        return original(row, query)

    monkeypatch.setitem(search.__globals__, "match", record)
    rows = len(catalog["read_catalog"]()[2])
    result = search(terms=["river"])
    assert result["alone"] == {}
    assert len(calls) == rows
    calls.clear()
    result = search(terms=["absent"])
    assert result["without"] == {"terms": rows}
    assert result["alone"] == {}
    assert len(calls) == 2 * rows
    calls.clear()
    result = search(terms=["absent"], columns_all=["x", "y"])
    assert result["without"] == {}
    assert result["alone"] == {
        "terms": {"matched": 0, "uncertain": 0},
        "columns_all": {"matched": 0, "uncertain": 2},
    }
    assert len(calls) == 3 * rows
