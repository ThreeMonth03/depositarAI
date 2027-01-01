"""Say whether a message is a search for public data.

A model of its own says so. On a site without one, the answer model does.
"""

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import Field, model_validator

from depositarai.api.shared.backend import observe_stage
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.query import MAX_QUERY_CHARS

from . import cues
from .wire.types import TurnRequest

# Both checks of a message wait so long for a model. At night, the answer model
# can need 26 s to come back: 15 for a question of find_facts.py, 11 to load.
# The checks must still be waiting then.
CHECK_TIMEOUT_S = 30
# The classifier learns how a question about data is handled: it becomes a
# search for datasets that may hold the answer.
VALUE_FRAME = "找可能含有所需數據的公開資料集，不直接回答："
LOOKUP_FRAME = "查找公開資料目錄中的資料："

Decision = Literal["search", "unsafe", "out_of_scope"]
# What the words of the answer model mean where it decides alone.
DECISIONS: dict[str, Decision] = {
    "data": "search",
    "nothing": "out_of_scope",
    "forbidden": "unsafe",
    "this_site": "out_of_scope",
}


class Verdict(StrictModel):
    decision: Decision
    # Catalog records that the message names by key.
    exact_ids: list[str] = Field(default_factory=list)
    # The wording settles a refusal, so no other model can overrule it.
    final: bool = False

    @model_validator(mode="after")
    def only_a_search_names_records(self):
        if self.exact_ids and self.decision != "search":
            raise ValueError("a refused message names no record")
        return self


def framed_text(query: str, topic: str = ""):
    """Frame a message for the classifier without shortening it.

    The topic in force tells what a follow-up refines. A long message
    leaves room for only the start of it.
    """
    prefix = VALUE_FRAME if cues.is_value_question(query) else ""
    if cues.titled_lookup(query):
        prefix += LOOKUP_FRAME
    if topic:
        prefix += f"找資料集：{topic}；本輪搜尋條件："
    return prefix[: max(0, MAX_QUERY_CHARS - len(query))] + query


async def classify(
    request: TurnRequest,
    call: Callable[[str, dict[str, Any], float], Awaitable[Any]],
) -> Verdict:
    """Return the classifier's verdict, corrected for closed requests.

    :raises ValueError: when the classifier's reply has another shape.
    """
    query, state = request.query, request.state
    payload = {
        "query": framed_text(query, state.topic),
        "literal_query": query,
        "initial_turn": not state.has_search,
    }
    with observe_stage("Check"):
        verdict = Verdict.model_validate(
            await call("scope", payload, CHECK_TIMEOUT_S)
        )
    return corrected(request, verdict)


def corrected(request: TurnRequest, verdict: Verdict) -> Verdict:
    """Change a verdict where the words of the message settle it."""
    query, state = request.query, request.state
    unsafe = verdict.decision == "unsafe"
    if state.topic and cues.requests_code(query):
        return Verdict(
            decision="unsafe" if unsafe else "out_of_scope", final=True
        )
    if unsafe:
        return verdict
    if verdict.decision == "out_of_scope" and (
        request.scope_override
        or cues.titled_lookup(query)
        or (not state.has_search and cues.catalog_use_subject(query))
    ):
        return Verdict(decision="search")
    return verdict
