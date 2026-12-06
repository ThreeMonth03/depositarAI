"""Website response doubles and settings without loading HTTP test clients."""

from pathlib import Path

from search.api.conversation.contract import (
    SearchState,
    TurnPlan,
    TurnResponse,
)
from search.web.upstream import WebSettings


ORIGIN = "http://127.0.0.1:18081"
SETTINGS = WebSettings(
    ORIGIN,
    "http://conversation-api:8000",
    Path("/unused"),
    "a" * 40,
)


class FakeUpstream:
    def __init__(self):
        self.calls, self.clients, self.networks = [], [], []
        self.error = None
        self.status = "ok"
        self.reason = "none"

    async def turn(self, payload, client=None, network=None):
        self.calls.append(payload)
        self.clients.append(client)
        self.networks.append(network)
        if self.error:
            raise self.error
        if self.status != "ok":
            # A reply that commits nothing keeps the request's state.
            return TurnResponse(
                status=self.status,
                message="測試訊息",
                state=SearchState.model_validate(payload["state"]),
                revision="b" * 40,
                reason=self.reason,
            )
        return TurnResponse(
            status=self.status,
            message="測試訊息",
            state=SearchState(topic="氣候", formats={"include": ["CSV"]}),
            revision="b" * 40,
            reason=self.reason,
            plan=SEARCH_PLAN,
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
