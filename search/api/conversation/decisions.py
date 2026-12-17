"""Ground the planner's per-field changes in the current search turn."""

from copy import deepcopy
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ..shared.schemas import StrictModel
from ..shared.dates import Interval


class ConditionDecision(StrictModel):
    operation: Literal["set", "keep", "relax", "clear"]
    source: Literal["turn", "previous"]
    text: str = Field(min_length=1, max_length=256)


STATE_FIELD_IDS = {
    "subject": ("topic",),
    "time": ("time", "unapplied_time"),
    "format": ("formats", "extensions"),
    "place": ("place", "place_anchor"),
}


class PlaceDecision(ConditionDecision):
    role: Literal["area", "preference", "anchor"] = "area"
    reference: Literal["named", "previous", "record", "unresolved"] = "named"
    position: int | None = Field(default=None, ge=1, le=20)

    @model_validator(mode="after")
    def record_source(self):
        if (self.reference == "record") != (self.position is not None):
            raise ValueError("record place needs a shown position")
        return self


class ConditionDecisions(StrictModel):
    subject: ConditionDecision | None = None
    time: ConditionDecision | None = None
    format: ConditionDecision | None = None
    place: PlaceDecision | None = None
    unsupported: list[Annotated[str, Field(min_length=1, max_length=128)]] = (
        Field(default_factory=list, max_length=3)
    )

    @classmethod
    def read(cls, value):
        """Keep well-formed siblings of a malformed field."""
        if not isinstance(value, dict):
            return cls()
        fields = {}
        for name in STATE_FIELD_IDS:
            kind = PlaceDecision if name == "place" else ConditionDecision
            try:
                fields[name] = kind.model_validate(value.get(name))
            except ValueError:
                pass
        unsupported = value.get("unsupported")
        if isinstance(unsupported, list):
            fields["unsupported"] = [
                text
                for text in unsupported[:3]
                if isinstance(text, str) and 0 < len(text) <= 128
            ]
        return cls(**fields)


class PlaceAnchor(StrictModel):
    key: str = Field(
        max_length=128, pattern=r"^(?:near|county|prefer|radius|region):[^:]+$"
    )
    source: Literal["turn", "committed_area", "record"]
    confidence: Literal["verified"] = "verified"


# The planner can receive both anchors for each of twenty shown records.
MAX_SHOWN_TITLE_CHARS = 128


class ShownPlace(StrictModel):
    position: int = Field(ge=1, le=20)
    title: str = Field(min_length=1, max_length=MAX_SHOWN_TITLE_CHARS)
    key: str = Field(min_length=1, max_length=128)


class ShownPeriod(StrictModel):
    position: int = Field(ge=1, le=20)
    title: str = Field(min_length=1, max_length=MAX_SHOWN_TITLE_CHARS)
    period: Interval


class PeriodSide(StrictModel):
    position: int = Field(ge=1, le=20, description="Position in shown_periods")
    offset: Literal[-1, 0, 1] = Field(
        description="Previous available issue, same issue, or next issue"
    )


class PeriodSelection(StrictModel):
    text: str = Field(min_length=1, max_length=256)
    sides: list[PeriodSide] = Field(min_length=1, max_length=2)


def decision_schema_definitions(definitions, state_fields):
    """Require an object and evidence for each field during generation."""
    branches = {}
    for action, name in (
        ("new_search", "NewSearchConditionDecisions"),
        ("refine", "ConditionDecisions"),
    ):
        branch = deepcopy(definitions["ConditionDecisions"])
        branch["required"] = list(STATE_FIELD_IDS)
        for field, ids in STATE_FIELD_IDS.items():
            kind = "PlaceDecision" if field == "place" else "ConditionDecision"
            turn = deepcopy(definitions[kind])
            turn["properties"]["source"] = {"enum": ["turn"]}
            if field == "subject":
                operations = (
                    ["set"] if action == "new_search" else ["keep", "set"]
                )
                turn["properties"]["operation"] = {"enum": operations}
            variants = [turn]
            if action == "new_search" and field == "subject":
                variants.append({"type": "null"})
            available = [
                field_id for field_id in ids if field_id in state_fields
            ]
            if action == "refine" and available:
                previous = deepcopy(definitions[kind])
                previous["properties"].update(
                    source={"enum": ["previous"]},
                    operation={"enum": ["keep"]},
                    text={"enum": available},
                )
                variants.append(previous)
            branch["properties"][field] = {"anyOf": variants}
        branches[name] = branch
    return branches


def check_decision(decision, field, sources, state, *, independent):
    if decision is None:
        return None
    if decision.source == "turn":
        if decision.text.strip() and any(
            decision.text in query for query in sources
        ):
            return decision
        return None
    if (
        not independent
        and decision.operation == "keep"
        and decision.text in STATE_FIELD_IDS[field]
        and getattr(state, decision.text)
    ):
        return decision
    return None


_OPERATION_VERBS = {
    "topic": ("new", "refine", "keep"),
    "time": ("set", "add", "clear", "negate", "keep"),
    "time_start": ("set", "clear", "negate", "keep"),
    "time_end": ("set", "clear", "negate", "keep"),
    "formats": ("clear", "keep"),
    "extensions": ("clear", "keep"),
    "formats_include": ("add", "remove", "replace", "clear", "keep"),
    "extensions_include": ("add", "remove", "replace", "clear", "keep"),
    "formats_exclude": ("add", "withdraw", "replace", "clear", "keep"),
    "extensions_exclude": ("add", "withdraw", "replace", "clear", "keep"),
    "formats_mode": ("set_mode", "keep"),
    "extensions_mode": ("set_mode", "keep"),
    "place": ("set", "add", "subtract", "clear", "keep"),
    "passage": ("topic", "title", "narrative", "unresolved"),
}
MAX_OPERATIONS = 16


class ConditionOperation(StrictModel):
    target: str
    verb: str
    quote: str = Field(min_length=1, max_length=512)
    occurrence: int = Field(ge=1, le=512)
    operand: str = Field(min_length=1, max_length=512)
    role: Literal["area", "preference", "anchor"] = "area"
    reference: Literal["named", "previous", "shown"] = "named"

    @model_validator(mode="after")
    def check_target(self):
        if self.verb not in _OPERATION_VERBS.get(self.target, ()):
            raise ValueError("operation does not match its target")
        if not self.quote.strip() or not self.operand.strip():
            raise ValueError("operation needs nonempty source text")
        if self.target == "topic" and not any(
            c.isalnum() for c in self.operand
        ):
            raise ValueError("subject evidence needs a searchable term")
        return self


def operation_list_schema():
    """Describe the typed operations within the existing search proposal."""
    base = ConditionOperation.model_json_schema()
    variants = []
    targets = {}
    for target, verbs in _OPERATION_VERBS.items():
        targets.setdefault(verbs, []).append(target)
    for verbs, fields in targets.items():
        variant = deepcopy(base)
        props = variant["properties"]
        props["target"] = {"type": "string", "enum": fields}
        props["verb"] = {"type": "string", "enum": list(verbs)}
        if fields != ["place"]:
            del props["role"]
            del props["reference"]
        variants.append(variant)
    return {
        "type": "array",
        "maxItems": MAX_OPERATIONS,
        "items": {"anyOf": variants},
        "description": (
            "Account for every subject and condition in the latest query. "
            "In source order give each operation or passage disposition. "
            "Copy the shortest quote binding the operation to its operand; "
            "occurrence is one-based in the latest query. Copy the exact "
            "operand within that quote: subject or focus, date or pair, "
            "members of one list, field selector, or mode. Use passage "
            "unresolved for an unclear operation, and topic, title or "
            "narrative for literal mentions that aren't filters. "
            "Dotted suffixes use extensions, catalog formats use formats. "
            "Withdraw removes an exclusion only. Keep on a topic switch "
            "copies only the named committed field or subfield. Omit topic "
            "for a search with only conditions. Refine adds a literal "
            "focus to the committed topic. Place role distinguishes a "
            "filter, a ranking preference, and an anchor. For a previous or "
            "shown reference copy the identifying words, rank or title."
        ),
    }
