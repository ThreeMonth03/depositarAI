"""Set the subject and the filters."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from typing import ClassVar

from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.api.shared.backend import (
    BackendFailure,
    observe_stage,
)
from depositarai.api.shared.catalog import sealed_bundle
from depositarai.api.shared.stages import Action, record_planning
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.errors import BundleError

from . import references
from .commit import (
    PlannedSearch,
    dropped_signs,
    pack_notices,
    turn_notices,
    without_unread_clauses,
)
from .context import TurnContext
from .execute.ranking_text import message_words
from .flow import MessagePiece
from .notices import omitted_notice, place_notices
from .planning import PlannerDecision
from .turn.apply import (
    Applied,
    apply_roles,
)
from .turn.mention_parts import Mention
from .turn.roles import SEARCH_KINDS
from .turn.subjects import without_area, without_open_names
from .turn.topic_text import (
    leaves_out,
    may_name_subject,
    own_words,
    refuses,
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


class LiteralTopic(MessagePiece[TurnRequest, TurnRequest]):
    """Take the words of the visitor as the subject, without old filters."""

    Input = TurnRequest
    Output: ClassVar[dict[str, type]] = {"committed": PlannedSearch}

    async def run(self, turn: TurnContext[TurnRequest], value: TurnRequest):
        turn.use_message(value)
        state = SearchState(topic=value.query)
        if value.map_area:
            state = state.with_place(value.map_area, source="map")
        plan = executed_plan(value.state, state, "new_search")
        ids = await references.named(turn.settings, value.query)
        return "committed", PlannedSearch(plan, value.state, exact_ids=ids)


class ApplyPlan(MessagePiece[PlannerDecision, TurnRequest]):
    """Turn the plan into the next search."""

    Input = PlannerDecision
    usual = "committed"
    Output: ClassVar[dict[str, type]] = {
        "committed": PlannedSearch,
        "needs_topic": TurnResponse,
    }

    async def run(
        self, turn: TurnContext[TurnRequest], value: PlannerDecision
    ):
        turn.stage = "state_application"
        with observe_stage("Check"):
            result = apply_plan(turn.request, value)
            if isinstance(result, Applied):
                return "needs_topic", _missing_topic(turn, result)
            plan = result.plan
            record_planning(
                "Check",
                {"action": plan.action, "fields": _edited_fields(plan)},
            )
        return "committed", result


def apply_plan(
    request: TurnRequest,
    value: PlannerDecision,
) -> Applied | PlannedSearch:
    """Apply the decision or return pending conditions for clarification."""
    state, mentions = (
        value.judged.read.state,
        value.judged.read.condition_mentions,
    )
    reply = value.plan
    previous = request.state
    applied = apply_roles(
        state, mentions, reply.roles, reply.topic, reply.kind, reply.limits
    )
    if applied.needs_topic or reply.kind not in SEARCH_KINDS:
        return applied
    if reply.left_out:
        notices = *applied.notices, omitted_notice([reply.left_out])
        applied = replace(applied, notices=notices)
    plan = executed_plan(previous, applied.state, reply.kind)
    omitted = [
        mention.field
        if mention.field not in {"all", "other"}
        else "unsupported"
        for mention in applied.named
    ]
    return PlannedSearch(
        plan,
        previous,
        turn_notices(request.query, previous, mentions, applied),
        omitted,
        latest_first="order" in applied.placed.values(),
        exact_ids=value.judged.exact_ids,
        message_words=_first_words(request, value, mentions, applied)
        if reply.kind == "new_search"
        else _later_words(request, value, applied),
        reference=bool(value.judged.read.reference_ids),
    )


def _first_words(
    request: TurnRequest,
    value: PlannerDecision,
    mentions: Sequence[Mention],
    applied: Applied,
):
    """Return the words of the message that a new search looks for, too.

    The planner can keep the thing asked for and lose the project, the event
    or the study that tells it from similar data. So the message is searched
    for after its topic, without its conditions.
    """
    query, roles = request.query, value.plan.roles
    # A search for the message would find what it refuses. The words of a
    # link or an ID say nothing about the data, and neither do those that keep
    # a filter, as in "find checklists, same kind of file".
    refused = refuses(query) or dropped_signs(query, mentions)
    if refused or value.judged.exact_ids or applied.keeps_filter:
        return ""
    keep = {key for key, role in roles.items() if role == "topic"}
    words = without_unread_clauses(own_words(query, mentions, keep=keep))
    return words if leaves_out(applied.state.topic, words) else ""


def _later_words(
    request: TurnRequest, value: PlannerDecision, applied: Applied
):
    """Keep the words of the search in force if a message only filters it."""
    query, read = request.query, value.judged.read
    # "Not those ones" can refuse one of the words. "No PDF" refuses a filter.
    ends_filter = {"exclude", "remove"} & {*value.plan.roles.values()}
    says_more = (refuses(query) and not ends_filter) or may_name_subject(
        query, read.condition_mentions
    )
    if (says_more and not read.edits_only) or value.plan.base:
        return ""
    return _kept_words(request.state, applied.state, request.previous_search)


def _kept_words(
    before: SearchState, after: SearchState, saved: RetrievalText | None
):
    """Keep them unless the topic or the place changes. They can name both."""
    same_place = before.place in (None, after.place)
    if before.topic != after.topic or not same_place:
        return ""
    return message_words(before, saved)


class EditConditions(MessagePiece[ConditionEditRequest, ConditionEditRequest]):
    """Check and apply the changed filter."""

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
                plan,
                value.state,
                notices=place_notices(value.edit.state),
                message_words=message_words(
                    value.edit.state, value.retrieval_text
                ),
                count_selection=value.count_selection,
            )
        exact_ids: Sequence[str] = ()
        if isinstance(value.edit, RepeatCondition):
            turn.shown_ids = value.shown_ids
            if not value.count_selection:
                # The typed ID can be all that finds a card.
                exact_ids = await references.looked_up(
                    turn.settings, value.previous_message, turn.shown_ids
                )
        previous = value.state
        state = value.plan().apply(previous)
        choosing = isinstance(value.edit, SetCondition) and isinstance(
            value.edit.value, ChoosePlace
        )
        if turn.settings.literal_search:
            # A place chosen on the map is independent of the typed words.
            state = state.updated({"topic": previous.topic})
        elif choosing:
            state = without_open_names(state)
        elif state.place != previous.place:
            topic = without_area(previous.topic, previous.place)
            state = state.updated({"topic": topic or previous.topic})
        return "edited", PlannedSearch(
            executed_plan(previous, state, "refine"),
            previous,
            notices=place_notices(state),
            exact_ids=exact_ids,
            message_words=_kept_words(
                value.state, state, value.retrieval_text
            ),
            count_selection=value.count_selection,
        )

    async def _check_catalog_values(
        self, turn: TurnContext[ConditionEditRequest], edit: ConditionEdit
    ):
        if isinstance(edit, SetCondition) and isinstance(
            edit.value, SetCatalogCondition
        ):
            field, side = edit.value.group.rsplit("_", 1)
            known = (await self.catalog_values(turn))[field]
            # The panel sends the whole list again. A refresh of the catalog
            # can have removed a label that is in force.
            in_force = getattr(turn.request.state, field)
            added = {*edit.value.values}.difference(
                getattr(in_force, side, ())
            )
            if not known.issuperset(added):
                raise InvalidCatalogConditionError(
                    "unknown catalog condition value"
                )

    async def catalog_values(self, turn: TurnContext):
        try:
            bundle = await asyncio.to_thread(sealed_bundle, turn.settings)
        except (BundleError, OSError):
            raise BackendFailure("condition catalog unavailable") from None
        return bundle.condition_values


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
