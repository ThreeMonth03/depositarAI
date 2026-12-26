"""Exercise the examples beside each value through the question reader."""

import pytest
import tomllib

from depositarai.api.conversation.dates.time import (
    literal_spec,
    relative_literals,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.catalog.names import WORDS
from tests.api.conversation.turn.test_mentions import CLOCK


def examples():
    for path in sorted(WORDS.glob("*/*.toml")):
        rows = tomllib.loads(path.read_text(encoding="utf-8"))
        for value, row in rows.items():
            yield pytest.param(
                path.stem,
                value,
                row["match"],
                row["miss"],
                id=f"{path.parent.name}/{path.stem}/{value}",
            )


def values(field: str, query: str):
    if field == "period":
        for text in relative_literals(query):
            _, unit, offset = literal_spec(text)
            yield f"{unit}_{offset}"
        return
    for mention in read_mentions(query, CLOCK):
        if mention.field == field:
            yield " ".join(mention.values) or "notice"


@pytest.mark.parametrize(("field", "value", "match", "miss"), list(examples()))
def test_value_in_its_own_language(
    field: str, value: str, match: str, miss: str
):
    field = "formats" if field == "format" else field
    assert list(values(field, match)) == [value]
    assert value not in values(field, miss)
