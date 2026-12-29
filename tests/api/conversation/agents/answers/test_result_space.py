"""Check how a batch shares the room for results across steps."""

import json

from depositarai.api.conversation.agents.load import MAX_RESULTS_CHARS
from depositarai.extension import Table, Text
from tests.api.conversation.fixtures.agents import DONE, Site, use


def test_one_table_can_use_more_than_one_eighth_of_the_room():
    site = Site(use("wide"), DONE, steps=8)
    answer = site.ask().answer
    assert answer
    [table] = answer.displays
    assert isinstance(table, Table)
    [step] = site.last_steps()
    assert step["result"] == {"columns": ["a"], "rows": table.rows}
    assert table.rows == [["x" * 200]] * 10


def test_a_short_result_leaves_room_for_the_next_in_the_batch():
    site = Site(use("zero", "long"), DONE, steps=2)
    site.ask()
    zero, long = site.last_steps()
    assert zero["result"] == 0
    assert long["result"] == "x" * 5000


def test_later_steps_still_get_room_after_a_long_result():
    site = Site(use("long"), use("wide"), use("last"), DONE, steps=3)
    answer = site.ask().answer
    assert answer
    [table, text] = answer.displays
    assert isinstance(table, Table)
    assert isinstance(text, Text)
    first, second, last = site.last_steps()
    assert first["result"] == "x" * 5000
    assert second["result"]["rows"] == table.rows
    assert last["result"] == {"text": text.text} == {"text": "last"}


def test_a_result_reaches_the_model_also_if_it_is_zero_or_long():
    site = Site(use("zero", "limit"), DONE, steps=2)
    site.ask()
    assert site.last_steps()[1]["result"] == "x" * 7997
    site = Site(use("zero", "over"), DONE, steps=2)
    site.ask()
    zero, long = site.last_steps()
    assert zero["result"] == 0
    start = long["result"]["start"]
    assert start == '"' + "x" * (len(start) - 1)
    assert len(start) > MAX_RESULTS_CHARS // 4
    assert long["result"]["note"] == "the rest is too long"
    assert len(json.dumps(long["result"])) + len(json.dumps(0)) == (
        MAX_RESULTS_CHARS
    )


def test_the_whole_message_fits_even_with_escaped_previews():
    site = Site(use("huge"), use("wide", "long"), use("last"), DONE, steps=4)
    answer = site.ask().answer
    assert answer
    [table, last] = answer.displays
    assert isinstance(table, Table)
    assert isinstance(last, Text)
    assert last.text == "last"
    results = [step["result"] for step in site.last_steps()]
    rows = results[1]["rows"]
    assert 0 < len(rows) < 10
    assert results[1]["note"] == f"the first {len(rows)} of 10 rows"
    assert results[2]["start"].startswith('"xxx')
    assert results[3] == {"text": "last"}
    assert table.rows == [["x" * 200]] * 10
    used = sum(len(json.dumps(r, ensure_ascii=False)) for r in results)
    assert used <= MAX_RESULTS_CHARS


def test_even_the_eighth_long_result_has_a_start():
    words = ["huge", "long", "wide", *(letter * 2000 for letter in "abcde")]
    site = Site(*(use(word) for word in words), DONE, steps=8)
    site.ask()
    results = [step["result"] for step in site.last_steps()]
    assert len(results) == 8
    assert all(
        result.get("start") or result.get("text") or result["rows"]
        for result in results
    )
    used = sum(len(json.dumps(r, ensure_ascii=False)) for r in results)
    assert used <= MAX_RESULTS_CHARS
