"""Ask the model that plans turns, translates and writes overviews.

The worker owns the transport and the deadlines.
"""

import hashlib
import json
import time
from collections.abc import Mapping
from typing import Any

from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    OLLAMA_BASE_URL,
    QUESTION_MODEL,
)
from depositarai.transport.http import HTTPRequest, HTTPTransport

MAX_VISIBLE_CHARS = 8192
OPTIONS = {"num_ctx": 16384, "num_predict": 2048, "temperature": 0, "seed": 11}


def model_rows(value: Any):
    if (
        type(value) is not dict
        or type(value.get("models")) is not list
        or len(value["models"]) > 128
    ):
        raise ValueError("probe_inventory_invalid")
    if any(type(row) is not dict for row in value["models"]):
        raise ValueError("probe_inventory_invalid")
    return value["models"]


def resident_model(value: Any, model: str, digest: str):
    rows = [
        row
        for row in model_rows(value)
        if model in (row.get("name"), row.get("model"))
    ]
    if not rows:
        return None
    if len(rows) != 1 or rows[0].get("digest") != digest:
        raise ValueError("probe_resident_identity")
    row = rows[0]
    for field in ("size", "size_vram", "context_length"):
        if type(row.get(field)) is not int or not 0 <= row[field] <= 1024**4:
            raise ValueError("probe_resident_metrics")
    if row["size"] <= 0 or row["context_length"] <= 0:
        raise ValueError("probe_resident_metrics")
    return row


class AnswerModelClient:
    """Generate with a pinned local model
    and the caller's prompt and schema.
    """

    def __init__(
        self,
        transport: HTTPTransport,
        model: str = ANSWER_MODEL,
        digest: str = ANSWER_MODEL_DIGEST,
    ):
        self.transport, self.model = transport, model
        if not getattr(transport, "pinned", True):
            return  # The operator chose this model, so no digest is known.
        response = self.transport.send(
            HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ()),
            timeout=5,
            max_bytes=65536,
        )
        if response.status != 200 or not any(
            m.get("name") == model and m.get("digest") == digest
            for m in json.loads(response.body).get("models", [])
        ):
            raise ValueError("model digest mismatch")

    def generate(
        self,
        prompt: str,
        query: str,
        schema: Mapping[str, Any],
        *,
        think: str | bool = "medium",
        constrain_final: bool = False,
        max_tokens: int = OPTIONS["num_predict"],
    ):
        """Use the same pinned model, bounded
        transport and completion checks.
        """
        options = {**OPTIONS, "num_predict": max_tokens}
        if self.model == QUESTION_MODEL:
            think = False  # We trained it to reply at once.
        body = {
            "model": self.model,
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
            # One space opens GPT-OSS's final channel and starts the JSON
            # grammar at the first token. An empty string allows reasoning.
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
        done = raw.get("done") is True
        complete = (
            done
            and raw.get("done_reason") == "stop"
            and bool(visible.strip())
            and len(visible) <= MAX_VISIBLE_CHARS
        )
        return {
            "status": "ok" if complete else "incomplete",
            "done": done,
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
                    "prompt_eval_cached_count",
                    "eval_count",
                    "total_duration",
                    "load_duration",
                    "prompt_eval_duration",
                    "eval_duration",
                )
            },
        }
