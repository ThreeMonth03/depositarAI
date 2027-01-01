"""Single bounded operation; model text and exceptions never leave it."""

import json
import os
import time
from collections import Counter
from collections.abc import Mapping
from typing import Any

from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import verified_public_keys
from depositarai.api.shared.rerank_replay import reranker_digests
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import UnsafeQueryError
from depositarai.catalog.policy import needs_newer_program
from depositarai.catalog.query import HAN, normalize_query
from depositarai.conditions.fact_question import MODEL, MODEL_SHA
from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    OLLAMA_BASE_URL,
    QUESTION_MODEL,
    QUESTION_MODEL_DIGEST,
    SCOPE_MODEL,
    SCOPE_MODEL_DIGEST,
    SCOPE_NUM_CTX,
)
from depositarai.ollama import OPTIONS, model_rows, resident_model
from depositarai.reranker.contract import (
    DEADLINE_HEADER,
    MAX_BATCH_METRICS,
    MAX_RESPONSE_BYTES,
    METRICS_HEADER,
    MODEL_REVISION,
    REQUEST_DEADLINE_S,
    validate_order,
    validate_request,
)
from depositarai.scope_classifier import OllamaScopeClassifier
from depositarai.serialization import strict_json
from depositarai.transport.http import (
    HTTPRequest,
    HTTPResponse,
    UrllibTransport,
)

from .shared import setup_errors
from .shared.backend import LocalBackend
from .shared.backend_contract import (
    BackendBusy,
    BackendTimeout,
    CallDeadline,
    current_deadline,
)
from .shared.catalog import public_keys, sealed_bundle, withdrawals
from .shared.model_service import checked_by_answer_model, has_own_model
from .shared.model_slots import send_model
from .shared.model_transport import ModelTransport
from .shared.service_address import (
    RERANKERS,
    reranker_service,
    service_address,
)
from .shared.stages import MAX_MODEL_CALLS, current_trace


def _reranker(name: str):
    """Return where the reranker answers, and whether it shares our clock.

    A deadline of our clock means nothing to a reranker on another machine.
    """
    address = os.environ.get("SEARCH_API_RERANKER_ADDRESS", "").rstrip("/")
    return address or service_address(name, 8001), not address


def run(operation: str, payload: Mapping[str, Any], settings: Settings):
    if operation not in LocalBackend.operations:
        raise ValueError("unsupported operation")
    if operation == "rerank":
        if not settings.rerank_enabled:
            raise ValueError("reranker is disabled")
        _, passages = validate_request(payload)
        origin, same_clock = _reranker(reranker_service.get())
        url = origin + "/rerank"
        deadline = current_deadline.get() or CallDeadline(REQUEST_DEADLINE_S)
        headers = (("Content-Type", "application/json"),)
        if same_clock:
            expires = str(int(deadline.expires * 1000))
            headers += ((DEADLINE_HEADER, expires),)
        tick = time.perf_counter()
        try:
            response = send_model(
                "rerank",
                UrllibTransport(on_connect=deadline.bind_socket),
                HTTPRequest(
                    "POST",
                    url,
                    headers,
                    json.dumps(
                        payload, ensure_ascii=False, allow_nan=False
                    ).encode(),
                ),
                timeout=min(REQUEST_DEADLINE_S, deadline.remaining()),
                max_bytes=MAX_RESPONSE_BYTES,
            )
        except TimeoutError:
            raise BackendTimeout("reranker deadline exceeded") from None
        _record_rerank_metrics(response, url, tick)
        deadline.remaining()
        value = _rerank_reply(response, url)
        validate_order(value, len(passages))
        digests = reranker_digests(response.headers)
        if digests is not None:
            value["_reranker_digests"] = digests
        return value
    if operation == "scope":
        return _scope(payload, settings)
    if operation == "retrieve":
        from .retrieval.index import retrieve_from_index

        return retrieve_from_index(payload, settings)
    if operation == "ready":
        with setup_errors.noted("not ready"):
            return _ready(settings)
    raise ValueError("unknown worker operation")


def _scope(payload: Mapping[str, Any], settings: Settings):
    query = payload["query"]
    literal = payload.get("literal_query", query)
    if not query.endswith(literal):
        raise ValueError("scope evidence must come from the scoped text")
    keys = verified_public_keys(public_keys(settings), literal, ())
    if keys:
        withdrawn = withdrawals(settings).ids
        keys = tuple(key for key in keys if key.dataset_id not in withdrawn)
    return OllamaScopeClassifier(
        transport=ModelTransport("scope", keep_alive=-1)
    ).assess(
        query,
        initial_turn=payload.get("initial_turn") is True,
        public_keys=keys,
    )


def _rerank_reply(response: HTTPResponse, url: str):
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


def _record_rerank_metrics(response: HTTPResponse, url: str, tick: float):
    trace = current_trace.get()
    if trace is None or not trace.metrics:
        return
    elapsed = (time.perf_counter() - tick) * 1000
    batches = _rerank_batch_metrics(response, url)
    with trace.lock:
        if len(trace.rerank_calls) < MAX_MODEL_CALLS:
            trace.rerank_calls.append(
                {"model_http_ms": elapsed, "batches": batches}
            )


def _rerank_batch_metrics(response: HTTPResponse, url: str):
    if response.url != url:
        return []
    headers = [
        value
        for key, value in response.headers
        if key.lower() == METRICS_HEADER.lower()
    ]
    if len(headers) != 1 or len(headers[0]) > MAX_RESPONSE_BYTES:
        return []
    try:
        rows = strict_json(headers[0].encode())
    except (ValueError, RecursionError):
        return []
    if type(rows) is not list or len(rows) > MAX_BATCH_METRICS:
        return []
    return [
        {"prompt_eval_count": count, "eval_count": 0, "eval_duration": ns}
        for count, ns in filter(_valid_batch_metrics, rows)
    ]


def _valid_batch_metrics(row: object):
    return (
        type(row) is list
        and len(row) == 2
        and all(type(value) is int and 0 <= value < 2**63 for value in row)
    )


def _on_gpu(role: str, name: str, digest: str, context: int):
    url = service_address(role + "-model", 11434) + "/api/ps"
    reply = UrllibTransport().send(
        HTTPRequest("GET", url, ()), timeout=2, max_bytes=128 * 1024
    )
    if reply.status != 200 or reply.url != url or not reply.length_matches():
        return False
    inventory = strict_json(reply.body)
    if not model_rows(inventory):
        return None
    # At night, find_facts.py takes the cards of the answer model for a while.
    if role == "answer" and resident_model(inventory, MODEL, MODEL_SHA):
        return None
    row = resident_model(inventory, name, digest)
    return (
        row is not None
        and row["context_length"] == context
        and row["size_vram"] == row["size"]
    )


def model_residency(*, failed: bool = False):
    """Read only the Ollama servers that the chart puts on a card."""
    models = {
        "answer": (ANSWER_MODEL, ANSWER_MODEL_DIGEST, OPTIONS["num_ctx"])
    }
    if not checked_by_answer_model():
        models["scope"] = (SCOPE_MODEL, SCOPE_MODEL_DIGEST, SCOPE_NUM_CTX)
    if has_own_model("question"):
        models["question"] = (
            QUESTION_MODEL,
            QUESTION_MODEL_DIGEST,
            OPTIONS["num_ctx"],
        )
    samples = []
    for role, expected in models.items():
        prefix = f"SEARCH_API_{role.upper()}_"
        if os.getenv(prefix + "ADDRESS") or os.getenv(prefix + "CPU"):
            continue
        try:
            loaded = False if failed else _on_gpu(role, *expected)
        except (OSError, ValueError, RecursionError):
            loaded = False
        label = f'{{role="{role}"}}'
        samples.append(
            f"depositar_model_gpu_expected{label} {int(loaded is not None)}\n"
        )
        if loaded is not None:
            samples.append(
                f"depositar_model_off_gpu{label} {int(not loaded)}\n"
            )
    return "".join(samples)


def _check_model(role: str, name: str, digest: str):
    """Ask Ollama whether it has the model that this version expects.

    :raises SetupError: when Ollama has another model.
    """
    transport = ModelTransport(role)
    if not transport.pinned:
        return  # A check every few seconds would use up a quota.
    response = transport.send(
        HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ()),
        timeout=3,
        max_bytes=128 * 1024,
    )
    data = strict_json(response.body)
    if response.status != 200 or not any(
        model.get("name") == name and model.get("digest") == digest
        for model in data.get("models", [])
    ):
        raise setup_errors.SetupError(
            f"model identity mismatch: Ollama for {role} has no "
            f"{name} with the digest {digest}"
        )


def _probe_title(title: str):
    """Use short, single-script phrases that survive query normalization."""
    if not 4 <= len(title) <= 80:
        return None
    try:
        query = normalize_query(title)
    except UnsafeQueryError:
        return None
    if len(query) > 80:
        return None
    if len(query) >= 4 and all(HAN.fullmatch(c) for c in query):
        return "Chinese", query
    if (
        query.isascii()
        and query.replace(" ", "").isalpha()
        and len(query.split()) >= 2
        and len(query) >= 8
    ):
        return "English", query
    return None


def _check_titles(bundle: CatalogBundle, settings: Settings):
    from .retrieval.index import IndexClient

    withdrawn = withdrawals(settings).ids
    titles = [
        (doc["dataset_id"], probe)
        for doc in bundle.documents
        if doc["dataset_id"] not in withdrawn
        and (probe := _probe_title(doc["title"]))
    ]
    counts = Counter(title.casefold() for _, (_, title) in titles)
    chosen: dict[str, tuple[str, str]] = {}
    for key, (language, title) in titles:
        if counts[title.casefold()] != 1:
            continue
        previous = chosen.get(language, ("", ""))[1]
        if len(title) > len(previous):
            chosen[language] = key, title
    if not chosen:
        return
    client = IndexClient(bundle, withdrawn)
    for language, (key, _) in chosen.items():
        if not client.has_dataset(key):
            raise setup_errors.SetupError(
                f"Dataset with a {language} title missing from the index. "
                "Check the index."
            )


def _ready(settings: Settings):
    """Check required catalog and models before optional reranker health."""
    from .retrieval.index import retrieve_from_index

    bundle = sealed_bundle(settings)
    if needs_newer_program(bundle.recipe_version):
        raise setup_errors.SetupError(
            "The catalog needs a newer version of the program"
        )
    # Both requests use the same query-only index and catalog authority.
    for conditions in ({}, {"time": {"start": "2025", "end": "2025"}}):
        report = retrieve_from_index(
            {
                "query": "氣候",
                "top_k": 1,
                "conditions": conditions,
                "withdrawn": [],
            },
            settings,
            # A filter can be too sparse for a vector hit.
            probe=bool(conditions),
        )
        if report.get("vector_fallback"):
            raise setup_errors.SetupError(
                "required vector recall unavailable, check the embedding"
            )
    _check_titles(bundle, settings)
    if not settings.literal_search:
        if not checked_by_answer_model():
            scope = OllamaScopeClassifier
            _check_model("scope", scope.model, scope.model_digest)
        _check_model("answer", ANSWER_MODEL, ANSWER_MODEL_DIGEST)
    result = {"ready": True, "documents": len(bundle.documents)}
    if settings.rerank_enabled:
        # One copy ranks everything, only slower.
        names = RERANKERS[: settings.reranker_copies]
        result["reranker_ready"] = any(map(_reranker_ready, names))
    return result


def _reranker_ready(name: str):
    try:
        url = _reranker(name)[0] + "/healthz"
        response = UrllibTransport().send(
            HTTPRequest("GET", url, ()),
            timeout=2,
            max_bytes=MAX_RESPONSE_BYTES,
        )
        return (
            response.status == 200
            and response.url == url
            and strict_json(response.body)
            == {"ready": True, "model_revision": MODEL_REVISION}
        )
    except Exception:  # noqa: BLE001
        # Optional ranking may degrade without taking search offline.
        return False
