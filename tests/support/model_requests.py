"""Script model replies and record the requests sent by the backend."""

import json
import os
from unittest.mock import patch

from depositarai.api.conversation import conversation_backend
from depositarai.api.shared import model_transport
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.transport.http import HTTPRequest, HTTPResponse

ADDRESS = "http://127.0.0.1:11434"

EXPECTED_MODEL = "gpt-oss:20b"
OPTIONS = {"num_ctx": 16384, "num_predict": 2048, "temperature": 0, "seed": 11}


class OurModel:
    """Give one reply, and keep the requests as they leave the process."""

    def __init__(self, reply, done_reason="stop", thinking=""):
        self.requests = []
        self.models = [{"name": ANSWER_MODEL, "digest": ANSWER_MODEL_DIGEST}]
        self.value = {
            "message": {"content": reply, "thinking": thinking},
            "done": True,
            "done_reason": done_reason,
        }

    def send(self, request: HTTPRequest, *, timeout: float, max_bytes: int):
        assert timeout > 0
        if request.method == "GET":
            assert request.url.endswith("/api/tags")
            assert request.body is None
            value = {"models": self.models}
        else:
            assert request.method == "POST"
            self.requests.append((request.url, request.body))
            if request.url.endswith("/chat/completions"):
                choice = {
                    "finish_reason": self.value["done_reason"],
                    "message": self.value["message"],
                }
                value = {"choices": [choice]}
            else:
                assert request.url.endswith("/api/chat")
                value = self.value
        body = json.dumps(value).encode()
        if len(body) > max_bytes:
            raise OSError("response exceeds cap")
        return HTTPResponse(200, (), body, request.url)


def dispatch(operation, payload, model):
    with (
        patch.dict(os.environ, SEARCH_API_ANSWER_ADDRESS=ADDRESS),
        patch.object(model_transport, "UrllibTransport", return_value=model),
    ):
        return conversation_backend.ConversationBackend().dispatch(
            operation, payload
        )


def request_body(prompt, payload, schema, *ending, max_tokens=2048):
    body = {
        "model": EXPECTED_MODEL,
        "messages": [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False),
            },
            *ending,
        ],
        "stream": False,
        "think": "low",
        "format": schema,
        "options": {**OPTIONS, "num_predict": max_tokens},
        "keep_alive": -1,
    }
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return text.encode()


PLAN_TEXT = '{"topic":"氣候","kind":"new_search","roles":{}}'
REPLIES = {
    "used": ("stop", PLAN_TEXT, ""),
    "complete_at_limit": ("length", PLAN_TEXT, ""),
    "cut_at_limit": ("length", PLAN_TEXT[:-1], ""),
    "thinking_only": ("stop", " \n", "PRIVATE"),
    "empty": ("stop", "", ""),
    "wrapped": ("stop", f"```json\n{PLAN_TEXT}\n```", ""),
    "invalid_json": ("stop", "PRIVATE", ""),
    "outside_schema": ("stop", '{"topic":"PRIVATE"}', ""),
}
