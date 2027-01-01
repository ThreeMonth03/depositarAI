"""All that your own agents and tools may import from depositarAI.

An agent answers messages that no search answers, and a tool does something
for an agent. Write a subclass, and name it in the settings file. Everything
else in this package can change with every version.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

__all__ = [
    "Agent",
    "Form",
    "Item",
    "List",
    "Service",
    "Step",
    "Table",
    "Text",
    "Tool",
    "ToolError",
    "Turn",
]


class Form(BaseModel):
    """Fields with types. The model fills in all of them."""

    model_config = ConfigDict(
        extra="forbid", json_schema_serialization_defaults_required=True
    )


# Control characters without the line break and the tab, and the marks for the
# direction of writing, which can turn the words around them.
_HIDDEN = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f"
    r"\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_LINK = re.compile(r"https?://(?!:)[^\s/?#@\\]+([/?#]\S*)?")


def _visible(value: Any) -> Any:
    """Remove what no visitor sees. The page shows no other text of yours."""
    return _HIDDEN.sub("", value).strip() if isinstance(value, str) else value


def _cell(value: Any) -> str:
    """A cell can also be a number, or empty."""
    return "" if value is None else _visible(str(value))


def _link(value: str) -> str:
    if value and (not _LINK.fullmatch(value) or _HIDDEN.search(value)):
        raise ValueError(
            "a link starts with https:// or http://, and then names a host"
        )
    return value


_Shown = Annotated[str, BeforeValidator(_visible)]
_Cell = Annotated[str, BeforeValidator(_cell), Field(max_length=200)]


MAX_REPLY_CHARS = 2000


class Text(Form):
    """A result of a tool that the page shows as text."""

    kind: Literal["text"] = "text"
    text: _Shown = Field(min_length=1, max_length=MAX_REPLY_CHARS)


class Table(Form):
    """A result of a tool that the page shows as a table."""

    kind: Literal["table"] = "table"
    columns: list[_Cell] = Field(min_length=1, max_length=8)
    rows: list[list[_Cell]] = Field(max_length=50)

    @model_validator(mode="after")
    def _fits(self):
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("each row needs one cell for each column")
        if sum(len(cell) for row in self.rows for cell in row) > 20_000:
            raise ValueError("a table has at most 20,000 characters")
        return self


class Item(Form):
    """One entry of a :class:`List`."""

    text: _Shown = Field(min_length=1, max_length=300)
    note: _Shown = Field(default="", max_length=400)
    url: Annotated[str, AfterValidator(_link)] = Field(
        default="", max_length=2048
    )


class List(Form):
    """A result of a tool that the page shows as a list with links."""

    kind: Literal["list"] = "list"
    items: list[Item] = Field(min_length=1, max_length=20)


class ToolError(Exception):
    """Says why a tool has no result. The model reads these words."""


@dataclass(frozen=True, kw_only=True)
class Service:
    """An address that gets data from a tool. The settings file names it."""

    address: str
    # Empty if the settings name no key.
    key: str = field(default="", repr=False)


class Tool:
    """Something that an agent can do."""

    # Tells the model what the tool is for.
    purpose: str = ""
    # The agent goes on without the result after this time.
    seconds: float = 10
    # What the model tells the tool. A form without fields says nothing.
    Input: type[Form] = Form
    # Those of the settings file that this tool may use, by their names. The
    # site fills them in after it has made the object.
    services: Mapping[str, Service] = MappingProxyType({})

    def run(self, request: Any) -> Any:
        """Return a Text, a Table or a List to show it on the page.

        The model alone reads any other result, which must fit into JSON.

        :param request: an object of the class ``Input``.
        :raises ToolError: to tell the model why there is no result.
        """
        raise NotImplementedError


Failure = Literal[
    "",
    "timeout",
    "busy",
    "refused",
    "wrong_input",
    "unreachable",
    "failed",
    "no_result",
    "withdrawn",
]


@dataclass(frozen=True, kw_only=True)
class Step:
    """One use of a tool, as the model read it.

    A step of the search is a MessagePiece in api/conversation/flow.py.
    """

    tool: str
    input: dict[str, Any]
    # JSON data. A Table is an object with "columns" and "rows".
    # A List has "items". A preview has "titles" and optional
    # "descriptions", both keyed by number as text, starting at "1".
    # A "note" says what was cut.
    result: Any = None
    # Says why there is no result.
    error: str = ""
    failure: Failure = ""


@dataclass(frozen=True, kw_only=True)
class Turn:
    """A message, and what the model made of it."""

    message: str
    # The language of the page, which the answer should have, too: on the
    # English page it is "en", also for the message "河川水溫". Only a request
    # that doesn't name the page's language goes by the message.
    language: Literal["zh", "en"]
    reply: str
    steps: Sequence[Step] = ()
    # The message before, if an agent answered it.
    previous: str = ""
    # Where the visitor is, as in "Friday 2026-12-25 14:30 (Asia/Taipei)".
    now: str = ""


class Agent:
    """Checks the reply of the model. The settings file has all the rest."""

    def after_tools(self, turn: Turn) -> str | None:
        """Offer an answer after a successful batch, or None to ask again.

        The reply is empty. The steps include earlier batches and the same
        shortened results the model reads. An error is logged and the agent
        asks again. Your answer method checks any text you offer.
        """
        return None

    def answer(self, turn: Turn) -> str:
        """Return the words that the page shows.

        :raises ValueError: if nobody should see the reply. Then the site
            goes on as if there were no agent.
        """
        return turn.reply
