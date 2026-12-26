"""Structured display notices paired with the private API's legacy text."""

from collections.abc import Iterable, Sequence
from typing import (
    TYPE_CHECKING,
    Annotated,
    Generic,
    Literal,
    NotRequired,
    TypeVar,
)

from pydantic import (
    ConfigDict,
    Field,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    with_config,
)
from typing_extensions import TypedDict

if TYPE_CHECKING:
    from .turn_replies import TurnResponse


@with_config(
    ConfigDict(
        extra="ignore", json_schema_extra={"additionalProperties": False}
    )
)
class NoticeRecord(TypedDict):
    pass


class TextNotice(NoticeRecord):
    text: str


Code = TypeVar("Code")
Params = TypeVar("Params")


class Coded(NoticeRecord, Generic[Code, Params]):
    code: Code
    params: Params
    text: NotRequired[str]


DisplayValue = Annotated[str, Field(max_length=1024)]


class Value(NoticeRecord):
    value: DisplayValue


class Label(NoticeRecord):
    kind: Literal["literal", "excluded", "category"]
    value: DisplayValue


class Labels(NoticeRecord):
    labels: Annotated[list[Label], Field(max_length=128)]
    explanation: NotRequired[Literal["unsupported"]]


class Bounds(NoticeRecord):
    start: str | None
    end: str | None


class Conversion(Value):
    date: str
    inferred: bool


class FileVersion(Value):
    date: str


class PlaceChoice(Value):
    options: list[str]
    count: int
    codes: NotRequired[list[str]]


FixedCode = Literal[
    "off_topic",
    "distress",
    "unsafe",
    "missing_topic",
    "search_unchanged",
    "file_contents_unavailable",
    "preference_unapplied",
    "no_preferred_area_match",
    "recency_order",
    "value_not_answered",
    "lunar_time_unapplied",
    "direct_value_unavailable",
    "version_excluded",
    "version_unconfirmed",
    "degraded",
    "plan_unavailable",
]

PublicNotice = (
    Coded[FixedCode, NoticeRecord]
    | Coded[
        Literal[
            "conditions_omitted",
            "place_exclusion_unapplied",
            "searched_as_text",
        ],
        Labels,
    ]
    | Coded[Literal["range_corrected"], Bounds]
    | Coded[Literal["calendar_converted"], Conversion]
    | Coded[Literal["ambiguous_place"], PlaceChoice]
    | Coded[Literal["version_unlinked"], FileVersion]
    | TextNotice
)


class NoticeDetails(NoticeRecord):
    message: NotRequired[PublicNotice]
    notices: NotRequired[list[PublicNotice]]
    followup_notice: NotRequired[PublicNotice]


class NoticeItem(TypedDict):
    text: str
    code: NotRequired[str]
    params: NotRequired[dict[str, object]]


class NoticeText(str):
    """Carry display operands through private text comparisons and packing."""

    items: Sequence[NoticeItem]

    def __new__(cls, text: str, items: Sequence[NoticeItem] = ()):
        value = super().__new__(cls, text)
        value.items = items
        return value

    def __add__(self, other: str):
        return join_notices((self, other))

    def __radd__(self, other: str):
        return join_notices((other, self))


def _items(value: str) -> Sequence[NoticeItem]:
    if isinstance(value, NoticeText):
        return value.items
    return [{"text": value}] if value else []


def join_notices(values: Iterable[str]):
    values = tuple(values)
    return NoticeText(
        "".join(values), [item for value in values for item in _items(value)]
    )


def coded(code: str, text: str, **params: object):
    return NoticeText(text, [{"code": code, "params": params, "text": text}])


def _preserve_notice(value: object, handler: ValidatorFunctionWrapHandler):
    text = handler(value)
    return value if isinstance(value, NoticeText) else text


NoticeString = Annotated[str, WrapValidator(_preserve_notice)]


def notice_details(turn: "TurnResponse"):
    details = {
        field: getattr(turn, field).items[0]
        for field in ("message", "followup_notice")
        if isinstance(getattr(turn, field), NoticeText)
    }
    if any(isinstance(value, NoticeText) for value in turn.notices):
        details["notices"] = [
            item for value in turn.notices for item in _items(value)
        ]
    return details or None
