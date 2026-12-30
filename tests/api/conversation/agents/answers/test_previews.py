"""Check the parts of long lists, pages and tables that reach the model."""

import json

import pytest

from depositarai.api.conversation.agents import result_preview
from depositarai.api.conversation.agents.ask import fit_text, json_size
from depositarai.api.conversation.agents.result_preview import as_data
from depositarai.extension import Item, List, Table


def test_long_catalog_lists_give_every_title_before_descriptions():
    items = [
        Item(text=f"{n}水" * 55, note="雨" * 200, url="https://example.org")
        for n in range(5)
    ]
    preview = as_data(List(items=items), 1000)
    assert preview["titles"] == {
        str(n): item.text for n, item in enumerate(items, 1)
    }
    assert preview["descriptions"] == {"1": items[0].note}
    assert preview["note"] == "4 descriptions omitted"
    assert len(json.dumps(preview, ensure_ascii=False)) <= 1000


def test_escaped_titles_share_the_room_and_notes_stay_whole():
    assert fit_text('水"位', json_size('水"位')) == '水"位'
    items = [
        Item(text=f'{n}"' + "\\" * 200, note="雨" * 400) for n in range(20)
    ]
    preview = as_data(List(items=items), 500)
    assert list(preview["titles"]) == [str(n) for n in range(1, 21)]
    assert all(title.endswith("…") for title in preview["titles"].values())
    assert "descriptions" not in preview
    assert preview["note"] == "titles shortened, 20 descriptions omitted"
    assert len(json.dumps(preview, ensure_ascii=False)) <= 500

    short = List(
        items=[Item(text="雨", note="水" * 400), Item(text="海", note="潮")]
    )
    preview = as_data(short, 100)
    assert preview["descriptions"] == {"2": "潮"}
    assert preview["note"] == "1 description omitted"


def test_a_cut_page_keeps_its_counts_and_the_next_page():
    items = [{"ref": f"r{n}", "title": '水"\n' * 40} for n in range(5)]
    page = {"matched": 9, "items": items, "next": "r4:cursor"}
    whole = len(json.dumps(page, ensure_ascii=False))
    assert as_data(page, whole) == page
    for size in range(100, whole):
        cut = as_data(page, size)
        assert len(json.dumps(cut, ensure_ascii=False)) <= size
        assert (cut["matched"], cut["next"]) == (9, "r4:cursor")
        shown = cut["items"]
        if isinstance(shown, list):
            assert shown == items[: len(shown)]
            assert cut["cut"] == f"items: the first {len(shown)} of 5"
        else:
            assert json.dumps(items, ensure_ascii=False).startswith(shown)
            assert cut["cut"] == "items: only its start"
    assert isinstance(as_data(page, whole - 1)["items"], list)

    # A field that is already called "cut" is never replaced.
    assert as_data({**page, "cut": "x"}, 300)["start"].startswith("{")
    # Without room for the other fields, the start of everything is left.
    fields = {str(n): "x" * 50 for n in range(10)}
    assert as_data(fields, 200)["start"].startswith('{"0": "xxx')


@pytest.mark.parametrize("count", [1, 2], ids=["one", "two"])
def test_a_cut_page_keeps_the_longest_whole_prefix_that_fits(count):
    items = ["水" * 90] * 3
    page = {"items": items, "next": 4}
    expected = {
        "items": items[:count],
        "next": 4,
        "cut": f"items: the first {count} of 3",
    }
    size = len(json.dumps(expected, ensure_ascii=False))
    assert as_data(page, size) == expected

    text = '水"\\' * 100
    short = {"text": text[:6], "cut": "text: only its start"}
    size = len(json.dumps(short, ensure_ascii=False))
    assert as_data({"text": text}, size) == short
    assert as_data({"text": text}, size - 1)["text"] == text[:5]
    # If even the first character won't fit, show the start of the page.
    empty = {"description": "", "cut": "description: only its start"}
    size = len(json.dumps(empty))
    assert as_data({"description": text}, size)["start"].startswith('{"desc')
    raw = as_data("水" * 100, 80)
    assert len(json.dumps(raw, ensure_ascii=False)) == 80


def test_a_very_long_list_is_measured_only_a_few_times(monkeypatch):
    page = {"items": ["x" * 21] * 200_000, "next": 2}
    sizes = []

    def measure(value):
        sizes.append(json_size(value))
        assert len(sizes) < 25
        return sizes[-1]

    monkeypatch.setattr(result_preview, "json_size", measure)
    cut = as_data(page, 8000)
    assert (len(cut["items"]), cut["next"]) == (317, 2)


def test_a_long_table_keeps_whole_rows():
    rows = [[f'"{n}"', "水" * 100] for n in range(50)]
    table = Table(columns=["number", "text"], rows=rows)
    whole = as_data(table, 20_000)
    assert whole == {"columns": table.columns, "rows": rows}
    size = len(json.dumps(whole, ensure_ascii=False))
    assert as_data(table, size) == whole
    cut = as_data(table, size - 1)
    assert len(cut["rows"]) == 49
    assert cut["rows"] == rows[: len(cut["rows"])]
    assert cut["note"] == f"the first {len(cut['rows'])} of 50 rows"
    assert len(json.dumps(cut, ensure_ascii=False)) < size
    assert as_data(table, 100) == {
        "columns": table.columns,
        "rows": [],
        "note": "the first 0 of 50 rows",
    }


def test_a_wide_table_never_sends_a_partial_row_or_heading():
    rows = [["水" * 200] * 8 for _ in range(2)]
    columns = [str(n) for n in range(8)]
    table = Table(columns=columns, rows=rows)
    empty = {"rows": [], "note": "the first 0 of 2 rows"}
    assert as_data(table, 1000) == {"columns": columns, **empty}
    table = Table(columns=["欄" * 200] * 8, rows=rows)
    assert as_data(table, 1000) == empty


def test_a_preview_spends_its_last_character_on_a_whole_title():
    items = [
        Item(text="A", url="https://example.test/" + "x" * 200),
        Item(text="B" * 80),
    ]
    titles = {"1": "A", "2": "B" * 80}
    size = len(json.dumps({"titles": titles}))
    assert as_data(List(items=items), size) == {"titles": titles}
    short = as_data(List(items=items), size - 1)
    assert short["note"] == "titles shortened"
    assert short["titles"]["1"] == "A"
    assert short["titles"]["2"].endswith("…")
    assert len(json.dumps(short, ensure_ascii=False)) == size - 1


def test_a_preview_includes_a_description_that_just_fits():
    items = [
        Item(text="A", note="river"),
        Item(text="B", note="x" * 200),
    ]
    preview = {
        "titles": {"1": "A", "2": "B"},
        "descriptions": {"1": "river"},
        "note": "1 description omitted",
    }
    size = len(json.dumps(preview))
    assert as_data(List(items=items), size) == preview
    assert as_data(List(items=items), size - 1) == {
        "titles": preview["titles"],
        "note": "2 descriptions omitted",
    }

    # A complete preview avoids the cost of an omission notice.
    complete = {"titles": preview["titles"], "descriptions": {"1": "river"}}
    items[1] = Item(text="B", url="https://example.test/")
    assert as_data(List(items=items), len(json.dumps(complete))) == complete


def test_the_titles_fit_exactly_even_when_the_notes_do_not():
    item = Item(text="A" * 100, note="water" * 70)
    full = {"titles": {"1": item.text}, "note": "1 description omitted"}
    size = len(json.dumps(full))
    assert as_data(List(items=[item]), size) == full
    trimmed = as_data(List(items=[item]), size - 1)
    assert trimmed["titles"]["1"].endswith("…")
    assert len(json.dumps(trimmed, ensure_ascii=False)) == size - 1


@pytest.mark.parametrize(
    ("title", "notes", "message"),
    [
        ("水" * 300, 0, "titles cut"),
        ("水" * 300, 1, "all text cut"),
        ('"', 20, "all text cut"),
    ],
)
def test_the_smallest_share_keeps_every_item_number(title, notes, message):
    items = [
        Item(text=title, note="雨" * 400 if n < notes else "")
        for n in range(20)
    ]
    preview = as_data(List(items=items), 250)
    assert preview["note"] == message
    assert list(preview["titles"]) == [str(n) for n in range(1, 21)]
    assert len(json.dumps(preview, ensure_ascii=False)) <= 250


def test_a_single_ellipsis_per_title_can_fill_the_share():
    items = [Item(text="水" * 300, note="雨") for _ in range(20)]
    items[0] = Item(text="水", note="雨")
    expected = {
        "titles": {"1": "水", **{str(n): "…" for n in range(2, 21)}},
        "note": "titles shortened, 20 descriptions omitted",
    }
    size = len(json.dumps(expected, ensure_ascii=False))
    assert as_data(List(items=items), size) == expected


def test_a_tool_cannot_send_a_broken_character_or_number():
    with pytest.raises(UnicodeEncodeError):
        as_data({"text": "\ud800"}, 100)
    with pytest.raises(ValueError, match="JSON"):
        as_data({"value": float("nan")}, 100)
