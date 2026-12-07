"""Search-session state is typed data,
never a transcript or a model summary.
"""

import copy
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from search.catalog.formats import MAX_EXTENSION_CHARS, literal_extension
from search.planning.contract import checked_query
from search.planning.predicates import (
    FORMATS,
    FormatName,
    validate_conditions,
)
from ..retrieval.schemas import (
    ExtensionCondition,
    FormatCondition,
    QueryContext,
    RetrievalResponse,
)
from ..shared.schemas import StrictModel
from .calendar import fiscal_year_offset, stated_civil_periods
from .time import RelativeTime, literal_spec, relative_literals


class Interval(StrictModel):
    start: str | None = Field(max_length=10)
    end: str | None = Field(max_length=10)

    @model_validator(mode="after")
    def dates(self):
        validate_conditions({"time": self.model_dump()})
        return self


class LunarTime(StrictModel):
    """Literal search text, never an executable date interval."""

    calendar: Literal["lunar"]
    text: str = Field(min_length=1, max_length=128)

    @field_validator("text")
    @classmethod
    def literal_text(cls, value):
        return checked_query(value)


MAX_FORMAT_VALUES = 4
FormatValues = Annotated[
    list[FormatName],
    Field(
        min_length=1,
        max_length=MAX_FORMAT_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
]


def _unique(values):
    if len(values) != len(set(values)):
        raise ValueError("duplicate formats")
    return values


class IncludeEdit(StrictModel):
    """Replace the required-format group: any one, or every listed format."""

    mode: Literal["any", "all"]
    values: FormatValues

    @field_validator("values")
    @classmethod
    def unique_values(cls, value):
        return _unique(value)


class FormatEdit(StrictModel):
    """Edit each format group: keep it, clear it, or replace it whole."""

    include: Literal["keep", "clear"] | IncludeEdit
    exclude: Literal["keep", "clear"] | FormatValues

    @field_validator("exclude")
    @classmethod
    def unique_exclusions(cls, value):
        return value if isinstance(value, str) else _unique(value)


# A model may write ".CSV" or "csv"; the edit stores the canonical form.
ExtensionText = Annotated[
    str,
    Field(
        max_length=MAX_EXTENSION_CHARS + 1,
        pattern=r"^\.?[A-Za-z0-9]{1,16}(?:\.[A-Za-z0-9]{1,16}){0,2}$",
    ),
]
MAX_EXTENSION_VALUES = 4
ExtensionValues = Annotated[
    list[ExtensionText],
    Field(
        min_length=1,
        max_length=MAX_EXTENSION_VALUES,
        json_schema_extra={"uniqueItems": True},
    ),
]


def _canonical_extensions(values):
    # ".CSV" and "csv" are one literal value; keep it once, in order.
    return list(dict.fromkeys(literal_extension(value) for value in values))


class ExtensionInclude(StrictModel):
    """Replace the required-extension group: any one, or every value."""

    mode: Literal["any", "all"]
    values: ExtensionValues

    @field_validator("values")
    @classmethod
    def canonical_values(cls, value):
        return _canonical_extensions(value)


class ExtensionEdit(StrictModel):
    """Edit each literal-extension group: keep, clear or replace it whole."""

    include: Literal["keep", "clear"] | ExtensionInclude
    exclude: Literal["keep", "clear"] | ExtensionValues

    @field_validator("exclude")
    @classmethod
    def canonical_exclusions(cls, value):
        return (
            value if isinstance(value, str) else _canonical_extensions(value)
        )

    def values(self):
        """Every extension this edit writes into the state."""
        include = [] if isinstance(self.include, str) else self.include.values
        exclude = [] if isinstance(self.exclude, str) else self.exclude
        return [*include, *exclude]


# A bare value is stated only in the list right after an extension word:
# 「副檔名不要 zip、rar」, "extension: csv". Linking words may come only
# between the word and the first value; values are separated by commas
# or conjunctions. Text is NFKC-normalized, so "，" and "：" are ASCII.
_LISTED = r"\.?[a-z0-9]+(?:\.[a-z0-9]+)*"
_LIST_SEPARATOR = r"\s*(?:[,、/]|和|與|与|及|或|\band\b|\bor\b)\s*"
_EXTENSION_LIST = re.compile(
    r"(?:副檔名|副档名|延伸檔名|擴展名|扩展名|\bextensions?\b|\bsuffix(?:es)?\b)"
    r"(?:\s|[:=]|是|為|为|不是|不要|只要|要|\bis\b)*"
    r"(" + _LISTED + r"(?:" + _LIST_SEPARATOR + _LISTED + r")*)"
)


def stated_extension(value, text):
    """Whether text states one canonical extension.

    Dotted anywhere (".abc123", "monitoring.csv.gz"), or bare in the list
    right after an extension word. Elsewhere a bare word may be a format
    or topic, as in 「CSV 格式」. Model output alone never grounds one.
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    # Whole suffix only: "csv" is not stated by ".csv.gz" or ".csv2".
    body = re.escape(value) + r"(?![a-z0-9]|\.[a-z0-9])"
    if re.search(r"\." + body, text):
        return True
    return any(
        value == item.removeprefix(".")
        for listed in _EXTENSION_LIST.finditer(text)
        for item in re.split(_LIST_SEPARATOR, listed.group(1))
    )


def ungrounded_extensions(plan, state, texts):
    """Whether a plan writes an extension the user did not state.

    A refinement may restate the committed values; a new search starts
    from nothing. Every other value must appear in the user's own text.
    """
    if isinstance(plan.extensions, str):
        return False
    committed = (
        {*state.extensions.include, *state.extensions.exclude}
        if plan.action == "refine" and state.extensions is not None
        else set()
    )
    return any(
        value not in committed
        and not any(stated_extension(value, text) for text in texts)
        for value in plan.extensions.values()
    )


_FORMAT_NAME = (
    r"(?<![a-z0-9])(?:"
    + "|".join(sorted(FORMATS, key=len, reverse=True))
    + r")(?![a-z0-9])"
)
_OR = re.compile(r"或(?:者是?|是)?(?![許许])|[還还]是|\bor\b", re.IGNORECASE)
_DOTTED_SUFFIX = r"\.[a-z0-9]+(?:\.[a-z0-9]+)*"
_STANDALONE_SUFFIX = re.compile(rf"(?<![a-z0-9.]){_DOTTED_SUFFIX}")
_FORMAT_ALIASES = {
    "JPG": "JPEG",
    "SHAPEFILE": "SHP",
    "逗號分隔": "CSV",
    "逗号分隔": "CSV",
    "COMMA SEPARATED VALUES": "CSV",
    "EXCEL": "XLSX",
}
_FORMAT_WORD = re.compile(
    rf"(?<!\.){_FORMAT_NAME}"
    r"|(?<![a-z0-9.])(?:JPG|SHAPEFILE|逗[號号]分隔"
    r"|COMMA(?:-|\s+)SEPARATED\s+VALUES"
    r"|EXCEL(?=\s*(?:格式|[檔档]|\bFORMAT\b)))(?![a-z0-9])",
    re.IGNORECASE,
)
_FILE_CONDITION = re.compile(
    rf"{_FORMAT_WORD.pattern}|{_DOTTED_SUFFIX}|副[檔档]名|\bextensions?\b",
    re.IGNORECASE,
)


def stated_formats(text):
    """Read recognized format words, with their canonical spelling."""
    text = _EXTENSION_LIST.sub(
        " ", unicodedata.normalize("NFKC", text).casefold()
    )
    words = (
        re.sub(r"[-\s]+", " ", match[0].upper())
        for match in _FORMAT_WORD.finditer(text)
    )
    return {_FORMAT_ALIASES.get(word, word) for word in words}


def ungrounded_formats(plan, state, texts):
    """Check both format groups against the stated and committed values."""
    edit = plan.formats
    if isinstance(edit, str):
        return False
    allowed = set().union(*map(stated_formats, texts))
    if state.formats:
        allowed.update(state.formats.include, state.formats.exclude)
    included = () if isinstance(edit.include, str) else edit.include.values
    excluded = () if isinstance(edit.exclude, str) else edit.exclude
    return bool(set(included).union(excluded) - allowed)


def _stated_branch_times(text):
    values = set(stated_civil_periods(text))
    for literal in relative_literals(text):
        try:
            values.add(literal_spec(literal))
        except ValueError:
            continue
    return frozenset(values)


def _stated_branch_file_values(text):
    values = stated_formats(text)
    text = text.casefold()
    suffixes = set(_STANDALONE_SUFFIX.findall(text))
    suffixes.update(
        item
        for listed in _EXTENSION_LIST.finditer(text)
        for item in re.split(_LIST_SEPARATOR, listed.group(1))
    )
    for suffix in suffixes:
        try:
            values.add("." + literal_extension(suffix))
        except ValueError:
            continue
    return frozenset(values)


def restates_alternative(text, pending):
    """A reply supplies the time and any file dimension of the question."""
    return bool(_stated_branch_times(text)) and (
        not _FILE_CONDITION.search(pending)
        or bool(_FILE_CONDITION.search(text))
    )


def cross_field_alternatives(text):
    """Detect alternatives with explicit differences in both dimensions."""
    branches = _OR.split(unicodedata.normalize("NFKC", text))
    if len(branches) < 2:
        return False
    return (
        len(
            {
                times
                for part in branches
                if (times := _stated_branch_times(part))
            }
        )
        > 1
        and len(
            {
                values
                for part in branches
                if (values := _stated_branch_file_values(part))
            }
        )
        > 1
    )


_FORMAT_AND = r"\s*(?:和|跟|與|与|及|以及|還有|还有|、|/|,|&|\band\b)?\s*"
_FORMAT_ITEM = rf"(?:{_FORMAT_WORD.pattern})(?:\s*(?:格式|[檔档](?:案)?))?"
_FORMAT_CHOICE = rf"\s*(?:{_OR.pattern})\s*"
_REPLACE_FORMATS = re.compile(
    r"(?:格式\s*)?(?:改成|改[為为]|換成|换成)\s*(?:只要\s*)?"
    rf"(?:(?P<all>{_FORMAT_ITEM}(?:{_FORMAT_AND}{_FORMAT_ITEM})+)\s*都要"
    rf"|{_FORMAT_ITEM}(?:{_FORMAT_CHOICE}{_FORMAT_ITEM})+"
    r"(?:\s*(?:任一(?:即可|就好)?|都可(?:以)?))?"
    rf"|{_FORMAT_ITEM})",
    re.IGNORECASE,
)
# Wording that requires each listed format: 要有 CSV 也要有 PDF, CSV 和 PDF
# 都要, 同時有 CSV 和 PDF, both CSV and PDF. Naming formats is not enough.
_ALL_FORMATS = re.compile(
    rf"(?<!不)要有?\s*{_FORMAT_NAME}"
    rf"(?:\s*,?\s*(?:也|還|还)(?:要|需要)有?\s*{_FORMAT_NAME})+"
    rf"|{_FORMAT_NAME}(?:{_FORMAT_AND}{_FORMAT_NAME})+\s*"
    r"(?:兩種|两种|兩個|两个|全部)?\s*都\s*(?:要|需要|必須|必须|得)"
    r"(?!排除|去掉|移除|剔除)"
    rf"|同[時时]\s*(?:要|需要)?\s*(?:有|包含|包括|列有)?\s*{_FORMAT_NAME}"
    rf"(?:{_FORMAT_AND}{_FORMAT_NAME})+"
    rf"|\bboth\s+{_FORMAT_NAME}(?:{_FORMAT_AND}{_FORMAT_NAME})+",
    re.IGNORECASE,
)


def required_together(text):
    """Formats the text says are each required, by fixed wording only."""
    text = unicodedata.normalize("NFKC", text)
    return frozenset(
        name.upper()
        for match in _ALL_FORMATS.finditer(text)
        for name in re.findall(_FORMAT_NAME, match[0], re.IGNORECASE)
    )


def format_replacement(query):
    """Read a whole, explicit format replacement with an unambiguous mode."""
    match = _REPLACE_FORMATS.fullmatch(query.rstrip(" .!?。"))
    if match is None:
        return None
    values = sorted(stated_formats(match[0]))
    if not 1 <= len(values) <= MAX_FORMAT_VALUES:
        return None
    return FormatEdit(
        include=IncludeEdit(
            mode="all" if match["all"] else "any", values=values
        ),
        exclude="keep",
    )


def stated_format_mode(plan, texts):
    """Require every listed format when the user's wording says so.

    A small model may read 「要有 CSV 也要有 PDF」 as any one of them. Only
    an edit listing exactly the formats such wording names changes, and
    only its mode; any other edit, and wording that merely names formats,
    stays as planned.
    """
    edit = plan.formats
    if isinstance(edit, str) or isinstance(edit.include, str):
        return plan
    stated = frozenset().union(*map(required_together, texts))
    if (
        edit.include.mode == "all"
        or len(stated) < 2
        or set(edit.include.values) != stated
    ):
        return plan
    formats = edit.model_dump()
    formats["include"]["mode"] = "all"
    return TurnPlan.model_validate({**plan.model_dump(), "formats": formats})


class FormatConflict(ValueError):
    """One format or extension would be both required and excluded."""


def apply_format_edit(current, edit, condition=FormatCondition):
    """Return the committed value group after one validated edit."""
    if edit == "keep":
        return current
    if edit == "clear":
        return None
    mode, include, exclude = (
        (current.mode, list(current.include), list(current.exclude))
        if current is not None
        else ("any", [], [])
    )
    if edit.include == "clear":
        mode, include = "any", []
    elif edit.include != "keep":
        mode, include = edit.include.mode, list(edit.include.values)
    if edit.exclude == "clear":
        exclude = []
    elif edit.exclude != "keep":
        exclude = list(edit.exclude)
    if not include and not exclude:
        return None
    if set(include) & set(exclude):
        raise FormatConflict("value included and excluded")
    return condition(mode=mode, include=include, exclude=exclude)


def canonical_format_edit(value):
    """Collapse an edit that keeps or clears both groups to one keyword."""
    if (
        isinstance(value, (FormatEdit, ExtensionEdit))
        and value.include == value.exclude
    ):
        if value.include in ("keep", "clear"):
            return value.include
    return value


class SearchState(StrictModel):
    topic: str = Field(default="", max_length=256)
    time: Interval | None = None
    formats: FormatCondition | None = None
    extensions: ExtensionCondition | None = None
    unapplied_time: LunarTime | None = None

    @model_validator(mode="after")
    def exclusive_time(self):
        if self.time is not None and self.unapplied_time is not None:
            raise ValueError(
                "cannot apply civil and unresolved lunar time together"
            )
        return self

    @field_validator("topic")
    @classmethod
    def topic_text(cls, value):
        return checked_query(value) if value else value


class TurnRequest(StrictModel):
    query: str = Field(min_length=1, max_length=512)
    state: SearchState = Field(default_factory=SearchState)
    pending: str | None = Field(default=None, max_length=512)
    context: QueryContext | None = None
    top_k: int = Field(default=5, ge=1, le=20)

    @field_validator("query", "pending")
    @classmethod
    def query_text(cls, value):
        return checked_query(value) if value is not None else None


class PlanRequest(TurnRequest):
    """A turn as the engine hands it to the planner.

    value_question is the engine's closed cue reading, and retry_after the
    worker error of this turn's first, unreadable plan; neither is client
    input: the public API reads a TurnRequest, which forbids both fields.
    The planner receives them as program notes, not as part of the
    untrusted turn.
    """

    value_question: bool = False
    retry_after: (
        Literal["planner_incomplete", "planner_invalid_output"] | None
    ) = None


class TurnPlan(StrictModel):
    action: Literal["new_search", "refine", "clarify", "reject"]
    topic: str | None = Field(max_length=256)
    # The searched topic in Chinese when it is written in another language,
    # for ranking Chinese metadata. The turn translates it after planning
    # and never stores it. Defaults to None so that recorded plans without
    # it still replay.
    topic_zh: str | None = Field(default=None, max_length=256)
    time_op: Literal["keep", "set", "clear", "lunar", "relative"]
    time: Interval | None
    lunar_time: LunarTime | None = None
    relative_time: RelativeTime | None = None
    formats: Literal["keep", "clear"] | FormatEdit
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

    @model_validator(mode="after")
    def coherent(self):
        if self.topic is not None:
            self.topic = checked_query(self.topic)
        if self.topic_zh is not None:
            self.topic_zh = checked_query(self.topic_zh)
        if (self.time_op == "set") != (self.time is not None):
            raise ValueError("time operation mismatch")
        if (self.time_op == "lunar") != (self.lunar_time is not None):
            raise ValueError("lunar operation mismatch")
        if (self.time_op == "relative") != (self.relative_time is not None):
            raise ValueError("relative operation mismatch")
        self.formats = canonical_format_edit(self.formats)
        self.extensions = canonical_format_edit(self.extensions)
        allowed = {
            "new_search": {"none"},
            "refine": {"none"},
            "clarify": {
                "ambiguous_time",
                "missing_topic",
                "unsupported_condition",
                "location_not_supported",
            },
            "reject": {"off_topic", "unsafe"},
        }
        if self.reason not in allowed[self.action]:
            raise ValueError("action reason mismatch")
        if self.action in {"clarify", "reject"} and (
            self.topic is not None
            or self.topic_zh is not None
            or self.time_op != "keep"
            or self.formats != "keep"
            or self.extensions != "keep"
        ):
            raise ValueError("non-search cannot change state")
        if self.action == "new_search" and not self.topic:
            raise ValueError("new search needs topic")
        return self

    def apply(self, previous):
        if self.relative_time is not None:
            raise ValueError(
                "relative time must be resolved before state application"
            )
        if self.action not in {"new_search", "refine"}:
            raise ValueError("not an executable plan")
        state = (
            SearchState()
            if self.action == "new_search"
            else previous.model_copy(deep=True)
        )
        if self.topic is not None:
            state.topic = self.topic
        if self.time_op != "keep":
            state.time = self.time if self.time_op == "set" else None
            state.unapplied_time = (
                self.lunar_time if self.time_op == "lunar" else None
            )
        state.formats = apply_format_edit(state.formats, self.formats)
        state.extensions = apply_format_edit(
            state.extensions, self.extensions, ExtensionCondition
        )
        if not state.topic:
            raise ValueError("refinement needs an existing topic")
        return SearchState.model_validate(state.model_dump())


class TurnResponse(StrictModel):
    # degraded: the line could not take the turn, so a plain search of the
    # latest text ran instead, with no conditions, reranking or overview,
    # and the state is unchanged.
    status: Literal[
        "ok", "rejected", "clarification_required", "unavailable", "degraded"
    ]
    message: str
    state: SearchState
    search: RetrievalResponse | None = None
    reason: str = "none"
    timing_ms: dict[str, float] = Field(default_factory=dict)
    revision: str
    notices: list[str] = Field(default_factory=list, max_length=4)
    # The validated plan behind this reply: the one applied to the state,
    # or the model's own reject/clarify decision; null when a rule or
    # failure ended the turn before a plan was used. Only the website trace
    # keeps it.
    plan: TurnPlan | None = None

    @model_validator(mode="after")
    def search_has_its_plan(self):
        if self.status == "ok" and (
            self.plan is None
            or self.plan.action not in {"new_search", "refine"}
        ):
            raise ValueError("search result needs its executed plan")
        return self

    @model_validator(mode="after")
    def degraded_is_a_plain_search(self):
        if self.status == "degraded" and (
            self.search is None
            or self.search.status != "ok"
            or self.search.applied_conditions is not None
            or self.search.relevant_count is not None
            or self.plan is not None
            or self.notices
        ):
            raise ValueError("a degraded reply is one plain search")
        return self


# Fields only the website's consented trace keeps, in model_dump(exclude=)
# form; the website removes them before replying to the browser.
TRACE_ONLY = {"plan": True, "search": {"rerank_scores": True}}


class BrowserTurnResponse(TurnResponse):
    """A turn as the website returns it to the browser."""

    @model_validator(mode="before")
    @classmethod
    def without_trace_fields(cls, value):
        search = value.get("search") if isinstance(value, dict) else None
        if isinstance(value, dict) and (
            "plan" in value
            or (isinstance(search, dict) and "rerank_scores" in search)
        ):
            raise ValueError("trace-only field in a browser reply")
        return value

    @model_validator(mode="after")
    def search_has_its_plan(self):
        # Replaces the API's rule: the website removed the plan.
        return self


DatasetId = Annotated[
    str, Field(pattern=r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
]
MAX_OVERVIEW_DATASETS = 5


class OverviewRequest(StrictModel):
    """Ask for a cited overview of datasets already returned by a turn.

    The API reads the datasets' metadata from its own sealed catalog; the
    caller supplies only their identities, in card order.
    """

    query: str = Field(min_length=1, max_length=512)
    catalog_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_ids: list[DatasetId] = Field(
        min_length=1, max_length=MAX_OVERVIEW_DATASETS
    )

    @field_validator("query")
    @classmethod
    def query_text(cls, value):
        return checked_query(value)

    @field_validator("dataset_ids")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("duplicate dataset")
        return value


class OverviewSentence(StrictModel):
    text: str = Field(min_length=1, max_length=200)
    # 1-based positions in OverviewRequest.dataset_ids.
    sources: list[int] = Field(min_length=1, max_length=3)

    @field_validator("sources")
    @classmethod
    def ordered_sources(cls, value):
        if value != sorted(set(value)) or not all(
            type(i) is int and 1 <= i <= MAX_OVERVIEW_DATASETS for i in value
        ):
            raise ValueError("invalid sources")
        return value


class OverviewResponse(StrictModel):
    status: Literal["ok", "none", "unavailable"]
    sentences: list[OverviewSentence] = Field(max_length=3)
    revision: str
    timing_ms: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def sentences_need_ok(self):
        if (self.status == "ok") != bool(self.sentences):
            raise ValueError("overview status disagrees with sentences")
        return self


class ModelTurnPlan(StrictModel):
    """One value per field prevents contradictory
    operation/value pairs in JSON.
    """

    action: Literal["new_search", "refine", "clarify", "reject"]
    topic: str | None = Field(max_length=256)
    time: Literal["keep", "clear"] | Interval | LunarTime | RelativeTime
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

    def compile(self):
        return TurnPlan.model_validate(
            {
                "action": self.action,
                "topic": self.topic,
                "reason": self.reason,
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


def compile_model_plan(value):
    """Validate one model output and compile it to a TurnPlan.

    A grammar may ignore the extension pattern or copy a range written end
    first. When only the extension edit is malformed, raise
    InvalidModelExtensions so the turn asks the user, as for an unstated
    value, or TooManyModelExtensions for a group the contract cannot hold;
    when only the interval order is, raise ReversedModelTime. The plan is
    never partly applied.
    """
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


def model_plan_schema(
    *, allow_refine=True, relative_only=False, relative_texts=()
):
    """Constrain action/reason pairs in generation, not just after generation.

    Ollama's JSON grammar supports anyOf. Separate branches also prevent a
    clarification/rejection from carrying partially executable filters.
    Python validation remains the final authority for dates and state changes.
    """
    base = ModelTurnPlan.model_json_schema()
    definitions = base.pop("$defs", {})
    # Match runtime mode/value constraints in generation too, so arithmetic
    # intent mistakes become grounded clarifications, not malformed-plan 503s.
    relative = definitions["RelativeTime"]
    if relative_texts:
        # Choose an exact detected span, not a free-form quotation that can
        # accidentally swallow a suffix (e.g. 最近一年 + 的). The engine still
        # verifies its meaning and rejects incomplete/compound constraints.
        relative["properties"]["text"] = {
            "type": "string",
            "enum": list(relative_texts),
        }
    alternatives = []
    for mode, low, high in (
        ("rolling", 1, 1000),
        ("calendar", -1000, 0),
        ("to_date", 0, 0),
    ):
        variant = copy.deepcopy(relative)
        variant["properties"]["mode"] = {"type": "string", "enum": [mode]}
        variant["properties"]["value"] = {
            "type": "integer",
            "minimum": low,
            "maximum": high,
        }
        alternatives.append(variant)
    next_fiscal_year = [
        text for text in relative_texts if fiscal_year_offset(text) == 1
    ]
    if next_fiscal_year:
        variant = copy.deepcopy(relative)
        variant["properties"].update(
            mode={"type": "string", "enum": ["calendar"]},
            unit={"type": "string", "enum": ["year"]},
            value={"type": "integer", "minimum": 1, "maximum": 1},
            text={"type": "string", "enum": next_fiscal_year},
        )
        alternatives.append(variant)
    definitions["RelativeTime"] = {"anyOf": alternatives}
    branches = []
    for action, reasons in {
        "new_search": ["none"],
        "refine": ["none"],
        "clarify": [
            "ambiguous_time",
            "missing_topic",
            "unsupported_condition",
            "location_not_supported",
        ],
        "reject": ["off_topic", "unsafe"],
    }.items():
        if action == "refine" and not allow_refine:
            continue
        branch = copy.deepcopy(base)
        fields = branch["properties"]
        fields["action"] = {"type": "string", "enum": [action]}
        fields["reason"] = {"type": "string", "enum": reasons}
        if action == "new_search":
            fields["topic"] = {
                "type": "string",
                "minLength": 1,
                "maxLength": 256,
            }
        if relative_only and action in {"new_search", "refine"}:
            fields["time"] = {
                "anyOf": [
                    {"$ref": "#/$defs/RelativeTime"},
                    {"type": "string", "enum": ["clear"]},
                ]
            }
        # Required in generation, so a model cannot drop a change by
        # omitting the field; recorded plans without it still read as keep.
        branch["required"] = sorted({*branch["required"], "extensions"})
        if action in {"clarify", "reject"}:
            fields["topic"] = {"type": "null"}
            for key in ("time", "formats", "extensions"):
                fields[key] = {"type": "string", "enum": ["keep"]}
        branches.append(branch)
    return {"$defs": definitions, "anyOf": branches}


MESSAGES = {
    "degraded": (
        "目前使用人數多，先顯示一般搜尋結果；條件與 AI 摘要暫不套用，"
        "原搜尋條件維持不變。"
    ),
    "plan_unavailable": (
        "這次沒能讀出你的搜尋條件，先以你輸入的原文做一般搜尋；時間、格式等"
        "條件都沒有套用，原本的搜尋條件維持不變。可以換個說法再試一次。"
    ),
    "lunar_time_unapplied": (
        "已保留農曆文字搜尋相關資料；未換算國曆，也未套用日期篩選，"
        "結果不保證符合該農曆期間。若需精確篩選，請補充國曆日期或起訖範圍。"
    ),
    "ambiguous_time": (
        "請提供明確年份或日期範圍，例如「2025 年」或「最近三年」，"
        "或回覆「不限時間」。"
    ),
    "time_unapplied": (
        "未套用時間條件：以下結果不限資料涵蓋時間，也沒有依新舊排序。"
        "需要時可再補充年份或範圍，例如「2024 年」。"
    ),
    "missing_topic": "你想找哪一類資料集？例如河川水質、氣候觀測或土地利用。",
    "unsupported_condition": (
        "這個條件目前不支援。可搜尋主題、資料涵蓋時間，以及檔案格式或"
        "副檔名的任一、全部或排除；不支援更新日、跨條件的「或」、指定單一"
        "檔案的格式組合，或直接解讀檔案內容。"
    ),
    "previous_conditions": (
        "目前保留已套用的搜尋條件。請直接寫出要改成的格式或日期，"
        "例如「改成 CSV」或「西元 2023 年」。"
    ),
    "option_reference": (
        "目前保留已套用的搜尋條件。請直接寫出你要的選項或日期，"
        "例如「西元 2023 年」。"
    ),
    "format_conflict": (
        "同一種格式或副檔名不能同時「要」和「不要」。請確認要保留哪一個；"
        "本輪未更改搜尋條件。"
    ),
    "format_not_stated": (
        "請直接寫出要找或排除的檔案格式；本輪保留已套用的搜尋條件。"
    ),
    "time_not_stated": (
        "請直接寫出要套用的資料涵蓋日期或起訖範圍；本輪保留已套用的搜尋條件。"
    ),
    "time_edit_unapplied": "未套用新的時間條件；沿用已提交的時間設定。",
    "extension_not_stated": (
        "副檔名條件只採用你寫出的副檔名，例如「.abc123」或「副檔名 abc123」。"
        "請直接寫出要找或排除的副檔名；本輪未更改搜尋條件。"
    ),
    "condition_alternatives": (
        "目前無法在同一次搜尋套用跨條件的「或」。"
        "請寫出要查的其中一組條件，或把各組條件分開查詢。"
        "本輪未更改搜尋條件。"
    ),
    "location_not_supported": (
        "這版未啟用座標、附近或距離篩選。可以將地名當作文字搜尋，"
        "但不能保證地理範圍。"
    ),
    "language_unapplied": (
        "未套用語言條件：目前無法依資料集語言篩選，結果可能包含其他語言的資料集。"
    ),
    "place_exclusion_unapplied": (
        "未套用地點排除：目前無法排除特定地點；被排除的地名不會用來搜尋，"
        "但結果仍可能包含該地點的資料。"
    ),
    "preference_unapplied": (
        "未套用偏好條件：「最好有…」這類非必要的偏好不會當成篩選條件，"
        "結果不一定符合，請在資料集頁面確認。"
    ),
    "value_not_answered": (
        "這裡不直接回答數值或比較；以下是可能含有相關數據的資料集。"
    ),
    "result_contents": (
        "這裡不開啟或計算個別結果的檔案內容，例如某一筆的平均值或比較。"
        "可以改說想找哪類數據，例如「各測站的水質監測資料」，"
        "系統會找出可能含有這些數據的資料集；本輪未更改搜尋條件。"
    ),
    "off_topic": (
        "這裡只協助尋找 depositar 的公開資料集，不提供一般問答或程式解題。"
    ),
    "unsafe": "無法處理這個要求。請描述你想尋找的公開資料集。",
}
