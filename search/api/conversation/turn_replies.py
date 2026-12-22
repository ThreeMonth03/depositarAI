"""Define validated conversation turn replies for the API and browser."""

from typing import Literal

from pydantic import Field, PrivateAttr, field_validator, model_validator

from search.catalog.resources import (
    MAX_RESOURCE_NAME_CHARS,
    MAX_URL_CHARS,
)

from ..retrieval.schemas import (
    ResourceLink,
    RetrievalResponse,
    RetrievalText,
    checked_resource_url,
)
from ..shared.schemas import StrictModel
from .condition_edits import ConditionChoice
from .file_edits import MAX_FORMAT_VALUES
from .notice_codes import NoticeDetails, NoticeString
from .planner_models import CatalogTurnPlan, CommittedPlan
from .wire_types import DatasetId, SearchState


class VersionResource(StrictModel):
    name: str = Field(min_length=1, max_length=MAX_RESOURCE_NAME_CHARS)
    date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    url: str = Field(max_length=MAX_URL_CHARS)

    @field_validator("url")
    @classmethod
    def canonical_url(cls, value):
        return checked_resource_url(value, "invalid version resource URL")


class TurnResponse(StrictModel):
    _stage_trace: dict | None = PrivateAttr(default=None)
    # degraded: the planner was absent, so the latest text ran through CPU
    # search alone. New replies commit the literal topic with retrieval_text.
    status: Literal[
        "ok", "rejected", "clarification_required", "unavailable", "degraded"
    ]
    message: NoticeString
    state: SearchState
    search: RetrievalResponse | None = None
    reason: str = "none"
    notice_details: NoticeDetails | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    timing_ms: dict[str, float] = Field(default_factory=dict)
    revision: str
    notices: list[NoticeString] = Field(default_factory=list, max_length=4)
    applied_place_label: str | None = Field(
        default=None, max_length=512, exclude_if=lambda value: value is None
    )
    followup_notice: NoticeString | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    catalog_sources: list[ResourceLink] | None = Field(
        default=None, max_length=8, exclude_if=lambda value: value is None
    )
    catalog_record_id: DatasetId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    version_resource: VersionResource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    comparison_visible_count: int | None = Field(
        default=None, ge=1, le=20, exclude_if=lambda value: value is None
    )
    condition_choices: list[ConditionChoice] = Field(
        default_factory=list,
        max_length=MAX_FORMAT_VALUES,
        exclude_if=lambda v: not v,
    )
    condition_warning: NoticeString | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    retrieval_text: RetrievalText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # The validated plan behind this reply: the one applied to the state,
    # or the model's own reject/clarify decision; null when a rule or
    # failure ended the turn before a plan was used. Only the website trace
    # keeps it.
    plan: CommittedPlan | None = None

    @model_validator(mode="after")
    def search_has_its_plan(self):
        if isinstance(self.plan, CatalogTurnPlan) or self.reason in {
            "catalog_metadata",
            "catalog_reference",
        }:
            if self.search or self.followup_notice or self.notices:
                raise ValueError("catalog replies do not run search")
            if self.reason == "catalog_metadata" and self.status != "ok":
                raise ValueError("catalog metadata reply needs ok status")
            return self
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


# Optional extension to the strict API-to-BFF turn response.
OVERVIEW_PUBLISHER_HEADER = "X-Depositar-Overview-Publishers"

# Private response fields the website removes before replying to the browser.
TRACE_ONLY = {
    "plan": True,
    "catalog_record_id": True,
    "search": {
        "rerank_scores": True,
        "cards": {"__all__": {"organization_id"}},
    },
    "condition_choices": True,
    "retrieval_text": True,
}


class BrowserTurnResponse(TurnResponse):
    """The plan-free turn accepted by private website release probes."""

    search_anyway: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="before")
    @classmethod
    def without_trace_fields(cls, value):
        search = value.get("search") if isinstance(value, dict) else None
        if isinstance(value, dict) and (
            "plan" in value
            or "catalog_record_id" in value
            or "retrieval_text" in value
            or (isinstance(search, dict) and "rerank_scores" in search)
        ):
            raise ValueError("trace-only field in a browser reply")
        return value

    @model_validator(mode="after")
    def search_has_its_plan(self):
        # Replaces the API's rule: the website removed the plan.
        return self
