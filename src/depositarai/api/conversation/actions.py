"""Plan a search from a message or a change of conditions."""

import asyncio
from collections.abc import Sequence
from typing import ClassVar

from depositarai.api.shared.backend import (
    BackendFailure,
    observe_stage,
)
from depositarai.api.shared.catalog import sealed_bundle
from depositarai.api.shared.stages import Action, record_planning
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.errors import BundleError

from . import catalog_answers
from .commit import (
    PlannedSearch,
    pack_notices,
    turn_notices,
)
from .context import TurnContext
from .flow import Piece
from .notices import ambiguous_place_notice
from .planning import Planned
from .turn.apply import Applied, apply_roles, without_area
from .turn.roles import (
    SEARCH_KINDS,
    narrowed,
)
from .wire.condition_edits import (
    ChoosePlace,
    ConditionEdit,
    ConditionEditRequest,
    InvalidCatalogConditionError,
    RepeatCondition,
    RestoreCondition,
    SetCatalogCondition,
    SetCondition,
)
from .wire.public_replies import MESSAGES
from .wire.turn_plan import TurnPlan, executed_plan
from .wire.turn_replies import TurnResponse
from .wire.types import SearchState, TurnRequest


class ApplyPlan(Piece):
    """Apply roles once and ask for a subject if needed."""

    Input = Planned
    Output: ClassVar[dict[str, type]] = {
        "needs_topic": TurnResponse,
        "committed": PlannedSearch,
    }

    async def run(self, turn: TurnContext[TurnRequest], value: Planned):
        state, mentions = value.judged.read.state, value.judged.read.mentions
        reply = value.plan
        turn.stage = "state_application"
        request, previous = turn.request, turn.request.state
        with observe_stage("Commit"):
            labels = turn.retrieval.facets.metadata or {}
            mentions = narrowed(mentions, reply.roles, labels)
            applied = apply_roles(
                state, mentions, reply.roles, reply.topic, reply.kind
            )
            if applied.needs_topic or reply.kind not in SEARCH_KINDS:
                return "needs_topic", _missing_topic(turn, applied)
            plan = executed_plan(previous, applied.state, reply.kind)
            omitted = [
                mention.field
                if mention.field not in {"all", "other"}
                else "unsupported"
                for mention in applied.named
            ]
            record_planning(
                "Check",
                {"action": plan.action, "fields": _edited_fields(plan)},
            )

        return "committed", PlannedSearch(
            plan,
            previous,
            turn_notices(request.query, previous, mentions, applied),
            omitted,
            latest_first="order" in applied.placed.values(),
            exact_ids=value.judged.exact_ids,
        )


class EditConditions(Piece):
    """Check and apply an edit from the condition row."""

    Input = ConditionEditRequest
    Output: ClassVar[dict[str, type]] = {"edited": PlannedSearch}

    async def run(
        self,
        turn: TurnContext[ConditionEditRequest],
        value: ConditionEditRequest,
    ):
        with observe_stage("Read"):
            record_planning("Read", ["condition_row"])
        with observe_stage("Check"):
            await self._check_catalog_values(turn, value.edit)
        if isinstance(value.edit, RestoreCondition):
            plan = value.plan()
            return "edited", PlannedSearch(
                plan, value.state, notices=_place_notices(value.edit.state)
            )
        exact_ids: Sequence[str] = ()
        if isinstance(value.edit, RepeatCondition):
            turn.shown_ids = value.previous_dataset_ids
            # The ID that the visitor typed can be all that finds a card.
            exact_ids = await catalog_answers.looked_up(
                turn.settings, value.previous_message, turn.shown_ids
            )
        previous = value.state
        state = value.plan().apply(previous)
        choosing = isinstance(value.edit, SetCondition) and isinstance(
            value.edit.value, ChoosePlace
        )
        if state.place != previous.place and not choosing:
            topic = without_area(previous.topic, previous.place)
            state = state.updated({"topic": topic or previous.topic})
        return "edited", PlannedSearch(
            executed_plan(previous, state, "refine"),
            previous,
            notices=_place_notices(state),
            exact_ids=exact_ids,
        )

    async def _check_catalog_values(
        self, turn: TurnContext, edit: ConditionEdit
    ):
        if isinstance(edit, SetCondition) and isinstance(
            edit.value, SetCatalogCondition
        ):
            field, _ = edit.value.group.rsplit("_", 1)
            known = (await self.catalog_values(turn))[field]
            if not known.issuperset(edit.value.values):
                raise InvalidCatalogConditionError(
                    "unknown catalog condition value"
                )

    async def catalog_values(self, turn: TurnContext):
        try:
            bundle = await asyncio.to_thread(sealed_bundle, turn.settings)
        except (BundleError, OSError):
            raise BackendFailure("condition catalog unavailable") from None
        return bundle.condition_values


def _place_notices(state: SearchState):
    return [
        ambiguous_place_notice(
            name,
            [area.partition(":")[2] for area in choice.areas],
            offered=True,
        )
        for name, choice in state.place_choices.items()
    ]


def _missing_topic(turn: TurnContext, applied: Applied):
    """Ask for a subject and name the conditions that wait for one."""
    record_planning("Check", {"action": Action.CLARIFY, "fields": []})
    return turn.response(
        "clarification_required",
        MESSAGES["missing_topic"],
        reason="missing_topic",
        notices=pack_notices(applied.notices),
    )


def _edited_fields(plan: TurnPlan):
    return [
        field
        for field, edited in (
            ("time", plan.time_op != "keep"),
            ("formats", plan.formats != "keep"),
            ("extensions", plan.extensions != "keep"),
            ("place", plan.place),
            *((field, getattr(plan, field)) for field in CATALOG_FIELDS),
        )
        if edited
    ]
