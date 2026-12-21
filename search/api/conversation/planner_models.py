"""Represent planner actions and apply validated search plans."""

import unicodedata
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

from search.catalog.policy import CATALOG_FIELDS
from search.planning.contract import checked_query

from ..retrieval.schemas import (
    CatalogCondition,
    ExtensionCondition,
    FormatCondition,
)
from ..shared.dates import Interval
from ..shared.schemas import StrictModel
from ..shared.stages import Action
from .catalog_edits import CatalogEdit
from .decisions import ConditionDecisions, PeriodSelection, PlaceAnchor
from .file_edits import (
    MAX_EXTENSION_VALUES,
    ConditionFormatEdit,
    ExtensionEdit,
    FormatConflict,
    FormatEdit,
    apply_format_edit,
    canonical_format_edit,
)
from .mention_slots import MentionRoles
from .time import RelativeTime
from .wire_types import LunarTime, SearchState

_TOPIC_SENTINELS = frozenset({"keep", "clear"})


def _model_topic(value):
    if (
        isinstance(value, str)
        and unicodedata.normalize("NFKC", value).strip().casefold()
        in _TOPIC_SENTINELS
    ):
        return None
    return value


ModelTopic = Annotated[str | None, BeforeValidator(_model_topic)]


class ClarificationOptions(StrictModel):
    options: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(
        min_length=2,
        max_length=4,
        description="Distinct alternatives copied verbatim from the turn.",
    )

    @field_validator("options")
    @classmethod
    def distinct_options(cls, values):
        values = [checked_query(value) for value in values]
        if len(set(values)) != len(values):
            raise ValueError("duplicate clarification option")
        return values


Clarification = (
    Literal["month", "identifying_detail"] | ClarificationOptions | None
)


class ResourceTarget(StrictModel):
    """A literal file role or format to highlight on search cards."""

    role: str | None = Field(default=None, min_length=2, max_length=100)
    format: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def has_selector(self):
        if not (self.role or self.format):
            raise ValueError("resource target needs a selector")
        return self


class CatalogTurnPlan(StrictModel):
    """A non-mutating decision with a reference into the displayed cards."""

    action: Literal["ask_about_identified_record", "needs_file_contents"]
    record_rank: int | None = Field(ge=1, le=20)
    continue_record_question: bool = Field(
        default=False, exclude_if=lambda value: not value
    )


class TurnPlan(StrictModel):
    action: Literal["new_search", "refine", "clarify", "reject"]
    topic: str | None = Field(max_length=512)
    # The searched topic in Chinese when it is written in another language,
    # for ranking Chinese metadata. The turn translates it after planning
    # if the planner did not supply it. Defaults to None so that recorded
    # plans without it still replay.
    topic_zh: str | None = Field(default=None, max_length=256)
    browse: bool = Field(default=False, exclude_if=lambda value: not value)
    time_op: Literal["keep", "set", "clear", "lunar", "relative"]
    time: Interval | None
    lunar_time: LunarTime | None = None
    relative_time: RelativeTime | None = None
    negated_time: SkipJsonSchema[bool] = Field(
        default=False, exclude_if=lambda value: not value
    )
    formats: Literal["keep", "clear"] | ConditionFormatEdit
    # Defaults to keep so that recorded plans without it still replay.
    extensions: Literal["keep", "clear"] | ExtensionEdit = "keep"
    reason: Literal[
        "none",
        "ambiguous_time",
        "missing_topic",
        "unsupported_condition",
        "location_not_supported",
        "off_topic",
        "unsafe",
    ]
    clarification: Clarification = Field(
        default=None, exclude_if=lambda detail: detail is None
    )
    place_evidence: PlaceAnchor | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    period_selection: PeriodSelection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    decisions: ConditionDecisions | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    time_clear_text: str | None = Field(
        default=None,
        max_length=128,
        exclude_if=lambda value: value is None,
    )

    mention_roles: SkipJsonSchema[MentionRoles] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    mention_signature: SkipJsonSchema[str | None] = Field(
        default=None, exclude_if=lambda value: value is None
    )
    resource_target: ResourceTarget | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def coherent(self):
        self.check_topics()
        if (self.time_op == "set") != (self.time is not None):
            raise ValueError("time operation mismatch")
        if (self.time_op == "lunar") != (self.lunar_time is not None):
            raise ValueError("lunar operation mismatch")
        if (self.time_op == "relative") != (self.relative_time is not None):
            raise ValueError("relative operation mismatch")
        self.formats = canonical_format_edit(self.formats)
        self.extensions = canonical_format_edit(self.extensions)
        allowed: dict[str, set[str]] = {
            Action.NEW_SEARCH: {"none"},
            Action.CONTINUE: {"none"},
            Action.CLARIFY: {
                "ambiguous_time",
                "missing_topic",
                "unsupported_condition",
                "location_not_supported",
            },
            Action.REJECT: {"off_topic", "unsafe", "none"},
        }
        if self.reason not in allowed[self.action]:
            raise ValueError("action reason mismatch")
        self.check_clarification()
        self.check_non_search()
        if self.browse and (self.action != Action.NEW_SEARCH or self.topic):
            raise ValueError("browse requires a topicless new search")
        if self.action == Action.NEW_SEARCH and not (
            self.topic or self.browse
        ):
            raise ValueError("new search needs topic")
        return self

    def check_topics(self):
        if self.topic is not None:
            self.topic = (
                None
                if self.reason == "off_topic" and not self.topic.strip()
                else checked_query(self.topic)
            )
        if self.topic_zh is not None:
            self.topic_zh = checked_query(self.topic_zh)

    def check_non_search(self):
        if self.action in {Action.CLARIFY, Action.REJECT} and (
            (self.topic is not None and self.reason != "off_topic")
            or self.topic_zh is not None
            or self.time_op != "keep"
            or self.formats != "keep"
            or self.extensions != "keep"
            or self.resource_target is not None
            or self.decisions is not None
            or self.period_selection is not None
            or self.place_evidence is not None
        ):
            raise ValueError("non-search cannot change state")

    def check_clarification(self):
        if self.clarification is None:
            return
        reason = (
            "ambiguous_time"
            if self.clarification == "month"
            else "missing_topic"
        )
        if self.action != Action.CLARIFY or self.reason != reason:
            raise ValueError("clarification kind conflicts with action/reason")

    @property
    def has_browse_filter(self):
        for edit, kind in (
            (self.formats, FormatCondition),
            (self.extensions, ExtensionCondition),
        ):
            try:
                if apply_format_edit(None, edit, kind):
                    return True
            except FormatConflict:
                continue
        return self.time_op in {"set", "relative"}

    def apply(self, previous):
        if self.relative_time is not None:
            raise ValueError(
                "relative time must be resolved before state application"
            )
        if self.action not in {Action.NEW_SEARCH, Action.CONTINUE}:
            raise ValueError("not an executable plan")
        state = (
            SearchState(browse=self.browse)
            if self.action == Action.NEW_SEARCH
            else previous.model_copy(deep=True)
        )
        if self.topic is not None:
            state.topic = self.topic
            state.browse = False
        if self.time_op != "keep":
            state.time = self.time if self.time_op == "set" else None
            state.unapplied_time = (
                self.lunar_time if self.time_op == "lunar" else None
            )
        state.formats = apply_format_edit(state.formats, self.formats)
        state.extensions = apply_format_edit(
            state.extensions, self.extensions, ExtensionCondition
        )
        if not state.has_search:
            raise ValueError("refinement needs an existing search")
        return SearchState.model_validate(state.model_dump())


class PlannerTurnPlan(TurnPlan):
    """A compiled reply uses only the formats supported by text planning."""

    topic: str | None = Field(max_length=256)
    formats: Literal["keep", "clear"] | FormatEdit

    @model_validator(mode="after")
    def topicless_search_needs_conditions(self):
        if self.browse and (
            self.decisions
            and self.decisions.subject
            or not (self.has_browse_filter or self.mention_roles)
        ):
            raise ValueError("browse needs conditions and no subject decision")
        return self


class CatalogConditionPlan(TurnPlan):
    """An executable plan that can change exact catalog conditions."""

    action: Literal["new_search", "refine"]
    publisher: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    data_type: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    language: CatalogEdit | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    def apply(self, previous):
        state = super().apply(previous)
        for name in CATALOG_FIELDS:
            if edit := getattr(self, name):
                value = apply_format_edit(
                    getattr(state, name), edit, CatalogCondition
                )
                setattr(state, name, value)
        return SearchState.model_validate(state.model_dump())


CommittedPlan = TurnPlan | CatalogConditionPlan | CatalogTurnPlan


CatalogGroup = Literal[
    "publisher_include",
    "publisher_exclude",
    "data_type_include",
    "data_type_exclude",
    "language_include",
    "language_exclude",
]
ConditionGroup = Literal[
    "time",
    "place",
    "formats_include",
    "formats_exclude",
    "extensions_include",
    "extensions_exclude",
    CatalogGroup,
]


class ModelTurnPlan(StrictModel):
    """One value per field prevents contradictory
    operation/value pairs in JSON.
    """

    action: Literal["new_search", "refine", "clarify", "reject"] = Field(
        description=(
            "Use refine for follow-ups and corrections that continue the "
            "committed search. Use new_search for an independent subject."
        )
    )
    topic: ModelTopic = Field(max_length=256)
    time: Literal["keep", "clear"] | Interval | LunarTime | RelativeTime
    negated_time: SkipJsonSchema[bool] = False
    decisions: ConditionDecisions | None = None
    period_selection: PeriodSelection | None = None
    time_clear_text: str | None = Field(
        default=None,
        max_length=128,
        description="For clear, copy the latest turn's time cancellation.",
    )
    formats: Literal["keep", "clear"] | FormatEdit
    # Optional: most turns never mention a file extension.
    extensions: Literal["keep", "clear"] | ExtensionEdit = "keep"
    reason: Literal[
        "none",
        "ambiguous_time",
        "missing_topic",
        "unsupported_condition",
        "location_not_supported",
        "off_topic",
        "unsafe",
    ]
    clarification: Clarification = Field(
        default=None,
        description=(
            "Clarify only when a missing decision changes the search. "
            "Use month with ambiguous_time for an undecided target month, "
            "identifying_detail with missing_topic for an unknown identifier, "
            "or options with missing_topic to ask the user to choose."
        ),
    )

    resource_target: ResourceTarget | None = None
    mention_roles: SkipJsonSchema[MentionRoles] = Field(default_factory=dict)

    def compile(self):
        return PlannerTurnPlan.model_validate(
            {
                "action": self.action,
                "mention_roles": self.mention_roles,
                "topic": self.topic,
                "browse": self.action == "new_search" and self.topic is None,
                "decisions": self.decisions,
                "period_selection": self.period_selection,
                "reason": self.reason,
                "resource_target": self.resource_target,
                "clarification": self.clarification,
                "time_clear_text": self.time_clear_text
                if self.time == "clear"
                else None,
                "time_op": self.time
                if isinstance(self.time, str)
                else "lunar"
                if isinstance(self.time, LunarTime)
                else "relative"
                if isinstance(self.time, RelativeTime)
                else "set",
                "time": self.time.model_dump()
                if isinstance(self.time, Interval)
                else None,
                "lunar_time": self.time.model_dump()
                if isinstance(self.time, LunarTime)
                else None,
                "relative_time": self.time.model_dump()
                if isinstance(self.time, RelativeTime)
                else None,
                "formats": self.formats
                if isinstance(self.formats, str)
                else self.formats.model_dump(),
                "extensions": self.extensions
                if isinstance(self.extensions, str)
                else self.extensions.model_dump(),
            }
        )


class InvalidModelExtensions(ValueError):
    """A search plan valid apart from a malformed extension edit."""


class TooManyModelExtensions(InvalidModelExtensions):
    """A search plan valid apart from an extension group over the limit."""


def _over_extension_limit(edit):
    """Whether a raw extension edit lists more values than a group holds."""
    if type(edit) is not dict:
        return False
    include = edit.get("include")
    lists = (
        include.get("values") if type(include) is dict else None,
        edit.get("exclude"),
    )
    return any(
        type(values) is list and len(values) > MAX_EXTENSION_VALUES
        for values in lists
    )


def _valid_without_extensions(value):
    if (
        type(value) is not dict
        or value.get("action") not in {"new_search", "refine"}
        or value.get("extensions", "keep") == "keep"
    ):
        return False
    try:
        ModelTurnPlan.model_validate({**value, "extensions": "keep"}).compile()
    except (ValueError, TypeError, KeyError):
        return False
    return True


class ReversedModelTime(ValueError):
    """A search plan valid apart from an interval written end first."""

    def __init__(self, interval):
        super().__init__("reversed model interval")
        self.interval = interval


def _ordered_model_time(value):
    """The model's interval in order, when only its order is wrong."""
    time = value.get("time") if type(value) is dict else None
    if type(time) is not dict or set(time) != {"start", "end"}:
        return None
    ordered = {"start": time["end"], "end": time["start"]}
    try:
        ModelTurnPlan.model_validate({**value, "time": ordered}).compile()
    except (ValueError, TypeError, KeyError):
        return None
    return Interval.model_validate(ordered)


def _read_search_decisions(value):
    value = value.copy()
    if "decisions" in value:
        value["decisions"] = ConditionDecisions.read(value["decisions"])
    if value.get("period_selection") is not None:
        try:
            value["period_selection"] = PeriodSelection.model_validate(
                value["period_selection"]
            )
        except ValueError:
            value.pop("period_selection")
            decisions = value.get("decisions")
            if decisions:
                decisions.time = None
    return value


def compile_model_plan(value):
    """Validate one model output and compile it to a TurnPlan.

    A grammar may ignore the extension pattern or copy a range written end
    first. When only the extension edit is malformed, raise
    InvalidModelExtensions so the turn asks the user, as for an unstated
    value, or TooManyModelExtensions for a group the contract cannot hold;
    when only the interval order is, raise ReversedModelTime. The plan is
    never partly applied.
    """
    if isinstance(value, dict) and value.get("action") in (
        "ask_about_identified_record",
        "needs_file_contents",
    ):
        return CatalogTurnPlan.model_validate(value)
    if isinstance(value, dict) and value.get("action") in (
        "new_search",
        "refine",
    ):
        value = _read_search_decisions(value)
    try:
        return ModelTurnPlan.model_validate(value).compile()
    except (ValueError, TypeError, KeyError) as error:
        ordered = _ordered_model_time(value)
        if ordered is not None:
            raise ReversedModelTime(ordered) from error
        if not _valid_without_extensions(value):
            raise
        if _over_extension_limit(value["extensions"]):
            raise TooManyModelExtensions("too many extensions") from error
        raise InvalidModelExtensions("invalid model extensions") from error
