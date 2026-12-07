"""Single bounded operation; model text and exceptions never leave it."""

import json

from search.scope import OllamaScopeClassifier
from search.model_policy import (
    OLLAMA_BASE_URL,
    PLANNER_MODEL,
    PLANNER_MODEL_DIGEST,
)

from search.reranker.contract import (
    DEADLINE_HEADER,
    MAX_RESPONSE_BYTES,
    MODEL_REVISION,
    REQUEST_DEADLINE_S,
    reranker_digests,
    validate_order,
    validate_request,
)
from .shared.model_transport import ModelTransport
from .shared.peers import service_address
from search.serialization import strict_json
from .shared.backend import (
    BackendBusy,
    BackendTimeout,
    CallDeadline,
    LocalBackend,
    current_deadline,
)
from .shared.catalog import sealed_bundle
from search.transport.http import HTTPRequest, UrllibTransport


def run(operation, payload, settings):
    if operation not in LocalBackend.operations:
        raise ValueError("unsupported operation")
    if operation == "rerank":
        if not settings.rerank_enabled:
            raise ValueError("reranker is disabled")
        _, passages = validate_request(payload)
        url = service_address("reranker", 8001) + "/rerank"
        deadline = current_deadline.get() or CallDeadline(REQUEST_DEADLINE_S)
        try:
            response = UrllibTransport(on_connect=deadline.bind_socket).send(
                HTTPRequest(
                    "POST",
                    url,
                    (
                        ("Content-Type", "application/json"),
                        (DEADLINE_HEADER, str(int(deadline.expires * 1000))),
                    ),
                    json.dumps(
                        payload, ensure_ascii=False, allow_nan=False
                    ).encode(),
                ),
                timeout=min(REQUEST_DEADLINE_S, deadline.remaining()),
                max_bytes=MAX_RESPONSE_BYTES,
            )
        except TimeoutError:
            raise BackendTimeout("reranker deadline exceeded") from None
        deadline.remaining()
        value = _rerank_reply(response, url)
        validate_order(value, len(passages))
        digests = reranker_digests(response.headers)
        if digests is not None:
            value["_reranker_digests"] = digests
        return value
    if operation == "scope":
        return {
            "decision": OllamaScopeClassifier(
                transport=ModelTransport("scope", keep_alive=-1)
            ).classify(payload["query"])
        }
    if operation == "retrieve":
        from .retrieval.index import search

        return search(payload, settings)
    if operation == "ready":
        return _ready(settings)
    raise ValueError("unknown worker operation")


def _rerank_reply(response, url):
    if response.url != url:
        raise ValueError("reranker unavailable")
    value = strict_json(response.body)
    if response.status == 200:
        return value
    if response.status == 503 and value == {"error": "busy"}:
        raise BackendBusy("reranker busy")
    if response.status == 504 and value == {"error": "timeout"}:
        raise BackendTimeout("reranker deadline exceeded")
    raise ValueError("reranker unavailable")


def _ready(settings):
    """Check required catalog and models before optional reranker health."""
    from .retrieval.index import search

    bundle = sealed_bundle(settings)
    # Both requests use the same query-only index and catalog authority.
    for conditions in ({}, {"time": {"start": "2025", "end": "2025"}}):
        search(
            {
                "query": "氣候",
                "top_k": 1,
                "conditions": conditions,
                "withdrawn": [],
            },
            settings,
        )
    for role, model_name, model_digest in (
        (
            "scope",
            OllamaScopeClassifier.model,
            OllamaScopeClassifier.model_digest,
        ),
        ("answer", PLANNER_MODEL, PLANNER_MODEL_DIGEST),
    ):
        transport = ModelTransport(role)
        response = transport.send(
            HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ()),
            timeout=3,
            max_bytes=128 * 1024,
        )
        data = strict_json(response.body)
        if response.status != 200 or not any(
            model.get("name") == model_name
            and model.get("digest") == model_digest
            for model in data.get("models", [])
        ):
            raise ValueError("model identity mismatch")
    result = {"ready": True, "documents": len(bundle.documents)}
    if settings.rerank_enabled:
        result["reranker_ready"] = False
        try:
            url = service_address("reranker", 8001) + "/healthz"
            response = UrllibTransport().send(
                HTTPRequest("GET", url, ()),
                timeout=2,
                max_bytes=MAX_RESPONSE_BYTES,
            )
            result["reranker_ready"] = (
                response.status == 200
                and response.url == url
                and strict_json(response.body)
                == {"ready": True, "model_revision": MODEL_REVISION}
            )
        except Exception:
            # Optional ranking may degrade without taking search offline.
            pass
    return result
