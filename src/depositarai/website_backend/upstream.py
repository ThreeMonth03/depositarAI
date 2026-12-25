"""Fixed operator-owned destination, TLS
verification, no redirects or proxies.
"""

# Pydantic keeps the private attributes of a reply out of its JSON.
# pyright: reportPrivateUsage=false
import asyncio
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx

from depositarai.api.conversation.wire.agent_settings import (
    ExtensionSettings,
    read_settings,
)
from depositarai.api.conversation.wire.public_replies import (
    OVERVIEW_COUNTS_HEADER,
    OverviewResponse,
    sentence_counts,
)
from depositarai.api.conversation.wire.turn_replies import (
    OVERVIEW_PUBLISHER_HEADER,
    TURN_CONTRACT_HEADER,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import EligibilityReply
from depositarai.api.retrieval.metadata import (
    MAX_TURN_LANGUAGE_BYTES,
    MAX_TURN_PRESENTATION_BYTES,
    card_presentation_bytes,
    published_language_bytes,
)
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.admission import (
    CLIENT_HEADER,
    MAX_REPLAY_BYTES,
    MAX_TURN_RESPONSE_BYTES,
    NETWORK_HEADER,
    RERANK_REPLAY_FIELD,
    RERANK_REPLAY_HEADER,
    SESSION_EXPIRY_HEADER,
    SESSION_HEADER,
    ScoreSession,
)
from depositarai.api.shared.stage_contract import OverviewStage, TurnStages
from depositarai.api.shared.stages import (
    MAX_OVERVIEW_RESPONSE_BYTES,
    MAX_STAGE_BYTES,
    STAGE_METRICS_HEADER,
    STAGE_TRACE_HEADER,
)
from depositarai.environment import number
from depositarai.http_server.app_events import EVENT_SESSION_HEADER
from depositarai.http_server.request_audit import (
    REQUEST_ID_HEADER,
    correlation_headers,
    mark_event,
)
from depositarai.reranker.contract import validate_replay
from depositarai.secrets import read_secret
from depositarai.serialization import canonical_json, strict_json
from depositarai.trace.limits import TraceLimits
from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION
from depositarai.website_backend.origin import validate_origin
from depositarai.website_backend.site_notice import MOUNT
from depositarai.website_backend.visitor_data import (
    Operator,
    RecordSettings,
    read_features,
    read_operator,
    read_services,
)

_Reply = TypeVar(
    "_Reply", bound=TurnResponse | OverviewResponse | EligibilityReply
)
TURN_TIMEOUT = 125
OVERVIEW_TIMEOUT = 35
READ_MARGIN_SECONDS = 3


def stage_trace(
    reply: TurnResponse | OverviewResponse,
) -> dict[str, Any] | None:
    return reply._stage_trace


def rerank_replay(search: RetrievalResponse) -> dict[str, Any] | None:
    return search._rerank_replay


def _validate_stages(
    raw: object,
    model: type[_Reply],
):
    if raw is None:
        return None
    try:
        schema = OverviewStage if model is OverviewResponse else TurnStages
        stages = schema.model_validate(raw)
        if len(stages.model_dump_json().encode()) <= MAX_STAGE_BYTES:
            return stages.model_dump()
    except (ValueError, TypeError, RecursionError):
        pass
    return None


def _overview_counts(header: str | None):
    if header is None or len(header) > 256:
        return None
    try:
        return sentence_counts(strict_json(header.encode()))
    except (ValueError, RecursionError):
        return None


def _overview_matches(
    value: OverviewResponse, stage: Mapping[str, Any] | None
):
    if stage is None:
        return False
    kept = [
        sorted(set(row["sources"]))
        for row in stage["candidates"]
        if row["decision"] in {"kept", "metadata_fallback"}
    ]
    if kept != [sentence.sources for sentence in value.sentences]:
        return False
    cited = {source for sources in kept for source in sources}
    expected = [
        source in cited for source in range(1, len(stage["dataset_ids"]) + 1)
    ]
    return stage.get("dataset_cited") == expected and (
        stage["status"]
        in {
            "ok": {"executed", "unmeasured"},
            "none": {"failed", "unmeasured"},
            "unavailable": {"failed", "unmeasured"},
        }[value.status]
    )


def _upstream_value(
    raw: bytes | bytearray,
    model: type[_Reply],
    admission: Mapping[str, str] | None,
) -> _Reply:
    data = strict_json(bytes(raw))
    admission = admission or {}
    captured = admission.get(STAGE_TRACE_HEADER) == "1"
    stage_trace, replay = None, None
    if type(data) is dict:
        if captured:
            stage_trace = data.pop("stage_trace", None)
        if model is TurnResponse:
            replay = data.pop(RERANK_REPLAY_FIELD, None)
    value = model.model_validate(data)
    if isinstance(value, TurnResponse) and len(raw) > MAX_TURN_RESPONSE_BYTES:
        _check_turn_size(value, len(raw))
    if captured and isinstance(value, (TurnResponse, OverviewResponse)):
        stage = _validate_stages(stage_trace, model)
        if not isinstance(value, OverviewResponse) or _overview_matches(
            value, stage
        ):
            value._stage_trace = stage
    if (
        isinstance(value, TurnResponse)
        and admission.get(RERANK_REPLAY_HEADER) == "1"
    ):
        _accept_replay(value, replay)
    return value


def _check_turn_size(value: TurnResponse, size: int):
    cards = value.search.cards if value.search else ()
    metadata_bytes = sum(
        published_language_bytes(card.language)
        + card_presentation_bytes(card.presentation)
        for card in cards
    )
    if size - metadata_bytes > MAX_TURN_RESPONSE_BYTES:
        raise ValueError("upstream response limit")


def _accept_replay(result: TurnResponse, raw: object):
    search = result.search
    if (
        type(raw) is not dict
        or result.status != "ok"
        or search is None
        or search.rerank_status != "applied"
    ):
        return
    try:
        if len(canonical_json(raw)) > MAX_REPLAY_BYTES:
            return
        replay = validate_replay(
            raw,
            [card.dataset_id for card in search.cards],
            search.revision,
            search.catalog_manifest_sha256,
        )
    except (ValueError, TypeError, RecursionError):
        return
    search._rerank_replay = replay


@dataclass(frozen=True)
class WebSettings:
    origin: str
    upstream: str
    key_file: Path
    revision: str = "development"
    edge_secret_file: Path | None = None
    upstream_ca_file: Path | None = None
    trace_root: Path | None = None
    trace_limits: TraceLimits = field(default_factory=TraceLimits)
    session_redis_host: str | None = None
    session_redis_password_file: Path | None = None
    native_public_origin: str | None = None
    notice_root: Path = MOUNT
    projected_notice_root: Path | None = None
    operator: Operator | None = None
    records: RecordSettings = field(default_factory=RecordSettings)
    services: dict[str, dict[str, str | None]] = field(default_factory=dict)
    extensions: ExtensionSettings = field(default_factory=ExtensionSettings)
    features: dict[str, dict[str, bool]] = field(default_factory=dict)

    @property
    def data_users(self):
        """Say who gets data outside, for the models and for each agent."""
        model = self.services.get("ai_services", {}).get("answer")
        return {**self.services, **self.extensions.data_users(model)}

    def __post_init__(self):
        validate_origin(self.origin, "WEB_ORIGIN")
        self._validate_native_public()
        if self.trace_root is not None and (
            not self.trace_root.is_absolute()
            or ".." in self.trace_root.parts
            or self.trace_root == Path("/")
        ):
            raise ValueError(
                "WEB_TRACE_ROOT: expected an absolute path without .."
            )
        scheme, _, peer = self.upstream.partition("://")
        https = scheme.lower() == "https"
        if https:
            validate_origin("https://" + peer, "WEB_UPSTREAM")
        if (
            scheme.lower() != "https"
            and self.upstream != "http://conversation-api:8000"
        ):
            raise ValueError(
                "WEB_UPSTREAM: expected https, or the Service of the API"
            )
        if self.upstream_ca_file is not None and not (
            https and self.upstream_ca_file.is_absolute()
        ):
            raise ValueError(
                "WEB_UPSTREAM_CA_FILE: expected an absolute path, for https"
            )

    def _validate_native_public(self):
        if self.native_public_origin is None:
            return
        name = "WEB_NATIVE_PUBLIC_ORIGIN"
        public = validate_origin(self.native_public_origin, name)
        if (
            public.scheme != "https"
            or self.edge_secret_file is None
            or not self.edge_secret_file.is_absolute()
            or urlsplit(self.origin).hostname != "127.0.0.1"
        ):
            raise ValueError(
                name + ": expected https, an absolute WEB_EDGE_SECRET_FILE "
                "and a WEB_ORIGIN on 127.0.0.1"
            )

    @classmethod
    def from_environment(cls):
        upstream_ca_file = os.environ.get("WEB_UPSTREAM_CA_FILE")
        session_password = os.environ.get("WEB_SESSION_REDIS_PASSWORD_FILE")
        projected_notice_root = os.environ.get("WEB_PROJECTED_NOTICE_ROOT")
        return cls(
            os.environ.get("WEB_ORIGIN", ""),
            os.environ.get("WEB_UPSTREAM", ""),
            Path("/run/secrets/api_key"),
            os.environ.get("SOURCE_REVISION", "development"),
            edge_secret_file=(
                Path(os.environ["WEB_EDGE_SECRET_FILE"])
                if "WEB_EDGE_SECRET_FILE" in os.environ
                else None
            ),
            upstream_ca_file=Path(upstream_ca_file)
            if upstream_ca_file
            else None,
            trace_root=(
                Path(os.environ["WEB_TRACE_ROOT"])
                if os.environ.get("WEB_TRACE_ROOT")
                else None
            ),
            trace_limits=_trace_limits(),
            session_redis_host=os.environ.get("WEB_SESSION_REDIS_HOST"),
            session_redis_password_file=(
                Path(session_password) if session_password else None
            ),
            native_public_origin=os.environ.get("WEB_NATIVE_PUBLIC_ORIGIN"),
            projected_notice_root=(
                Path(projected_notice_root) if projected_notice_root else None
            ),
            operator=read_operator(os.environ),
            records=RecordSettings.from_environment(os.environ),
            services=read_services(os.environ),
            extensions=read_settings(os.environ.get("WEB_EXTENSIONS_FILE")),
            features=read_features(os.environ),
        )


def _trace_limits():
    values = {}
    for item in fields(TraceLimits):
        raw = os.environ.get("WEB_TRACE_" + item.name.upper())
        if raw is not None:
            value = number(raw)
            # The digest of the limits tells 2 from 2.0.
            seconds = item.name == "shutdown_seconds" and type(value) is int
            values[item.name] = float(value) if seconds else value
    return TraceLimits(**values)


class UpstreamError(Exception):
    def __init__(self, status: int = 503, retry_after: int = 2):
        self.status, self.retry_after = status, retry_after


def retry_hint(value: str | None):
    """Keep the API's whole-second Retry-After, or use the default."""
    if value is not None and re.fullmatch(r"[1-9][0-9]?", value):
        return int(value)
    return 2


class Upstream:
    def __init__(self, settings: WebSettings):
        self.settings = settings
        # Keep HTTPX's public CA roots, without environment overrides. A
        # private
        # CA extends that trust store; certificate and hostname checks stay on.
        self.tls_context = httpx.create_ssl_context(trust_env=False)
        if settings.upstream_ca_file is not None:
            self.tls_context.load_verify_locations(
                cafile=settings.upstream_ca_file
            )

    async def turn(
        self,
        payload: Mapping[str, Any],
        client: str | None = None,
        network: str | None = None,
        session: ScoreSession | None = None,
        *,
        capture_replay: bool = False,
    ):
        """Run one turn with any opaque keys set by the website."""
        keys = {
            OVERVIEW_PUBLISHER_HEADER: "1",
            TURN_CONTRACT_HEADER: str(CONVERSATION_CONTRACT_VERSION),
            CLIENT_HEADER: client,
            NETWORK_HEADER: network,
            RERANK_REPLAY_HEADER: "1" if capture_replay else None,
            STAGE_TRACE_HEADER: "1" if capture_replay else None,
            STAGE_METRICS_HEADER: "1" if capture_replay else None,
            EVENT_SESSION_HEADER: session.event_session_id
            if session is not None
            else None,
        }
        return await self._post(
            "/v1/turn",
            payload,
            TurnResponse,
            MAX_TURN_RESPONSE_BYTES
            + MAX_TURN_LANGUAGE_BYTES
            + MAX_TURN_PRESENTATION_BYTES,
            TURN_TIMEOUT,
            admission={
                **{k: v for k, v in keys.items() if v is not None},
                **self._score_headers(session),
            },
        )

    @staticmethod
    def _score_headers(session: ScoreSession | None):
        if session is None:
            return {}
        return {
            SESSION_HEADER: session.key,
            SESSION_EXPIRY_HEADER: str(session.expires_at_ms),
        }

    async def eligible(self, dataset_ids: Sequence[str]):
        reply = await self._post(
            "/v1/eligibility",
            {"dataset_ids": dataset_ids},
            EligibilityReply,
            256,
            8,
        )
        return reply.status == "eligible"

    async def overview(
        self,
        payload: Mapping[str, Any],
        *,
        capture_stages: bool = False,
        client: str | None = None,
        network: str | None = None,
    ):
        keys = {
            CLIENT_HEADER: client,
            NETWORK_HEADER: network,
            STAGE_TRACE_HEADER: "1" if capture_stages else None,
            STAGE_METRICS_HEADER: "1" if capture_stages else None,
        }
        return await self._post(
            "/v1/overview",
            payload,
            OverviewResponse,
            MAX_OVERVIEW_RESPONSE_BYTES,
            OVERVIEW_TIMEOUT,
            admission={k: v for k, v in keys.items() if v is not None},
        )

    async def _post(
        self,
        path: str,
        payload: Mapping[str, Any],
        model: type[_Reply],
        limit: int,
        deadline: float,
        *,
        admission: Mapping[str, str] | None = None,
    ) -> _Reply:
        try:
            async with asyncio.timeout(deadline):
                async with httpx.AsyncClient(
                    verify=self.tls_context,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(
                        deadline - READ_MARGIN_SECONDS, connect=5
                    ),
                ) as client:
                    headers = {
                        **(admission or {}),
                        **correlation_headers(),
                        "Authorization": "Bearer "
                        + read_secret(self.settings.key_file),
                    }
                    async with client.stream(
                        "POST",
                        self.settings.upstream + path,
                        json=payload,
                        headers=headers,
                    ) as response:
                        if response.status_code == 429:
                            raise UpstreamError(
                                429,
                                retry_hint(
                                    response.headers.get("retry-after")
                                ),
                            )
                        if response.status_code == 422 and "edit" in payload:
                            raise UpstreamError(422)
                        if response.status_code not in {200, 503}:
                            raise UpstreamError()
                        if (
                            response.status_code == 503
                            and REQUEST_ID_HEADER not in response.headers
                        ):
                            mark_event("upstream_503")
                        raw = bytearray()
                        async for block in response.aiter_bytes():
                            raw.extend(block)
                            if len(raw) > limit:
                                raise ValueError("upstream response limit")
                        value = _upstream_value(raw, model, admission)
                        if isinstance(value, OverviewResponse):
                            value._sentence_counts = _overview_counts(
                                response.headers.get(OVERVIEW_COUNTS_HEADER)
                            )
                        if (response.status_code == 503) != (
                            value.status == "unavailable"
                        ):
                            raise ValueError("upstream status mismatch")
                    return value
        except (httpx.HTTPError, TimeoutError, ValueError, OSError):
            raise UpstreamError() from None
