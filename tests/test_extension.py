"""Pin what the packages of other people import from us."""

import inspect
import json
import re

import pytest
from pydantic import BaseModel, ValidationError

from depositarai import extension

# A change here breaks the agents and tools of every operator. A new name, or
# a new field with a default, breaks none.
PUBLIC = {
    "Agent": {"answer": "(self, turn: Turn) -> str"},
    "Form": {},
    "Item": {"text": "required", "note": "''", "url": "''"},
    "List": {"kind": "'list'", "items": "required"},
    "Service": {"address": "required", "key": "''"},
    "Step": {
        "tool": "required",
        "input": "required",
        "result": "None",
        "error": "''",
    },
    "Table": {"kind": "'table'", "columns": "required", "rows": "required"},
    "Text": {"kind": "'text'", "text": "required"},
    "Tool": {
        "purpose": "''",
        "seconds": "10",
        "Input": "{}",
        "services": "mappingproxy({})",
        "run": "(self, request: Any) -> Any",
    },
    "ToolError": {},
    "Turn": {
        "message": "required",
        "language": "required",
        "reply": "required",
        "steps": "()",
        "previous": "''",
        "now": "''",
    },
}


def _surface(public):
    if issubclass(public, BaseModel):
        return {
            name: "required" if field.is_required() else repr(field.default)
            for name, field in public.model_fields.items()
        }
    if hasattr(public, "__dataclass_fields__"):
        parameters = inspect.signature(public).parameters.values()
        assert {each.kind for each in parameters} == {
            inspect.Parameter.KEYWORD_ONLY
        }
        return {
            each.name: "required"
            if each.default is each.empty
            else repr(each.default)
            for each in parameters
        }
    return {
        name: _described(value)
        for name, value in vars(public).items()
        if not name.startswith("_")
    }


def _described(value):
    if inspect.isfunction(value):
        return re.sub(
            r"depositarai\.extension\.|'", "", str(inspect.signature(value))
        )
    if inspect.isclass(value):
        return repr(value.model_fields)
    return repr(value)


def test_the_public_names_and_signatures_stay():
    found = {
        name: _surface(getattr(extension, name)) for name in extension.__all__
    }
    assert found == PUBLIC


def test_numbers_in_a_table_become_text_and_none_is_an_empty_cell():
    table = extension.Table(columns=["a", "b", "c"], rows=[[1, 2.5, None]])
    assert table.rows == [["1", "2.5", ""]]


def test_no_display_has_signs_that_nobody_sees():
    hidden = "\x00\x1b\r\x85\u200e\u202e\u2069"
    word = f" {hidden}a\n\tb{hidden} "
    item = extension.Item(text=word, note=word)
    table = extension.Table(columns=[word], rows=[[word]])
    shown = [extension.Text(text=word).text, item.text, item.note]
    assert {*shown, *table.columns, *table.rows[0]} == {"a\n\tb"}
    with pytest.raises(ValidationError, match="at least 1 character"):
        extension.Text(text=hidden)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://example.org",
        "https://例子.tw/資料?a=b#c",
        "https://example.org:8443/@name",
    ],
)
def test_a_link_can_be_any_address_of_the_web(url):
    assert extension.Item(text="a", url=url).url == url


@pytest.mark.parametrize(
    ("make", "words"),
    [
        (
            lambda: extension.Table(columns=["a", "b"], rows=[[1]]),
            "each row needs one cell for each column",
        ),
        (
            lambda: extension.Table(
                columns=["a"] * 8, rows=[["x" * 99] * 8] * 30
            ),
            "a table has at most 20,000 characters",
        ),
    ],
)
def test_a_wrong_result_says_what_is_wrong(make, words):
    with pytest.raises(ValidationError, match=words):
        make()


@pytest.mark.parametrize(
    "url",
    [
        "www.example.org",
        "javascript:alert(1)",
        "https://",
        "https:///page",
        "https://:443",
        "https://example.org@example.com",
        "https://example.org/a b",
        "https://example.org/\u202egpj",
    ],
)
def test_a_link_that_leads_nowhere_or_deceives_is_refused(url):
    with pytest.raises(ValidationError, match="and then names a host"):
        extension.Item(text="a", url=url)


def test_an_agent_can_be_tested_without_the_site():
    steps = [extension.Step(tool="count", input={}, result={"total": 3})]
    turn = extension.Turn(
        message="How many?", language="en", reply="Three.", steps=steps
    )
    assert extension.Agent().answer(turn) == "Three."
    assert json.dumps(turn.steps[0].result) == '{"total": 3}'
