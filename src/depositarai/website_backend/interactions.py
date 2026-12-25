"""Validate browser feedback against targets issued with search replies."""

import json
from collections.abc import Mapping
from hmac import compare_digest, digest
from typing import Annotated, Any, Literal

from pydantic import Field

from depositarai.api.shared.schemas import Feedback, StrictModel
from depositarai.catalog.query import MAX_TOP_K
from depositarai.http_server.app_events import AppEventSink, InteractionEvent
from depositarai.website_backend.session_limits import MAX_QUESTIONS
from depositarai.website_backend.sessions import SessionError

from .sessions import Session, Sessions


class Interaction(StrictModel):
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    proof: str = Field(pattern=r"^[0-9a-f]{32}$")


class AnswerFeedback(Interaction):
    action: Literal["helpful", "not_helpful"]


class CardInteraction(Interaction):
    action: Literal["result_click", "not_relevant"]
    dataset_id: str = Field(min_length=1, max_length=256)
    rank: int = Field(ge=1, le=MAX_TOP_K)


BrowserInteraction = Annotated[
    AnswerFeedback | CardInteraction, Field(discriminator="action")
]


def _proof(
    session: Session,
    version: int,
    rank: int | None = None,
    dataset_id: str | None = None,
):
    # The random server-owned client ID stays private. Include a purpose
    # and bind the signature to the committed answer or exact ranked card.
    message = json.dumps(
        ["result-interaction-v1", version, rank, dataset_id],
        separators=(",", ":"),
    ).encode("ascii")
    return digest(session.client.encode("ascii"), message, "sha256").hex()[:32]


def interaction_proofs(session: Session, result: Mapping[str, Any]):
    version = session.version
    cards = (result.get("search") or {}).get("cards", [])
    # An older replay snapshot can lack today's card fields.
    if not all(
        isinstance(card, dict)
        and isinstance(card.get("dataset_id"), str)
        and 1 <= len(card["dataset_id"]) <= 256
        for card in cards
    ):
        return None
    return {
        "answer": _proof(session, version),
        "cards": [
            _proof(session, version, rank, card["dataset_id"])
            for rank, card in enumerate(cards, 1)
        ],
    }


async def record_interaction(
    sink: AppEventSink | None,
    store: Sessions,
    token: str,
    owner: str | None,
    payload: BrowserInteraction,
    request_id: str,
):
    session = await store.read(token, owner)
    dataset_id, rank = (
        (payload.dataset_id, payload.rank)
        if isinstance(payload, CardInteraction)
        else (None, None)
    )
    if payload.version > session.version or not compare_digest(
        payload.proof, _proof(session, payload.version, rank, dataset_id)
    ):
        raise SessionError(422, "invalid_request")
    if sink is None:
        return
    previous = None
    if payload.action != "result_click":
        previous = await store.save_feedback(
            token, session, Feedback(payload.version, rank, payload.action)
        )
        if previous == payload.action:
            return
    sink.submit(
        InteractionEvent(
            request_id,
            store.event_session_id(session),
            payload.version,
            payload.action,
            dataset_id,
            rank,
            previous,
        )
    )
