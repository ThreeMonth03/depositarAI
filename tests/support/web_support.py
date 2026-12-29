"""Website response doubles and settings without loading HTTP test clients."""

from pathlib import Path

from pydantic import Field, model_validator

from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_plan import TurnPlan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.website_backend.settings import WebSettings

ORIGIN = "http://127.0.0.1:18081"
SETTINGS = WebSettings(
    ORIGIN,
    "http://conversation-api:8000",
    Path("/unused"),
    "a" * 40,
)
EDGE_KEY = "d" * 64
ALICE, BOB = "a" * 64, "b" * 64
NETWORK = "192.0.2.0/24"


def public_headers(
    origin=ORIGIN, *, kind="guest", subject=ALICE, mode="anonymous"
):
    return {
        "Origin": origin,
        "X-Depositar-Subject": subject,
        "X-Depositar-Edge-Key": EDGE_KEY,
        "X-Depositar-Principal-Kind": kind,
        "X-Depositar-Access-Mode": mode,
        "X-Depositar-Turn-Limit": "10",
        "X-Depositar-Window-Seconds": "86400",
        "X-Depositar-Client-Network": NETWORK,
    }


class BrowserTurnResponse(TurnResponse):
    """A reply without the fields that the website keeps to itself."""

    search_anyway: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="before")
    @classmethod
    def without_private_fields(cls, value):
        private = {
            "plan",
            "log_without_question",
            "private",
            "catalog_record_id",
            "retrieval_text",
            "ranking_query",
        }
        if private & value.keys() or "rerank_scores" in (
            value.get("search") or {}
        ):
            raise ValueError("private field in a browser reply")
        return value

    @model_validator(mode="after")
    def search_has_its_plan(self):
        # Replaces the API's rule, because the website removed the plan.
        return self


class FakeUpstream:
    def __init__(self):
        self.calls, self.clients, self.networks = [], [], []
        self.session_keys = []
        self.score_sessions = []
        self.error = None
        self.status = "ok"
        self.reason = "none"
        self.log_without_question = False

    async def eligible(self, _dataset_ids):
        return True

    async def catalog_snapshot(self):
        """Name no catalog, so that no count can be recovered."""

    async def turn(
        self,
        payload,
        client=None,
        network=None,
        session=None,
        *,
        capture_replay=False,
    ):
        self.capture_replay = capture_replay
        self.calls.append(payload)
        self.clients.append(client)
        self.score_sessions.append(session)
        self.session_keys.append(session.key if session else None)
        self.networks.append(network)
        if self.error:
            raise self.error
        if self.status == "degraded":
            return TurnResponse(
                status="degraded",
                message=MESSAGES["degraded"],
                state=SearchState.model_validate(payload["state"]),
                search=plain_search(),
                revision="b" * 40,
                log_without_question=self.log_without_question,
            )
        if self.status != "ok":
            # A reply that commits nothing keeps the request's state.
            return TurnResponse(
                status=self.status,
                message="測試訊息",
                state=SearchState.model_validate(payload["state"]),
                revision="b" * 40,
                reason=self.reason,
                log_without_question=self.log_without_question,
            )
        return TurnResponse(
            status=self.status,
            message="測試訊息",
            state=SearchState(topic="氣候", formats={"include": ["CSV"]}),
            revision="b" * 40,
            reason=self.reason,
            plan=SEARCH_PLAN,
            log_without_question=self.log_without_question,
        )


# The new search that yields the double's fixed state from any prior one.
SEARCH_PLAN = TurnPlan(
    action="new_search",
    topic="氣候",
    time_op="keep",
    time=None,
    formats={
        "include": {"mode": "any", "values": ["CSV"]},
        "exclude": "keep",
    },
    reason="none",
)


def plain_search():
    """Return the unranked, unfiltered search of a degraded reply."""
    return RetrievalResponse(
        request_id="plain-search",
        revision="b" * 40,
        catalog_manifest_sha256="b" * 64,
        status="ok",
        cards=[],
        ranking="opensearch-haystack-rrf",
        rerank_status="not_run",
        candidate_count=0,
        warnings=[],
        timing_ms={"total": 1.0},
        context_used=None,
        parsed_conditions={},
        applied_conditions=None,
        filter_scope="none",
        condition_counts={},
        relevant_count=None,
    )
