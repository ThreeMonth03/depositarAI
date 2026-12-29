"""Share sample identifiers and read the event stream."""

import json

from depositarai.http_server.app_events import (
    InteractionEvent,
)

QUESTION = "  氣候資料  fixture@example.test  "
SESSION_ID = "a" * 64
REQUEST_ID = "b" * 32
EVENT = InteractionEvent(REQUEST_ID, SESSION_ID, 1, "helpful", None, None)


def records(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines()]
