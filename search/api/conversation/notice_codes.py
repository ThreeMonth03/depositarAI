"""Structured display notices paired with the private API's legacy text."""

from collections.abc import Sequence
from typing import Annotated, Generic, Literal, NotRequired, TypeVar

from pydantic import ConfigDict, Field, WrapValidator, with_config
from typing_extensions import TypedDict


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
    explanation: NotRequired[Literal["unsupported", "format", "period"]]


class Bounds(NoticeRecord):
    start: str | None
    end: str | None


class Conversion(Value):
    date: str
    inferred: bool


class PlaceChoice(Value):
    options: list[str]
    count: int


class Clarification(NoticeRecord):
    kind: str
    options: NotRequired[list[str]]


class Pairing(NoticeRecord):
    date: str
    format: str


class Guidance(NoticeRecord):
    kind: Literal["paired", "partial", "exclude_year"]
    year: NotRequired[int]
    period: NotRequired[Bounds]
    formats: NotRequired[list[str]]
    alternatives: NotRequired[list[Pairing]]


FixedCode = Literal[
    "off_topic",
    "unsafe",
    "identifying_detail",
    "missing_topic",
    "direction_narrow",
    "radius_out_of_range",
    "followup_not_answered",
    "file_contents_unavailable",
    "language_unapplied",
    "preference_unapplied",
    "no_preferred_area_match",
    "time_unapplied",
    "time_edit_unapplied",
    "recency_order",
    "value_not_answered",
    "lunar_time_unapplied",
    "direct_value_unavailable",
    "version_excluded",
]

PublicNotice = (
    Coded[FixedCode, NoticeRecord]
    | Coded[
        Literal[
            "applied_area",
            "invalid_date",
            "period_unapplied",
            "conditions_partially_applied",
        ],
        Value,
    ]
    | Coded[
        Literal[
            "conditions_omitted",
            "place_exclusion_unapplied",
            "conditions_cleared",
        ],
        Labels,
    ]
    | Coded[Literal["degraded", "plan_unavailable"], Labels]
    | Coded[Literal["range_corrected"], Bounds]
    | Coded[Literal["calendar_converted"], Conversion]
    | Coded[Literal["ambiguous_place"], PlaceChoice]
    | Coded[Literal["clarification"], Clarification]
    | Coded[Literal["condition_warning"], Guidance]
    | TextNotice
)


class NoticeDetails(NoticeRecord):
    message: NotRequired[PublicNotice]
    notices: NotRequired[list[PublicNotice]]
    followup_notice: NotRequired[PublicNotice]
    condition_warning: NotRequired[PublicNotice]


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

    def __add__(self, other):
        return join_notices((self, other))

    def __radd__(self, other):
        return join_notices((other, self))


def _items(value: str) -> Sequence[NoticeItem]:
    if isinstance(value, NoticeText):
        return value.items
    return [{"text": value}] if value else []


def join_notices(values):
    values = tuple(values)
    return NoticeText(
        "".join(values), [item for value in values for item in _items(value)]
    )


def coded(code: str, text: str, **params: object):
    return NoticeText(text, [{"code": code, "params": params, "text": text}])


def _preserve_notice(value, handler):
    text = handler(value)
    return value if isinstance(value, NoticeText) else text


NoticeString = Annotated[str, WrapValidator(_preserve_notice)]


def notice_details(turn):
    details = {
        field: getattr(turn, field).items[0]
        for field in ("message", "followup_notice", "condition_warning")
        if isinstance(getattr(turn, field), NoticeText)
    }
    if any(isinstance(value, NoticeText) for value in turn.notices):
        details["notices"] = [
            item for value in turn.notices for item in _items(value)
        ]
    return details or None
