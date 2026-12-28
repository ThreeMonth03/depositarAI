"""Pin what the packages of other people import from us."""

import inspect
import json
from typing import Annotated, get_args, get_origin

import pytest
from pydantic import ValidationError

from depositarai import extension

# Review changes here as an author of a subclass and as a caller. Keep
# reading the old form and document the change in the release notes.
PUBLIC = {
    "Agent": (
        "()",
        {
            "answer": "(self, turn: Turn) -> str",
            "after_tools": "(self, turn: Turn) -> str | None",
        },
    ),
    "Form": ("() -> None", {}),
    "Item": ("(*, text: str, note: str = '', url: str = '') -> None", {}),
    "List": (
        "(*, kind: Literal['list'] = 'list', items: list[Item]) -> None",
        {},
    ),
    "Service": ("(*, address: str, key: str = '') -> None", {}),
    "Step": (
        "(*, tool: str, input: dict[str, Any], result: Any = None, "
        "error: str = '', failure: Literal['', 'timeout', 'busy', 'refused', "
        "'wrong_input', 'unreachable', 'failed', 'no_result', "
        "'withdrawn'] = '') -> None",
        {},
    ),
    "Table": (
        "(*, kind: Literal['table'] = 'table', columns: list[str], "
        "rows: list[list[str]]) -> None",
        {},
    ),
    "Text": ("(*, kind: Literal['text'] = 'text', text: str) -> None", {}),
    "Tool": (
        "()",
        {
            "purpose": "''",
            "seconds": "10",
            "Input": "Form",
            "services": "mappingproxy({})",
            "run": "(self, request: Any) -> Any",
        },
    ),
    "ToolError": ("(self, /, *args, **kwargs)", {}),
    "Turn": (
        "(*, message: str, language: Literal['zh', 'en'], reply: str, "
        "steps: Sequence[Step] = (), previous: str = '', "
        "now: str = '') -> None",
        {},
    ),
}


def _annotation(value):
    # Pydantic includes validator addresses in Annotated metadata.
    if get_origin(value) is Annotated:
        return _annotation(get_args(value)[0])
    if get_origin(value) is list:
        return list[_annotation(get_args(value)[0])]
    return value


def _signature(function):
    signature = inspect.signature(function)
    parameters = [
        parameter.replace(annotation=_annotation(parameter.annotation))
        for parameter in signature.parameters.values()
    ]
    words = str(signature.replace(parameters=parameters))
    return (
        words.replace("typing.", "")
        .replace("depositarai.extension.", "")
        .replace("collections.abc.", "")
    )


def _described(value):
    if inspect.isfunction(value):
        return _signature(value)
    if inspect.isclass(value):
        return value.__name__
    return repr(value)


def _surface(public):
    # Exception itself has no introspectable constructor signature.
    constructor = public.__init__ if public is extension.ToolError else public
    fields = inspect.signature(constructor).parameters
    members = {
        name: _described(value)
        for name, value in vars(public).items()
        if not name.startswith("_")
        and name != "model_config"
        and name not in fields
    }
    return _signature(constructor), members


def test_the_public_names_and_signatures_stay():
    assert len(extension.__all__) == len(PUBLIC)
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
