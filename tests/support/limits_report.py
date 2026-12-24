"""Print the limits of a website and its entrance, as they use them."""

import json
import re

from depositarai.http_server import abuse
from depositarai.operations.deployment.public_entry.identity import (
    render_identity_policy,
)
from depositarai.operations.deployment.public_entry.policy import EntryQuotas
from depositarai.trace.limits import TraceLimits
from depositarai.website_backend import session_limits, sessions
from depositarai.website_backend.app import create_app
from tests.support.asgi_client import ASGITestClient
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream


def replies():
    """Open a search, and ask one question that is as long as it may be."""
    origin = {"Origin": ORIGIN}
    with ASGITestClient(create_app(SETTINGS, FakeUpstream())) as client:
        session = client.post("/api/session", json={}, headers=origin).json()
        policy = client.get("/trace-policy.json").json()
        longest = 0
        for characters in (99, 100, 101):
            reply = client.post(
                "/api/turn",
                json={"query": "水" * characters, "version": 0},
                headers={
                    **origin,
                    "Authorization": "Bearer " + session["token"],
                    "X-Search-Turn": f"0:{characters:032x}",
                },
            )
            longest = characters if reply.status_code != 422 else longest
    return {
        "searchMinutes": round(session["expires_in"] / 60),
        "searchQuestions": session["max_turns"],
        "questionCharacters": longest,
        "sharedRecordDays": policy["retention_days"],
    }


if __name__ == "__main__":
    lua = render_identity_policy(EntryQuotas(), ORIGIN, [])
    lifetime = re.search(r'guest_lifetime_seconds\\":(\d+)', lua)
    print(
        json.dumps(
            {
                **replies(),
                "replyMinutes": session_limits.SNAPSHOT_TTL_SECONDS / 60,
                "passHours": int(lifetime[1]) / 3600,
                "sharingHours": sessions.TRACE_VISITOR_WINDOW / 3600,
                "sharedRecords": TraceLimits().max_sessions,
                "sourceKeyHours": abuse._KEY_LIFETIME_SECONDS / 3600,
            }
        )
    )
