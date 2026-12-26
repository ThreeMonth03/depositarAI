"""Print the limits of a website and its entrance, as they use them."""

import json
import re

from depositarai.http_server import request_audit
from depositarai.limits import LIMITS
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
    """Ask a question that is too long, and then as many as the site takes."""
    origin = {"Origin": ORIGIN}
    limit = LIMITS["questionCharacters"]
    with ASGITestClient(create_app(SETTINGS, FakeUpstream())) as client:
        session = client.post("/api/session", json={}, headers=origin).json()
        policy = client.get("/trace-policy.json").json()

        def ask(characters, version):
            return client.post(
                "/api/turn",
                json={"query": "水" * characters, "version": version},
                headers={
                    **origin,
                    "Authorization": "Bearer " + session["token"],
                    "X-Search-Turn": f"{version}:{characters:032x}",
                },
            ).status_code

        assert ask(limit + 1, 0) == 422
        questions = 0
        while ask(limit, questions) == 200:
            questions += 1
        # The page shows this code as "you've reached the limit".
        assert ask(limit, questions) == 410
        assert questions == session["max_turns"]
    return {
        "searchMinutes": round(session["expires_in"] / 60),
        "searchQuestions": questions,
        "questionCharacters": limit,
        "sharedRecordDays": policy["retention_days"],
    }


if __name__ == "__main__":
    lua = render_identity_policy(EntryQuotas(), ORIGIN, [])
    lifetime = re.search(r'guest_lifetime_seconds\\":(\d+)', lua)
    print(
        json.dumps(
            {
                **replies(),
                "searchExtensions": session_limits.MAX_EXTENSIONS,
                "searchWarningSeconds": session_limits.WARNING_SECONDS,
                "replyMinutes": session_limits.SNAPSHOT_TTL_SECONDS / 60,
                "passHours": int(lifetime[1]) / 3600,
                "sharingHours": sessions.TRACE_VISITOR_WINDOW / 3600,
                "sharedRecords": TraceLimits().max_sessions,
                "sourceKeyHours": request_audit._KEY_LIFETIME_SECONDS / 3600,
            }
        )
    )
