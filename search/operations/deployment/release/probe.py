"""Bounded private release HTTP acceptance from existing container namespaces.

Only fixed probe code and public source/catalog identities enter Docker argv.
The API credential and RAM session tokens stay inside their respective process;
receipts contain no requests, generated text, cards, headers or HTTP error
body. Successful smoke checks establish one search/refinement/reset path, not
quality.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import time

from search.operations.shared import release_diagnostics as diagnostics
from search.operations.deployment.runtime_docker import InferenceError
from search.operations.deployment.turn_contract import INTERACTION_CHECK_SCRIPT
from search.operations.shared import phase_timer

from search.model_policy import (
    PLANNER_MODEL,
    PLANNER_MODEL_DIGEST,
    SCOPE_MODEL,
    SCOPE_MODEL_DIGEST,
    SCOPE_NUM_CTX,
)
from search.planning.model import OPTIONS as PLANNER_OPTIONS


MAX_OUTPUT_BYTES = 4096
WARMUP_SECONDS = 305
API_SECONDS = 100
WEB_SECONDS = 285
SERVICES = frozenset({"web", "conversation-api", "filtered-embedding"})


class ReleaseProbeError(ValueError):
    """Fixed diagnostics without captured subprocess or HTTP output."""


_DIAGNOSTIC_SCRIPT = (
    f"ERROR_CODES = {sorted(diagnostics.CODES)!r}\n"
    f"TIMEOUT_KINDS = {diagnostics.TIMEOUTS!r}\n"
    f"RERANK_FALLBACKS = {diagnostics.FALLBACKS!r}\n"
    + r"""
from contextlib import ExitStack, contextmanager

observations = {}

def failure_code(error):
    if isinstance(error, TimeoutError):
        return "http_timeout"
    if isinstance(error, OSError):
        return "transport_failed"
    if type(error) is ValueError and len(error.args) == 1:
        code = error.args[0]
        if type(code) is str and code in ERROR_CODES:
            return code
    return "probe_failed"

@contextmanager
def acceptance_stage(stage):
    global observations
    previous, observations = observations, {}
    tick = time.monotonic()
    try:
        yield
    except Exception as error:
        key = "acceptance_failure"
        original = report.get(key)
        if stage == "cleanup" and original and original["stage"] != "cleanup":
            key = "acceptance_cleanup_failure"
        code = failure_code(error)
        detail = {
            "stage": stage,
            "code": code,
            "elapsed_ms": round((time.monotonic() - tick) * 1000),
            **observations,
        }
        if code in TIMEOUT_KINDS:
            detail["timeout_kind"] = TIMEOUT_KINDS[code]
        report.setdefault(key, detail)
        raise
    finally:
        observations = previous
"""
)

_WARMUP_SCRIPT = (
    _DIAGNOSTIC_SCRIPT + r"""
from inspect import signature
import json
import math
import sys
import time

from search.model_policy import (
    PLANNER_MODEL, PLANNER_MODEL_DIGEST, SCOPE_MODEL, """
    r"""SCOPE_MODEL_DIGEST, SCOPE_NUM_CTX,
)
from search.operations.shared.runtime_probe import probe_models
from search.planning.model import OPTIONS as PLANNER_OPTIONS

REVISION, BUNDLE_ID, MANIFEST = sys.argv[1:4]
started = time.monotonic()
report = {
    "schema_version": 1,
    "revision": REVISION,
    "bundle_id": BUNDLE_ID,
    "manifest_sha256": MANIFEST,
    "model_warmup_verified": False,
    "full_gpu_residency_verified": False,
    "gpu_uuid_verification": "external_required",
    "keep_alive": -1,
    "models": [],
    "elapsed_ms": 0,
    "code": "warmup_failed",
}

def describe_model_failure(error, status):
    detail = {"code": failure_code(error)}
    if type(status) is int and 100 <= status <= 599:
        detail["http_status"] = status
    return detail

def model_failure(value):
    if type(value) is not dict or type(value.get("models")) is not list:
        return
    for model in value["models"]:
        if type(model) is not dict or model.get("status") != "blocked":
            continue
        if type(model.get("failure")) is not dict:
            continue
        detail = model["failure"]
        code = detail.get("code")
        if type(code) is not str or code not in ERROR_CODES:
            continue
        status = detail.get("http_status")
        if type(status) is int and 100 <= status <= 599:
            observations["http_status"] = status
        raise ValueError(code)

def run():
    # A rollback image may predate the optional sanitized role diagnostics.
    options = {}
    if "diagnose_failure" in signature(probe_models).parameters:
        options["diagnose_failure"] = describe_model_failure
    value = probe_models(budget_seconds=300, parallel=True, **options)
    model_failure(value)
    fields = {
        "role", "model", "digest", "status", "code", "resident_before",
        "num_ctx", "size_bytes", "vram_bytes", "processor", "load_ms",
        "prompt_ms", "decode_ms", "prompt_eval_count", "eval_count","""
    r""" "elapsed_ms",
    }
    if (
        type(value) is not dict
        or set(value) != {
            "schema_version", "status", "keep_alive", """
    r""""gpu_uuid_verification",
            "search_quality_verified", "models", "total_ms",
        }
        or type(value["schema_version"]) is not int or """
    r"""value["schema_version"] != 1
        or value["status"] != "ready"
        or type(value["keep_alive"]) is not int or value["keep_alive"] != -1
        or value["gpu_uuid_verification"] != "external_required"
        or value["search_quality_verified"] is not False
        or type(value["models"]) is not list or len(value["models"]) != 2
        or any(
            type(row) is not dict or set(row) != fields
            or row["status"] != "ready" or row["code"] != "ready"
            or row["processor"] != "GPU"
            or type(row["resident_before"]) is not bool
            for row in value["models"]
        )
    ):
        raise ValueError("warmup_contract")
    for row, expected in zip(value["models"], (
        ("scope", SCOPE_MODEL, SCOPE_MODEL_DIGEST, SCOPE_NUM_CTX),
        ("planner", PLANNER_MODEL, PLANNER_MODEL_DIGEST, """
    r"""PLANNER_OPTIONS["num_ctx"]),
    )):
        if (
            (row["role"], row["model"], row["digest"], """
    r"""row["num_ctx"]) != expected
            or type(row["num_ctx"]) is not int
            or any(
                type(row[key]) is not int or not 0 < row[key] <= 1024**4
                for key in ("size_bytes", "vram_bytes")
            )
            or row["size_bytes"] != row["vram_bytes"]
            or any(
                type(row[key]) not in {int, float} or not """
    r"""math.isfinite(row[key])
                or not 0 <= row[key] <= 300000
                for key in ("load_ms", "elapsed_ms")
            )
        ):
            raise ValueError("warmup_identity")
    report["models"] = [
        {key: row[key] for key in (
            "role", "model", "digest", "num_ctx", "size_bytes", """
    r""""vram_bytes",
            "processor", "load_ms", "elapsed_ms",
        )}
        for row in value["models"]
    ]
    report.update(
        model_warmup_verified=True, """
    r"""full_gpu_residency_verified=True, code="ready",
    )
try:
    with acceptance_stage("warmup"):
        run()
except Exception:
    pass
report["elapsed_ms"] = round(max(0, time.monotonic() - started) * 1000, 3)
print(json.dumps(report, sort_keys=True, allow_nan=False))
"""
)


_HTTP_SCRIPT = (
    r"""
def remaining(cap):
    now = time.monotonic()
    left = DEADLINE - now
    if not math.isfinite(now) or now < started or left <= 0:
        raise ValueError("deadline")
    return min(cap, left)

def request(method, path, *, payload=None, token=None, expected=200,"""
    r""" timeout=5, busy=False):
    # With busy, a 429 is retried: each release admits one search at a time
    # and refuses others before any work, so live traffic can hold the slot.
    headers = [("Accept", "application/json")]
    if ORIGIN is not None:
        headers.append(("Origin", ORIGIN))
    if token is not None:
        headers.append(("Authorization", "Bearer " + token))
    body = None
    if payload is not None:
        headers.append(("Content-Type", "application/json"))
        body = json.dumps(payload, ensure_ascii=False, """
    r"""allow_nan=False).encode()
    prefix = WEB_PROBE_PREFIX if path.startswith("/api/") else ""
    url = BASE_URL + prefix + path
    busy_until = time.monotonic() + BUSY_SECONDS
    while True:
        observations.pop("http_status", None)
        response = transport.send(
            HTTPRequest(method, url, tuple(headers), body),
            timeout=remaining(timeout), max_bytes=MAX_RESPONSE_BYTES,
        )
        if isinstance(response, HTTPResponse) and type(response.status) is int:
            if 100 <= response.status <= 599:
                observations["http_status"] = response.status
        remaining(timeout)
        if (
            not busy or not isinstance(response, HTTPResponse)
            or response.status != 429 or time.monotonic() >= busy_until
        ):
            break
        time.sleep(remaining(BUSY_RETRY_SECONDS))
    if (
        not isinstance(response, HTTPResponse)
        or type(response.status) is not int
        or response.status != expected
        or response.url != url
        or type(response.body) is not bytes
        or len(response.body) > MAX_RESPONSE_BYTES
    ):
        raise ValueError("http_contract")
    if path == "/":
        return response.body
    return strict_json(response.body)

def emit(report):
    print(json.dumps(report, sort_keys=True, allow_nan=False))
"""
)

_COMMON_SCRIPT = (
    r"""
import json
import math
import sys
import time

from search.serialization import strict_json
from search.transport.http import HTTPRequest, HTTPResponse, UrllibTransport

REVISION, BUNDLE_ID, MANIFEST = sys.argv[1:4]
MAX_RESPONSE_BYTES = 256 * 1024
BUSY_SECONDS, BUSY_RETRY_SECONDS = 90, 2
# Turns limited by capacity rather than by this release are sent again;
# each still counts against the session's turn limit.
CAPACITY_RETRIES = 5
transport = UrllibTransport()
started = time.monotonic()

BASE_URL = "http://127.0.0.1:8000"
WEB_PROBE_PREFIX = ""
"""
    + _DIAGNOSTIC_SCRIPT
    + _HTTP_SCRIPT
)

_API_SCRIPT = _COMMON_SCRIPT + (
    r"""
from search import eligibility
from search.api.shared.config import Settings
from search.transport.version import CONVERSATION_CONTRACT_VERSION
from search.secrets import read_secret
from search.catalog.bundle import CatalogBundle

DEADLINE = started + 95
# Attempt once more during the first second while keeping the existing
# longer backoffs and the absolute deadline for slow upstreams.
READY_RETRY_DELAYS = (0.25, 0.75, 1, None)
ORIGIN = None
report = {
    "schema_version": 1,
    "revision": REVISION,
    "bundle_id": BUNDLE_ID,
    "manifest_sha256": MANIFEST,
    "api_version_verified": False,
    "backend_ready": False,
    "pinned_backend_models_verified": False,
    "reranker_ready": False,
    "documents": 0,
    "code": "api_probe_failed",
}

def run():
    settings = Settings.from_environment()
    if (
        settings.revision != REVISION
        or settings.manifest_sha256 != MANIFEST
        or settings.rerank_enabled is not True
    ):
        raise ValueError("settings")
    bundle = CatalogBundle.load(
        settings.bundle_path, expected_manifest_sha256=MANIFEST,
    )
    if bundle.bundle_id != BUNDLE_ID or not 1 <= """
    r"""len(bundle.documents) <= 10000:
        raise ValueError("bundle")
    token = read_secret(settings.key_file)
    version = request("GET", "/v1/version", token=token)
    expected_version = {
        "revision": REVISION,
        "catalog_manifest_sha256": MANIFEST,
        "conversation_contract_version": CONVERSATION_CONTRACT_VERSION,
        "geography": False,
        "persistent_memory": False,
        "generated_answers": False,
        "dataset_overview": True,
        "filter_scope": "index_prefilter",
        # The API must apply the withdrawal list mounted from the state root.
        "eligibility": eligibility.Reader(
            settings.eligibility_root
        ).current().report(),
    }
    if (
        type(version) is not dict or set(version) != set(expected_version)
        or version != expected_version
        or type(version["conversation_contract_version"]) is not int
        or version["dataset_overview"] is not True
        or any(version[key] is not False for key in (
            "geography", "persistent_memory", "generated_answers",
        ))
    ):
        raise ValueError("version")
    report["api_version_verified"] = True
    for retry_after in READY_RETRY_DELAYS:
        try:
            value = request("GET", "/readyz", token=token, timeout=30)
            if (
                type(value) is not dict
                or set(value) != {"ready", "documents", "reranker_ready"}
                or value["ready"] is not True
                or value["reranker_ready"] is not True
                or type(value["documents"]) is not int
                or value["documents"] != len(bundle.documents)
            ):
                raise ValueError("readiness")
            report.update(
                backend_ready=True,
                pinned_backend_models_verified=True,
                reranker_ready=True,
                documents=value["documents"],
                code="ready",
            )
            return
        except (OSError, ValueError, TypeError, KeyError, TimeoutError):
            if retry_after is None:
                raise
            time.sleep(remaining(retry_after))

try:
    with acceptance_stage("api_readiness"):
        run()
except Exception:
    pass
emit(report)
"""
)

_STATIC_ACCEPTANCE_SCRIPT = (
    r"""
def check_assets():
    # Gateways serve the React build; direct BFF acceptance skips this hook.
    page = request("GET", "/")
    if b'<div id="root"></div>' not in page or b"<title>depositar """
    r"""AI</title>" not in page:
        raise ValueError("website_assets")
"""
)

_WEB_ACCEPTANCE_SCRIPT = (
    INTERACTION_CHECK_SCRIPT + r"""
import re
from urllib.parse import urlsplit
from search.api.conversation.contract import (
    MAX_OVERVIEW_DATASETS, BrowserTurnResponse, OverviewSentence,
)
from search.api.retrieval.schemas import ContextUsed

report = {
    "schema_version": 1,
    "revision": REVISION,
    "bundle_id": BUNDLE_ID,
    "manifest_sha256": MANIFEST,
    "website_ready": False,
    "two_turn_search_verified": False,
    "session_reset_verified": False,
    "search_quality_verified": False,
    "turns": [],
    "overview": None,
    "code": "web_probe_failed",
}

def no_capture(value):
    # The probe never opts into test traces, so every status stays disabled.
    return (
        type(value) is dict
        and value.get("enabled") is False
        and value.get("test_session_id") is None
        and value.get("capture_status") == "disabled"
        and value.get("deletion_status") == "none"
    )

def cleared(value, *, known=True):
    return (
        type(value) is dict and set(value) == {"status", "trace"}
        and value["status"] == "cleared"
        and (
            no_capture(value["trace"]) if known
            else value["trace"] is None or no_capture(value["trace"])
        )
    )

def session():
    value = request("POST", "/api/session", payload={})
    if (
        type(value) is not dict
        or set(value) != {"token", "version", "expires_in", """
    r""""max_turns", "revision", "trace"}
        or not no_capture(value["trace"])
        or type(value["token"]) is not str
        or re.fullmatch(r"[A-Za-z0-9_-]{43}", value["token"]) is None
        or type(value["version"]) is not int or value["version"] != 0
        or type(value["expires_in"]) is not int or not 1 <= """
    r"""value["expires_in"] <= 3600
        or type(value["max_turns"]) is not int or not 2 <= """
    r"""value["max_turns"] <= 20
        or value["revision"] != REVISION
    ):
        raise ValueError("session")
    return value["token"]

def capacity_limited(result):
    # Live searches may fill the line; the website then answers with a
    # degraded plain search that ran no model and kept the conditions. The
    # other release may also hold the shared reranker past the API's own
    # bounded retries; the ranking then falls back as busy. Any other
    # fallback is a failure of this release and is not sent again.
    if result.status == "degraded":
        return True
    search = result.search
    return (
        search is not None and search.rerank_status == "fallback"
        and {w for w in search.warnings if w.startswith("rerank_")}
        == {"rerank_busy"}
    )

def turn(token, query, version, filtered):
    # A turn limited by capacity is sent again, within the busy wait and
    # turn budget; the accepted turn must still be ranked.
    tick = time.monotonic()
    busy_until, retries = tick + BUSY_SECONDS, CAPACITY_RETRIES
    fields = {"version", "result", "context_used", "trace"}
    if REQUIRE_INTERACTION:
        fields.add("interaction")
    while True:
        observations.pop("rerank_fallback", None)
        value = request(
            "POST", "/api/turn", token=token,
            payload={"query": query, "version": version, "top_k": 3, """
    r""""timezone": "Asia/Taipei"},
            timeout=130, busy=True,
        )
        if (
            type(value) is not dict or set(value) != fields
            or not no_capture(value["trace"])
            or type(value["version"]) is not int or value["version"] != """
    r"""version + 1
        ):
            raise ValueError("turn")
        result = BrowserTurnResponse.model_validate(value["result"])
        if REQUIRE_INTERACTION and not interaction_matches_result(
            value["interaction"], value["result"],
        ):
            raise ValueError("turn")
        search = getattr(result, "search", None)
        if search is not None and search.rerank_status == "fallback":
            observations["rerank_fallback"] = next(
                (code for code in RERANK_FALLBACKS if code in search.warnings),
                "other",
            )
        if (
            not capacity_limited(result) or not retries
            or time.monotonic() >= busy_until
        ):
            break
        version, retries = value["version"], retries - 1
        time.sleep(remaining(BUSY_RETRY_SECONDS))
    context = ContextUsed.model_validate(value["context_used"])
    search = result.search
    if (
        context.timezone != "Asia/Taipei"
        or result.status != "ok" or result.reason != "none"
        or result.revision != REVISION or not result.state.topic
        or search is None or search.status != "ok" or """
    r"""search.revision != REVISION
        or search.catalog_manifest_sha256 != MANIFEST or search.mode != "ai"
        or search.decision != "search"
        or search.filter_scope != ("index_prefilter" if filtered else """
    r""""none")
        or search.ranking != "nvidia-rerank" or """
    r"""search.rerank_status != "applied"
        or search.context_used != context
        or not 1 <= len(search.cards) <= 3
        or not len(search.cards) <= search.candidate_count <= 20
        or any(card.rank != index for index, card in """
    r"""enumerate(search.cards, 1))
        or len({card.dataset_id for card in search.cards}) != """
    r"""len(search.cards)
        or (search.applied_conditions is None) == filtered
        or search.parsed_conditions is None
        or any(not math.isfinite(n) or n < 0 for n in """
    r"""result.timing_ms.values())
        or any(not math.isfinite(n) or n < 0 for n in """
    r"""search.timing_ms.values())
    ):
        raise ValueError("search_contract")
    if any(
        re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}","""
    r""" card.dataset_id) is None
        or urlsplit(card.url).scheme != "https"
        or urlsplit(card.url).netloc != "data.depositar.io"
        or not urlsplit(card.url).path.startswith("/dataset/")
        or not urlsplit(card.url).path.removeprefix("/dataset/")
        or urlsplit(card.url).query or urlsplit(card.url).fragment
        for card in search.cards
    ):
        raise ValueError("card_identity")
    report["turns"].append({
        "version": version + 1,
        "cards": len(search.cards),
        "elapsed_ms": round((time.monotonic() - tick) * 1000, 3),
    })
    return result, version + 1

def overview(token, version, result):
    # Real model output may be "none"; the route, contract and checks may not
    # fail. Without relevant cards the website must refuse the request.
    cited = min(result.search.relevant_count or 0, MAX_OVERVIEW_DATASETS)
    tick = time.monotonic()
    if not cited:
        if request(
            "POST", "/api/overview", token=token, expected=409,
            payload={"version": version}, busy=True,
        ) != {"error": {"code": "overview_unavailable"}}:
            raise ValueError("overview_refusal")
        status, sentences = "not_relevant", []
    else:
        value = request(
            "POST", "/api/overview", token=token,
            payload={"version": version}, timeout=45, busy=True,
        )
        if (
            type(value) is not dict or set(value) != {"version", "overview"}
            or type(value["version"]) is not int or value["version"] != version
            or type(value["overview"]) is not dict
            or set(value["overview"]) != {"status", "sentences"}
            or value["overview"]["status"] not in {"ok", "none"}
            or type(value["overview"]["sentences"]) is not list
            or not len(value["overview"]["sentences"]) <= 3
            or (value["overview"]["status"] == "ok")
            != bool(value["overview"]["sentences"])
        ):
            raise ValueError("overview")
        status = value["overview"]["status"]
        sentences = [
            OverviewSentence.model_validate(item)
            for item in value["overview"]["sentences"]
        ]
        if any(max(item.sources) > cited for item in sentences):
            raise ValueError("overview_sources")
    report["overview"] = {
        "status": status,
        "sentences": len(sentences),
        "elapsed_ms": round((time.monotonic() - tick) * 1000, 3),
    }

def csv_only(value):
    # conditions-v1: "CSV" alone is an include-any group with no exclusions.
    return value is not None and (
        value.mode, value.include, value.exclude
    ) == ("any", ["CSV"], [])

def cleanup_session(token, *, check=False):
    with acceptance_stage("cleanup"):
        value = request("DELETE", "/api/session", token=token)
        if check and not cleared(value, known=False):
            raise ValueError("cleanup")

def verify_refinement(first, second):
    if (
        first.state.formats is not None or first.state.time is not None
        or first.state.unapplied_time is not None
        or second.state.topic != first.state.topic
        or second.state.time != first.state.time
        or second.state.unapplied_time != first.state.unapplied_time
        or not csv_only(second.state.formats)
        or not csv_only(second.search.applied_conditions.formats)
        or any(card.condition_status != "match" for card in """
    r"""second.search.cards)
    ):
        raise ValueError("refinement")

def run():
    with ExitStack() as sessions:
        with acceptance_stage("first_turn"):
            check_website()
            if request("GET", "/healthz") != {"status": "ok"}:
                raise ValueError("website_health")
            check_assets()
            report["website_ready"] = True
            token = session()
            sessions.callback(cleanup_session, token, check=True)
            first, version = turn(token, "尋找公開的降雨資料集", 0, False)
        with acceptance_stage("overview"):
            overview(token, version, first)
        with acceptance_stage("second_turn"):
            second, version = turn(token, "CSV", version, True)
            verify_refinement(first, second)
            report["two_turn_search_verified"] = True
        with acceptance_stage("reset"):
            if not cleared(request("DELETE", "/api/session", token=token)):
                raise ValueError("reset")
            # Reject the old token before it can reach GPU inference.
            if request(
                "POST", "/api/turn", token=token, expected=410,
                payload={"query": "尋找公開的降雨資料集", "version": version},
            ) != {"error": {"code": "session_expired"}}:
                raise ValueError("reset_old_token")
            replacement = session()
            sessions.callback(cleanup_session, replacement)
            if replacement == token:
                raise ValueError("session_reuse")
    report["session_reset_verified"] = True
    report["code"] = "ready"

try:
    run()
except Exception:
    pass
emit(report)
"""
)

_WEB_SCRIPT = (
    _COMMON_SCRIPT
    + r"""
from search.web.upstream import WebSettings

try:
    from search.web.origin import OPERATOR_PREFIX
except ImportError:
    # Rollback targets can predate the private BFF route.
    OPERATOR_PREFIX = ""
WEB_PROBE_PREFIX = OPERATOR_PREFIX
REQUIRE_INTERACTION = True
DEADLINE = started + 280
ORIGIN = "http://127.0.0.1:18083"

def check_website():
    if WebSettings.from_environment().revision != REVISION:
        raise ValueError("website_revision")
    if WebSettings.from_environment().origin != ORIGIN:
        raise ValueError("website_origin")

def check_assets():
    # The private BFF serves JSON; Nginx owns the separate asset acceptance.
    pass
"""
    + _WEB_ACCEPTANCE_SCRIPT
)


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result

    def invalid(_value):
        raise ValueError("number")

    if type(raw) is not bytes or len(raw) > MAX_OUTPUT_BYTES:
        raise ReleaseProbeError("release_probe_output_invalid")
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=pairs,
            parse_constant=invalid,
        )
    except (ValueError, UnicodeError, RecursionError):
        raise ReleaseProbeError("release_probe_output_invalid") from None
    if type(value) is not dict:
        raise ReleaseProbeError("release_probe_output_invalid")
    return value


def _identity(value, revision, bundle_id, manifest_sha256):
    return (
        type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("revision") == revision
        and value.get("bundle_id") == bundle_id
        and value.get("manifest_sha256") == manifest_sha256
    )


def _valid_failure(value, stages):
    primary, cleanup = diagnostics.KEYS
    if not diagnostics.valid_fields(value):
        return False
    if primary not in value:
        return True
    return (
        value.get("code") != "ready"
        and value[primary]["stage"] in stages
        and (cleanup not in value or "cleanup" in stages)
    )


def _warmup(value, revision, bundle_id, manifest_sha256):
    fields = {
        "schema_version",
        "revision",
        "bundle_id",
        "manifest_sha256",
        "model_warmup_verified",
        "full_gpu_residency_verified",
        "gpu_uuid_verification",
        "keep_alive",
        "models",
        "elapsed_ms",
        "code",
    }
    if (
        set(value) - set(diagnostics.KEYS) != fields
        or not _valid_failure(value, {"warmup"})
        or not _identity(value, revision, bundle_id, manifest_sha256)
        or type(value["model_warmup_verified"]) is not bool
        or type(value["full_gpu_residency_verified"]) is not bool
        or value["gpu_uuid_verification"] != "external_required"
        or type(value["keep_alive"]) is not int
        or value["keep_alive"] != -1
        or type(value["models"]) is not list
        or type(value["elapsed_ms"]) not in {int, float}
        or not math.isfinite(value["elapsed_ms"])
        or not 0 <= value["elapsed_ms"] <= WARMUP_SECONDS * 1000
        or value["code"] not in {"ready", "warmup_failed"}
        or value["model_warmup_verified"]
        != value["full_gpu_residency_verified"]
        or (value["code"] == "ready") != value["model_warmup_verified"]
        or len(value["models"]) != (2 if value["model_warmup_verified"] else 0)
    ):
        raise ReleaseProbeError("release_probe_warmup_contract_invalid")
    expected_models = (
        ("scope", SCOPE_MODEL, SCOPE_MODEL_DIGEST, SCOPE_NUM_CTX),
        (
            "planner",
            PLANNER_MODEL,
            PLANNER_MODEL_DIGEST,
            PLANNER_OPTIONS["num_ctx"],
        ),
    )
    for row, expected in zip(value["models"], expected_models):
        if (
            type(row) is not dict
            or set(row)
            != {
                "role",
                "model",
                "digest",
                "num_ctx",
                "size_bytes",
                "vram_bytes",
                "processor",
                "load_ms",
                "elapsed_ms",
            }
            or (row["role"], row["model"], row["digest"], row["num_ctx"])
            != expected
            or type(row["num_ctx"]) is not int
            or row["processor"] != "GPU"
            or any(
                type(row[key]) is not int or not 0 < row[key] <= 1024**4
                for key in ("size_bytes", "vram_bytes")
            )
            or row["size_bytes"] != row["vram_bytes"]
            or any(
                type(row[key]) not in {int, float}
                or not math.isfinite(row[key])
                or not 0 <= row[key] <= 300000
                for key in ("load_ms", "elapsed_ms")
            )
        ):
            raise ReleaseProbeError("release_probe_warmup_contract_invalid")
    return value


def _api(value, revision, bundle_id, manifest_sha256):
    flags = {
        "api_version_verified",
        "backend_ready",
        "pinned_backend_models_verified",
        "reranker_ready",
    }
    if (
        set(value) - set(diagnostics.KEYS)
        != flags
        | {
            "schema_version",
            "revision",
            "bundle_id",
            "manifest_sha256",
            "documents",
            "code",
        }
        or not _valid_failure(value, {"api_readiness"})
        or not _identity(value, revision, bundle_id, manifest_sha256)
        or any(type(value[key]) is not bool for key in flags)
        or type(value["documents"]) is not int
        or not 0 <= value["documents"] <= 10000
        or value["code"] not in {"ready", "api_probe_failed"}
        or (value["code"] == "ready")
        != (all(value[key] for key in flags) and value["documents"] > 0)
        or value["backend_ready"]
        and value["code"] != "ready"
        or not value["backend_ready"]
        and (
            value["documents"] != 0
            or any(value[key] for key in flags - {"api_version_verified"})
        )
    ):
        raise ReleaseProbeError("release_probe_api_contract_invalid")
    return value


def _web(value, revision, bundle_id, manifest_sha256):
    flags = {
        "website_ready",
        "two_turn_search_verified",
        "session_reset_verified",
        "search_quality_verified",
    }
    if (
        set(value) - set(diagnostics.KEYS)
        != flags
        | {
            "schema_version",
            "revision",
            "bundle_id",
            "manifest_sha256",
            "turns",
            "overview",
            "code",
        }
        or not _valid_failure(
            value,
            {"first_turn", "overview", "second_turn", "reset", "cleanup"},
        )
        or not _identity(value, revision, bundle_id, manifest_sha256)
        or any(type(value[key]) is not bool for key in flags)
        or value["search_quality_verified"] is not False
        or type(value["turns"]) is not list
        or len(value["turns"]) > 2
        or value["code"] not in {"ready", "web_probe_failed"}
    ):
        raise ReleaseProbeError("release_probe_web_contract_invalid")
    # Turns sent again advance the session version between the two turns.
    version = 0
    for row in value["turns"]:
        if (
            type(row) is not dict
            or set(row) != {"version", "cards", "elapsed_ms"}
            or type(row["version"]) is not int
            or not version < row["version"] <= 20
            or type(row["cards"]) is not int
            or not 1 <= row["cards"] <= 3
            or type(row["elapsed_ms"]) not in {int, float}
            or not math.isfinite(row["elapsed_ms"])
            or not 0 <= row["elapsed_ms"] <= WEB_SECONDS * 1000
        ):
            raise ReleaseProbeError("release_probe_web_contract_invalid")
        version = row["version"]
    overview = value["overview"]
    # The overview follows the first turn; it cannot exist without one.
    if overview is not None and (
        not value["turns"]
        or type(overview) is not dict
        or set(overview) != {"status", "sentences", "elapsed_ms"}
        or overview["status"] not in {"ok", "none", "not_relevant"}
        or type(overview["sentences"]) is not int
        or not 0 <= overview["sentences"] <= 3
        or (overview["status"] == "ok") != (overview["sentences"] > 0)
        or type(overview["elapsed_ms"]) not in {int, float}
        or not math.isfinite(overview["elapsed_ms"])
        or not 0 <= overview["elapsed_ms"] <= WEB_SECONDS * 1000
    ):
        raise ReleaseProbeError("release_probe_web_contract_invalid")
    if (
        (value["code"] == "ready")
        != (
            all(value[key] for key in flags - {"search_quality_verified"})
            and len(value["turns"]) == 2
        )
        or value["session_reset_verified"]
        and not value["two_turn_search_verified"]
        or value["two_turn_search_verified"]
        and (
            not value["website_ready"]
            or len(value["turns"]) != 2
            or overview is None
        )
    ):
        raise ReleaseProbeError("release_probe_web_contract_invalid")
    return value


def _failure_detail(stage, code, tick, *, command_timeout=False):
    detail = {
        "stage": stage,
        "code": code,
        "elapsed_ms": round((time.monotonic() - tick) * 1000),
    }
    if code == "release_probe_deadline_exceeded" or command_timeout:
        detail["timeout_kind"] = diagnostics.TIMEOUTS[code]
    return detail


def _command_timeout(error):
    return isinstance(error, (TimeoutError, subprocess.TimeoutExpired)) or (
        type(error) is InferenceError
        and error.args == ("inference_command_timeout",)
    )


def _call_worker(docker, phase, arguments, timeout):
    try:
        with phase_timer.phase(phase):
            return docker.call(arguments, timeout=timeout)
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        failure = ReleaseProbeError("release_probe_command_failed")
        failure.command_timeout = _command_timeout(error)
        raise failure from None


def _within_budget(now, previous, started, total_seconds):
    return (
        type(now) in {int, float}
        and math.isfinite(now)
        and now >= previous
        and now - started <= total_seconds
    )


def _require_probe_identity(
    container_ids, revision, bundle_id, manifest, search
):
    if (
        type(container_ids) is not dict
        or set(container_ids) != SERVICES
        or any(
            type(value) is not str
            or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for value in container_ids.values()
        )
        or len(set(container_ids.values())) != 3
        or type(revision) is not str
        or re.fullmatch(r"[0-9a-f]{40}", revision) is None
        or any(
            type(value) is not str
            or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for value in (bundle_id, manifest)
        )
        or type(search) is not bool
    ):
        raise ReleaseProbeError("release_probe_identity_invalid")


def verify_private_release(
    docker,
    container_ids,
    *,
    revision,
    bundle_id,
    manifest_sha256,
    search=True,
    clock=time.monotonic,
):
    """
    Return closed readiness and optional warmup/two-turn acceptance evidence.

    ``docker.call(arguments, timeout=...)`` must bound output and kill the
    whole command process group on timeout. The host orchestrator independently
    proves the container/image/network policy before and after this probe. No
    ingress, extra network member or arbitrary user prompt is introduced.
    Search acceptance first warms both pinned models once with the existing
    fixed private probe. ``search=False`` checks readiness only and makes no
    warmup/search claim.
    """
    _require_probe_identity(
        container_ids, revision, bundle_id, manifest_sha256, search
    )
    started = clock()
    if type(started) not in {int, float} or not math.isfinite(started):
        raise ReleaseProbeError("release_probe_clock_invalid")
    previous = started
    total_seconds = API_SECONDS + (
        WARMUP_SECONDS + WEB_SECONDS if search else 0
    )

    def run(phase, stage, service, script, timeout, validate):
        nonlocal previous
        tick = time.monotonic()
        try:
            arguments = [
                "exec",
                container_ids[service],
                "python",
                "-B",
                "-c",
                script,
                revision,
                bundle_id,
                manifest_sha256,
            ]
            raw = _call_worker(docker, phase, arguments, timeout)
            now = clock()
            if not _within_budget(now, previous, started, total_seconds):
                raise ReleaseProbeError("release_probe_deadline_exceeded")
            previous = now
            value = validate(_json(raw), revision, bundle_id, manifest_sha256)
        except ReleaseProbeError as error:
            error.acceptance_failure = _failure_detail(
                stage,
                error.args[0],
                tick,
                command_timeout=getattr(error, "command_timeout", False),
            )
            raise
        if value["code"] != "ready" and "acceptance_failure" not in value:
            value["acceptance_failure"] = _failure_detail(
                stage, value["code"], tick
            )
        return value

    warmup, api, website = None, None, None
    if search:
        warmup = run(
            "release_warmup",
            "warmup",
            "conversation-api",
            _WARMUP_SCRIPT,
            WARMUP_SECONDS,
            _warmup,
        )
    if not search or warmup["model_warmup_verified"]:
        api = run(
            "release_readiness",
            "api_readiness",
            "conversation-api",
            _API_SCRIPT,
            API_SECONDS,
            _api,
        )
    if search and api and api["backend_ready"]:
        website = run(
            "release_website_probe",
            "website_probe",
            "web",
            _WEB_SCRIPT,
            WEB_SECONDS,
            _web,
        )
    return {
        "schema_version": 1,
        "revision": revision,
        "bundle_id": bundle_id,
        "manifest_sha256": manifest_sha256,
        "status": "ready"
        if api
        and api["backend_ready"]
        and (not search or website["code"] == "ready")
        else "blocked",
        "model_warmup_verified": bool(
            warmup and warmup["model_warmup_verified"]
        ),
        "readiness_verified": bool(api and api["backend_ready"]),
        "search_requested": search,
        "two_turn_search_verified": bool(
            website and website["two_turn_search_verified"]
        ),
        "session_reset_verified": bool(
            website and website["session_reset_verified"]
        ),
        "search_quality_verified": False,
        "gateway_verified": False,
        "warmup": warmup,
        "api": api,
        "website": website,
        **diagnostics.fields(website or api or warmup or {}),
    }
