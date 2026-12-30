"""What the page sends for a turn, and what the private API gets."""

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, ValidationError

from depositarai.api.conversation.wire.agent_settings import Name
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
    ConditionValue,
    RepeatCondition,
    RestoreCondition,
)
from depositarai.api.conversation.wire.types import (
    InterfaceLocale,
    MapArea,
    SearchState,
    TurnRequest,
)
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.policy import SHA256_RE
from depositarai.catalog.query import DEFAULT_TOP_K, MAX_TOP_K
from depositarai.query_text import checked_message
from depositarai.site import SITE

from .session_limits import MAX_QUESTIONS
from .sessions import Session, SessionError, Sessions


class TurnSettings(StrictModel):
    locale: InterfaceLocale | None = None
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_TOP_K)
    timezone: str = Field(default=SITE.timezone, max_length=64)
    version: int = Field(ge=0, le=MAX_QUESTIONS)


class UserTurn(TurnSettings):
    map_area: MapArea | None = None
    query: Annotated[str, AfterValidator(checked_message)]
    search_anyway: str | None = Field(default=None, pattern=SHA256_RE.pattern)
    agent: Name | None = None


class RemoveById(StrictModel):
    op: Literal["remove"]
    id: str = Field(max_length=64)


class UpdateById(StrictModel):
    op: Literal["update"]
    id: str = Field(max_length=64)
    value: ConditionValue


class AddCondition(StrictModel):
    op: Literal["add"]
    value: ConditionValue


class RestoreByVersion(StrictModel):
    op: Literal["restore"]
    version: int = Field(ge=1, le=MAX_QUESTIONS)


class TopicOnly(StrictModel):
    op: Literal["topic_only"]


class UserConditionTurn(TurnSettings):
    edit: Annotated[
        RemoveById
        | UpdateById
        | AddCondition
        | RepeatCondition
        | RestoreByVersion
        | TopicOnly,
        Field(discriminator="op"),
    ]


def user_turn(data: object):
    """Check what the page sent."""
    if not isinstance(data, dict) or "edit" not in data:
        return UserTurn.model_validate(data)
    try:
        return UserConditionTurn.model_validate(data)
    except ValidationError as error:
        invalid_id = any(
            entry["loc"] in {("edit", op, "id") for op in ("remove", "update")}
            for entry in error.errors()
        )
        code = (
            "invalid_condition_id" if invalid_id else "invalid_condition_edit"
        )
        raise SessionError(422, code) from None


def _condition_edit(
    edit: AddCondition | RepeatCondition | RemoveById | UpdateById,
    ids: Mapping[str, str],
):
    if isinstance(edit, (AddCondition, RepeatCondition)):
        return edit.model_dump()
    group = next((kind for kind, key in ids.items() if key == edit.id), None)
    if (
        group is None
        or isinstance(edit, UpdateById)
        and edit.value.group != group
    ):
        raise SessionError(422, "invalid_condition_id")
    if isinstance(edit, RemoveById):
        return {"op": "remove", "group": group}
    return edit.model_dump(exclude={"id"})


def upstream_turn(
    payload: UserTurn | UserConditionTurn,
    session: Session,
    sessions: Sessions,
    context: dict[str, str],
):
    """Add the search so far, for the private API."""
    fields = {
        "state": session.state,
        "locale": payload.locale,
        "context": context,
        "top_k": payload.top_k,
    }
    if isinstance(payload, UserTurn):
        anyway = payload.search_anyway is not None
        return TurnRequest(
            query=payload.query,
            map_area=payload.map_area,
            scope_override=anyway,
            judged=anyway and sessions.was_judged(session, payload),
            agent=payload.agent,
            **session.previous_turn(),
            **fields,
        )
    if isinstance(payload.edit, TopicOnly):
        topic = session.state.topic
        if not topic:
            raise SessionError(422, "invalid_condition_edit")
        saved = session.retrieval_text
        text = RetrievalText(
            query=topic,
            query_zh=saved.query_zh if saved else None,
            query_en=saved.query_en if saved else [],
        )
        # The website resolves the new state just as for a saved search.
        return ConditionEditRequest(
            edit=RestoreCondition(
                op="restore", state=SearchState(topic=topic)
            ),
            retrieval_text=text,
            **fields,
        )
    if isinstance(payload.edit, RestoreByVersion):
        saved = session.saved_search(payload.edit.version)
        return ConditionEditRequest(
            edit=RestoreCondition(op="restore", state=saved.state),
            retrieval_text=saved.retrieval_text,
            count_selection=saved.count_selection,
            **fields,
        )
    edit = _condition_edit(payload.edit, sessions.condition_ids(session))
    try:
        return ConditionEditRequest.model_validate(
            {"edit": edit, **session.previous_search(edit), **fields}
        )
    except ValidationError:
        raise SessionError(422, "invalid_condition_edit") from None
