"""Check how evidence orders results and invalidates old cursors."""

import pytest

from tests.support.catalog_export import package, write

from .fixtures import file


def test_exact_title_in_each_group_before_paging(catalog, tmp_path):
    write(
        tmp_path,
        package(1, title="River flow map", start_time="2024", end_time="2024"),
        package(
            2, title="ＲＩＶＥＲ Flow", start_time="2024", end_time="2024"
        ),
        package(3, title="River flow daily"),
        package(4, title="river flow"),
    )
    search = catalog["search_datasets"]
    query = {"terms": ["river flow"], "year": 2024, "include_uncertain": True}
    ids, cursor = [], None
    for _ in range(4):
        result = search(**query, limit=1, cursor=cursor)
        assert (result["matched"], result["uncertain"]) == (2, 2)
        assert result["by_evidence"] == {"title": 2}
        ids.append(result["items"][0]["id"])
        cursor = result["next"]
    assert ids == ["id-0002", "id-0001", "id-0004", "id-0003"]
    assert cursor is None
    # The previous order broke both title ties by dataset ID.
    _, snapshot, rows = catalog["read_catalog"]()
    scope = [{"terms": ["river flow"], "year": [2024, 2024]}, True]
    _, old = catalog["page"](rows, snapshot, None, 1, scope)
    with pytest.raises(ValueError, match="Repeat the search"):
        search(**query, limit=1, cursor=old)


def test_evidence_order_and_counts_across_pages(catalog, tmp_path):
    write(
        tmp_path,
        package(1, resources=[file("paper", "PDF")]),
        package(2, resources=[file("table")]),
        package(3, resources=[file("river")]),
        package(4, notes="river"),
        package(5, tags=[{"name": "river"}]),
        package(6, title="river"),
        package(7, title="river water", notes="river"),
        package(8, title="river"),
        contents=[
            ("PDF", None, None, "water river", "id-0001", "paper"),
            ("CSV", '["river"]', True, None, "id-0002", "table"),
            ("CSV", '["water"]', True, None, "id-0003", "river"),
        ],
    )
    search = catalog["search_datasets"]
    expected = {
        "title": 3,
        "labels": 1,
        "description": 1,
        "name": 1,
        "columns": 1,
        "pdf": 1,
    }
    refs, cursor = [], None
    for _ in range(4):
        result = search(
            terms=["river", "water", "RIVER"], limit=2, cursor=cursor
        )
        assert result["by_evidence"] == expected
        assert result["matched"] == 8
        refs.extend(int(i["ref"].split(":")[-1]) for i in result["items"])
        cursor = result["next"]
    assert refs == [7, 6, 8, 5, 4, 3, 2, 1]
    assert cursor is None
    assert search()["by_evidence"] == {}


def test_reordered_results_require_a_new_search(catalog, tmp_path):
    write(
        tmp_path,
        package(1, title="river"),
        package(2, notes="river"),
        package(3, title="river"),
    )
    search = catalog["search_datasets"]
    query = {"terms": ["river"], "limit": 2}
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(search.__globals__, "rank", lambda *_: (0, 0, True))
        first = search(**query)
    with pytest.raises(ValueError, match="Repeat the search"):
        search(**query, cursor=first["next"])
    restarted = search(**query)
    last = search(**query, cursor=restarted["next"])
    assert [i["title"] for i in last["items"]] == ["Dataset 2"]
    ref = first["items"][1]["ref"]
    assert catalog["inspect_dataset"](ref)["id"] == "id-0002"
