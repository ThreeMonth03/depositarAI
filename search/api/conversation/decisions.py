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
