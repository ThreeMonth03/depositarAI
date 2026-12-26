"""Ask the model that plans turns, translates and writes overviews.

The worker owns the transport and the deadlines.
"""

import hashlib
import json
import time
from collections.abc import Mapping
from typing import Any

from depositarai.model_policy import (
    OLLAMA_BASE_URL,
    PLANNER_MODEL,
    PLANNER_MODEL_DIGEST,
)
from depositarai.transport.http import HTTPRequest, HTTPTransport

MAX_VISIBLE_CHARS = 8192
OPTIONS = {"num_ctx": 16384, "num_predict": 2048, "temperature": 0, "seed": 11}


class AnswerModelClient:
    """Generate with a pinned local model
    and the caller's prompt and schema.
    """

    def __init__(self, transport: HTTPTransport):
        self.transport = transport
        if not getattr(transport, "pinned", True):
            return  # The operator chose this model, so no digest is known.
        response = self.transport.send(
            HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ()),
            timeout=5,
            max_bytes=65536,
        )
        if response.status != 200 or not any(
            m.get("name") == PLANNER_MODEL
            and m.get("digest") == PLANNER_MODEL_DIGEST
            for m in json.loads(response.body).get("models", [])
        ):
            raise ValueError("model digest mismatch")

    def generate(
        self,
        prompt: str,
        query: str,
        schema: Mapping[str, Any],
        *,
        think: str = "medium",
        constrain_final: bool = False,
        max_tokens: int = OPTIONS["num_predict"],
    ):
        """Use the same pinned model, bounded
        transport and completion checks.
        """
        options = {**OPTIONS, "num_predict": max_tokens}
        body = {
            "model": PLANNER_MODEL,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": query},
            ],
            "stream": False,
            "think": think,
            "format": schema,
            "options": options,
            "keep_alive": "10m",
        }
        if constrain_final:
            # A whitespace-only assistant prefill opens GPT-OSS's final
            # channel without consuming any of the JSON grammar. The model
            # then answers at once: faster, but without any reasoning.
            body["messages"].append({"role": "assistant", "content": " "})
        tick = time.perf_counter()
        response = self.transport.send(
            HTTPRequest(
                "POST",
                OLLAMA_BASE_URL + "/api/chat",
                (("Content-Type", "application/json"),),
                json.dumps(body, ensure_ascii=False).encode(),
            ),
            timeout=90,
            max_bytes=128 * 1024,
        )
        if response.status != 200:
            raise ValueError("model HTTP failure")
        raw = json.loads(response.body)
        message = raw.get("message", {})
        visible = message.get("content") or ""
        thinking = message.get("thinking")
        complete = (
            raw.get("done") is True
            and raw.get("done_reason") == "stop"
            and bool(visible.strip())
            and len(visible) <= MAX_VISIBLE_CHARS
        )
        return {
            "status": "ok" if complete else "incomplete",
            "visible_output": visible[:MAX_VISIBLE_CHARS],
            "visible_characters": len(visible),
            "thinking_characters": len(thinking)
            if isinstance(thinking, str)
            else None,
            "model_http_ms": (time.perf_counter() - tick) * 1000,
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "options": options,
            "think": think,
            **{
                key: raw.get(key)
                for key in (
                    "done_reason",
                    "prompt_eval_count",
                    "eval_count",
                    "total_duration",
                    "load_duration",
                    "prompt_eval_duration",
                    "eval_duration",
                )
            },
        }
