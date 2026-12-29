"""Project consented website turns without exposing request credentials."""

import re
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, get_args

from depositarai.api.conversation.wire.public_replies import (
    OverviewRequest,
    OverviewResponse,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.http_server.request_audit import mark_event
from depositarai.secrets import read_secret
from depositarai.trace.contract import (
    CAPTURE_STATUSES,
    COUNT_PAGE_REASON,
    DELETION_STATUSES,
    LEGACY_NOTICE_VERSION,
    PREVIOUS_NOTICE_VERSION,
    TRACE_VERSION,
    UNAVAILABLE_TRACE,
    ConsentVersion,
    OverviewUpdate,
    validate_event,
)
from depositarai.trace.worker import TraceSink
from depositarai.website_backend.identity import AccessIdentity
from depositarai.website_backend.sessions import SessionError
from depositarai.website_backend.site_notice import ALLOWANCE_KEY_FILE
from depositarai.website_backend.upstream import TURN_TIMEOUT

from .sessions import Session, Sessions
from .settings import WebSettings
from .upstream import rerank_replay, stage_trace

SEARCH_FIELDS = {
    "request_id",
    "revision",
    "catalog_manifest_sha256",
    "status",
    "ranking",
    "rerank_status",
    "candidate_count",
    "condition_counts",
    "warnings",
    "filter_scope",
    "parsed_conditions",
    "applied_conditions",
    "relevant_count",
}
CARD_FIELDS = {
    "rank",
    "dataset_id",
    "title",
    "resource_formats",
    "temporal_coverage",
    "inferred_language",
    "condition_status",
    "condition_parts",
}


def source_revision(value: str):
    return value if re.fullmatch(r"[0-9a-f]{40}", value) else None


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def _search_projection(result: TurnResponse):
    if result.search is None:
        return None
    value = result.search.model_dump(include=SEARCH_FIELDS)
    value["rerank_replay"] = rerank_replay(result.search)
    scores = result.search.rerank_scores or [None] * len(result.search.cards)
    value["cards"] = [
        {**card.model_dump(include=CARD_FIELDS), "rerank_score": score}
        for card, score in zip(result.search.cards, scores, strict=True)
    ]
    return value


def _output(session: Session, result: TurnResponse):
    value = result.model_dump(
        include={"status", "reason", "message", "state", "notices"}
    )
    if result.followup_notice:
        value["notices"].insert(0, result.followup_notice)
    if result.is_catalog_count and result.search is not None:
        value["reason"] = COUNT_PAGE_REASON
    return {
        **value,
        "version": session.version,
        "search": _search_projection(result),
    }


def _overview_stage(status: str, reason: str, dataset_ids: Sequence[str]):
    return {
        "status": status,
        "reason": reason,
        "dataset_ids": dataset_ids,
        "input_count": 0,
        "candidates": [],
    }


def _unavailable_stages(stages: Mapping[str, Any] | None):
    missing = list(UNAVAILABLE_TRACE)
    if stages is None:
        return [*missing, "stage_observations"]
    # Each query form stores only the prefiltered index windows.
    fields = {
        "branch_candidates_and_scores": bool(
            stages["bm25"] or stages["vector"]
        ),
        "rrf_candidate_order_and_scores": stages["status"]["rrf"]
        == "executed",
        "reranker_complete_order": stages["status"]["rerank"] == "executed",
    }
    return [name for name in missing if not fields.get(name, False)]


def allowance_key(directory: Path):
    """Load the operator's dedicated key, or leave public capture off."""
    try:
        return bytes.fromhex(read_secret(directory / ALLOWANCE_KEY_FILE))
    except (OSError, ValueError):
        return None


class SearchTrace:
    """Keep consent fencing on the event loop and all disk IO in the sink."""

    def __init__(self, settings: WebSettings, sink: TraceSink):
        self.settings, self.sink = settings, sink

    def unavailable_reason(self, store: Sessions, *, public: bool):
        if self.settings.literal_search:
            return "unavailable"
        if public and self.settings.operator is None:
            return "deletion_contact_missing"
        if self.settings.trace_root is None or (
            public and not store.has_persistent_trace_allowances
        ):
            return "unavailable"
        return None

    def policy(self, store: Sessions, *, replay_consent: bool, public: bool):
        reason = self.unavailable_reason(store, public=public)
        operator = self.settings.operator
        return {
            "available": replay_consent and reason is None,
            **(
                {"consent_versions": list(get_args(ConsentVersion))}
                if replay_consent
                else {}
            ),
            "consent_version": PREVIOUS_NOTICE_VERSION
            if replay_consent
            else LEGACY_NOTICE_VERSION,
            "retention_days": self.retention_days,
            **self.settings.features,
            **(
                {
                    "operator": asdict(operator),
                    "deletion_contact": operator.email,
                }
                if operator is not None
                else {}
            ),
            **(
                {"unavailable_reason": reason}
                if replay_consent and public and reason is not None
                else {}
            ),
        }

    @property
    def retention_days(self):
        return self.settings.trace_limits.ttl_seconds / 86400

    def reserve(self, session: Session):
        if session.shared_search_id is None:
            return "unavailable"
        try:
            # The last admitted turn can finish after the session expires.
            status = self.sink.reserve(
                session.shared_search_id, session.expires + TURN_TIMEOUT
            )
        except Exception:  # noqa: BLE001
            # Any reservation failure makes optional capture unavailable.
            return "unavailable"
        return None if status == "ready" else status

    def extend_reservation(self, session: Session):
        if session.capture_enabled and session.shared_search_id is not None:
            self.sink.extend_reservation(
                session.shared_search_id, session.expires + TURN_TIMEOUT
            )

    def release_reservation(self, session: Session):
        if session.shared_search_id is not None:
            self.sink.release_reservation(session.shared_search_id)

    def status(
        self,
        session: Session | None = None,
        *,
        start_limit: str | None = None,
        consent_version: str | None = None,
    ):
        if session is not None and session.shared_search_id is not None:
            try:
                value = self.sink.status(session.shared_search_id)
                if (
                    value["capture_status"] not in CAPTURE_STATUSES
                    or value["deletion_status"] not in DELETION_STATUSES
                ):
                    raise ValueError("trace_status_invalid")
                if session.capture_status in {
                    "ready",
                    "queued",
                    "captured",
                } and (value["capture_status"] != "disabled"):
                    session.capture_status = value["capture_status"]
                if value["deletion_status"] != "none":
                    session.deletion_status = value["deletion_status"]
            except Exception:  # noqa: BLE001
                # Report an unavailable capture status when the sink fails.
                session.capture_status = "unavailable"
        identifier = session.shared_search_id if session else None
        return {
            "enabled": session.capture_enabled if session else False,
            "shared_search_id": identifier,
            "consent_version": (session and session.consent_version)
            or consent_version
            or LEGACY_NOTICE_VERSION,
            "retention_days": self.retention_days,
            "capture_status": start_limit
            or (session.capture_status if session else "disabled"),
            "deletion_status": session.deletion_status if session else "none",
        }

    def withdraw(self, session: Session):
        if (
            session.shared_search_id is None
            or session.deletion_status == "complete"
        ):
            return self.status(session)
        # The event-loop fence is set before any sink operation. In-flight
        # upstream results cannot enqueue a snapshot from the previous epoch.
        session.history = ()
        session.pending_count = None
        if session.saved_reply is not None:
            session.saved_reply.result.pop("earlier_search_version", None)
            session.saved_reply.result.pop("count_version", None)
        session.capture_enabled = False
        session.trace_epoch += 1
        session.capture_status = "revoked"
        session.deletion_status = "pending"
        try:
            status = self.sink.revoke(
                session.shared_search_id, session.trace_epoch
            )
            if status not in DELETION_STATUSES - {"none"}:
                raise ValueError("trace_deletion_status_invalid")
            session.deletion_status = status
        except Exception:  # noqa: BLE001
            # Report deletion failure while preserving the consent fence.
            session.deletion_status = "unavailable"
        return self.status(session)

    def begin(self, session: Session, data: Mapping[str, Any]):
        if not session.capture_enabled or session.trace_paused:
            return None
        if self.settings.literal_search:
            # Keep withdrawal available for a record from before the switch.
            session.trace_paused = True
            session.capture_status = "unavailable"
            return None
        session.trace_attempt += 1
        return {
            "trace_version": TRACE_VERSION,
            "shared_search_id": session.shared_search_id,
            "epoch": session.trace_epoch,
            "turn": session.trace_attempt,
            "request_id": secrets.token_hex(16),
            "timestamp": utc_now(),
            "consent": {
                "consent_version": session.consent_version,
                "consented_at": session.consented_at,
            },
            "context": dict(data["context"]),
            "input": {"query": data["query"], "top_k": data["top_k"]},
            "state_before": session.state.model_dump(),
            "pending_before": None,
        }

    def gap(self, session: Session, code: str):
        session.capture_status = "unavailable"
        identifier = session.shared_search_id
        if not session.capture_enabled or identifier is None:
            return
        try:  # noqa: SIM105
            self.sink.note_gap(
                identifier,
                session.trace_epoch,
                max(1, session.trace_attempt),
                code,
            )
        except Exception:  # noqa: BLE001
            # A failed gap write must allow the search to finish.
            pass

    def finish(
        self,
        session: Session,
        snapshot: dict[str, Any] | None,
        result: TurnResponse | None,
        started: float,
    ):
        if snapshot is None:
            return
        if result is None or result.log_without_question:
            # The record goes on as if this message had not been sent. A turn
            # without a reply was not judged either.
            session.trace_attempt -= 1
            return
        # Only begin() can issue a snapshot. Withdrawal advances its epoch
        # before handing control to the writer.
        if snapshot["epoch"] != session.trace_epoch:
            return
        try:
            event = validate_event(
                self._event(session, snapshot, result, started)
            )
        except Exception:  # noqa: BLE001
            # Record projection failure without interrupting the search.
            self.gap(session, "projection_invalid")
            return
        try:
            status = self.sink.enqueue(event)
            if status not in CAPTURE_STATUSES:
                raise ValueError("trace_capture_status_invalid")
            session.capture_status = status
        except Exception:  # noqa: BLE001
            # Diagnostics never include payloads or exception text.
            self.gap(session, "unavailable")

    def finish_overview(
        self,
        session: Session,
        link: tuple[int, int, str] | None,
        request: OverviewRequest,
        result: OverviewResponse | None,
    ):
        identifier = session.shared_search_id
        if link is None or identifier is None or not session.capture_enabled:
            return
        if session.trace_paused:
            return
        turn, epoch, request_id = link
        if epoch != session.trace_epoch:
            return
        try:
            stage = stage_trace(result) if result is not None else None
            if (
                stage is not None
                and stage["dataset_ids"] != request.dataset_ids
            ):
                stage = None
            update = OverviewUpdate.model_validate(
                {
                    "shared_search_id": identifier,
                    "epoch": epoch,
                    "turn": turn,
                    "request_id": request_id,
                    "overview_update": stage
                    or _overview_stage(
                        "unmeasured",
                        "evidence_unavailable",
                        request.dataset_ids,
                    ),
                }
            )
            session.capture_status = self.sink.enqueue_overview(
                update.model_dump()
            )
        except Exception:  # noqa: BLE001
            # Any overview trace failure must preserve the overview response.
            try:  # noqa: SIM105
                self.sink.note_gap(
                    identifier, epoch, turn, "projection_invalid"
                )
            except Exception:  # noqa: BLE001
                # A failed gap write must preserve the unavailable status.
                pass
            session.capture_status = "unavailable"

    def _event(
        self,
        session: Session,
        snapshot: dict[str, Any],
        result: TurnResponse,
        started: float,
    ):
        output = _output(session, result)
        search = output["search"]
        stages = stage_trace(result)
        missing = _unavailable_stages(stages)
        timing = {"bff_total": max(0.0, (time.monotonic() - started) * 1000)}
        if "total" in result.timing_ms:
            timing["backend_total"] = result.timing_ms["total"]
        else:
            missing.append("backend_timing")
        plan = result.plan
        if plan is None:
            missing.append("executed_plan")
        if result.search is None:
            missing.append("catalog_identity")
        elif result.search.rerank_scores is None:
            missing.append("reranker_scores")
        if search is None or search["rerank_replay"] is None:
            missing.append("reranker_replay")
        website_revision = source_revision(self.settings.revision)
        backend_revision = source_revision(result.revision)
        if website_revision is None:
            missing.append("bff_identity")
        if backend_revision is None:
            missing.append("backend_identity")
        unavailable = output["status"] == "unavailable"
        gaps = ["result_unavailable"] if unavailable else []
        return {
            **snapshot,
            "upstream_request_id": search["request_id"] if search else None,
            "state_after": session.state.model_dump(),
            "pending_after": None,
            "execution": {
                "kind": "condition_edits",
                "plan": plan.model_dump() if plan is not None else None,
                "parsed_conditions": search["parsed_conditions"]
                if search
                else None,
                "applied_conditions": search["applied_conditions"]
                if search
                else None,
            },
            "output": output,
            "stages": stages,
            "overview": _overview_stage("skipped", "not_requested", []),
            "identities": {
                "bff_revision": website_revision,
                "backend_revision": backend_revision,
                "catalog_manifest_sha256": search["catalog_manifest_sha256"]
                if search
                else None,
                "capture_config_sha256": self.settings.trace_limits.digest(),
                "model_identity": None,
            },
            "timing_ms": timing,
            "capture": {"complete": not gaps, "gaps": gaps},
            "unavailable_trace": missing,
        }


async def open_shared_session(
    sessions: Sessions,
    captured: Sessions,
    access: AccessIdentity,
    trace: SearchTrace,
    consent_version: str | None,
):
    """Open a session that is recorded, or say why there is none."""
    network, owner = access.network, access.principal.owner
    if network is None or trace.unavailable_reason(sessions, public=True):
        return None, "unavailable"
    try:
        token, session = await captured.open(
            owner,
            network=network,
            capture=True,
            consented_at=utc_now(),
            consent_version=consent_version,
        )
    except SessionError as error:
        return None, (
            "session_limit"
            if error.code == "session_capacity"
            else "unavailable"
        )
    except Exception:  # noqa: BLE001
        # Any capture-session failure returns a fixed unavailable status.
        return None, "unavailable"

    admitted = False
    try:
        limit = trace.reserve(session)
        if limit is not None:
            return None, limit
        admitted = await sessions.claim_trace_slot(network)
        if not admitted:
            return None, "network_limit"
    except SessionError as error:
        if error.code == "session_store_unavailable":
            raise
        mark_event("redis_health")
        return None, "unavailable"
    finally:
        if not admitted:
            # The provisional token was never returned and has no turns.
            trace.release_reservation(session)
            captured.delete(token, owner)
    return (token, session), None
