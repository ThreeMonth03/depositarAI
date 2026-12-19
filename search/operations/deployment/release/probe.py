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
from inspect import getsource

from search.model_policy import (
    PLANNER_MODEL,
    PLANNER_MODEL_DIGEST,
    SCOPE_MODEL,
    SCOPE_MODEL_DIGEST,
    SCOPE_NUM_CTX,
)
from search.operations.deployment.release import web_acceptance
from search.operations.deployment.runtime_docker import InferenceError
from search.operations.deployment.turn_contract import INTERACTION_CHECK_SCRIPT
from search.operations.shared import phase_timer
from search.operations.shared import release_diagnostics as diagnostics
from search.planning.model import OPTIONS as PLANNER_OPTIONS
from search.transport.version import verify_ready

MAX_OUTPUT_BYTES = 4096
WARMUP_SECONDS = 305
API_SECONDS = 100
WEB_SECONDS = 285
SERVICES = frozenset({"web", "conversation-api", "filtered-embedding"})


class ReleaseProbeError(ValueError):
    """Fixed diagnostics without captured subprocess or HTTP output."""

    command_timeout: bool
    acceptance_failure: dict[str, str | int]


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
            verify_ready(value, len(bundle.documents))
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
_API_SCRIPT = getsource(verify_ready) + _API_SCRIPT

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
    INTERACTION_CHECK_SCRIPT
    + "\n"
    + getsource(web_acceptance)
    + "\nwebsite = WebAcceptance(REVISION, BUNDLE_ID, MANIFEST, "
    "request=request, check_website=check_website, check_assets=check_assets, "
    "acceptance_stage=acceptance_stage, emit=emit, remaining=remaining, "
    "current_observations=lambda: observations, "
    "interaction_matches_result=interaction_matches_result, "
    "require_interaction=REQUIRE_INTERACTION, busy_seconds=BUSY_SECONDS, "
    "capacity_retries=CAPACITY_RETRIES, "
    "busy_retry_seconds=BUSY_RETRY_SECONDS, "
    "rerank_fallbacks=RERANK_FALLBACKS)\n"
    "report = website.report\n"
    "website.check()\n"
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

    return {
        "schema_version": 1,
        "revision": revision,
        "bundle_id": bundle_id,
        "manifest_sha256": manifest_sha256,
        **_probe_acceptance(run, search),
    }


def _probe_acceptance(run, search):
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
    warmup_verified = bool(warmup and warmup["model_warmup_verified"])
    if not search or warmup_verified:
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
        "status": "ready"
        if api
        and api["backend_ready"]
        and (
            not search or (website is not None and website["code"] == "ready")
        )
        else "blocked",
        "model_warmup_verified": warmup_verified,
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
