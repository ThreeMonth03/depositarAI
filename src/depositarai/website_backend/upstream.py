"""Fixed operator-owned destination, TLS
verification, no redirects or proxies.
"""

# Pydantic keeps the private attributes of a reply out of its JSON.
# pyright: reportPrivateUsage=false
import asyncio
import re
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Mapping,
    Sequence,
)
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic
from typing import Any, TypeVar, cast

import httpx

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.older_websites import (
    OVERVIEW_PUBLISHER_HEADER,
    TURN_CONTRACT_HEADER,
    downgrade_count,
)
from depositarai.api.conversation.wire.public_replies import (
    OVERVIEW_COUNTS_HEADER,
    OverviewResponse,
    sentence_counts,
)
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_DOWNLOAD_BYTES,
    MAX_TURN_RESPONSE_BYTES,
    TurnResponse,
    turn_response_limit,
)
from depositarai.api.conversation.wire.types import (
    DatasetReply,
    EligibilityReply,
)
from depositarai.api.retrieval.schemas import RetrievalResponse
from depositarai.api.shared.admission import (
    CHARGED_HEADER,
    CLIENT_HEADER,
    MAX_REPLAY_BYTES,
    NETWORK_HEADER,
    OVERVIEW_DEADLINE_S,
    REMAINING_MS_HEADER,
    RERANK_REPLAY_FIELD,
    RERANK_REPLAY_HEADER,
    SESSION_EXPIRY_HEADER,
    SESSION_HEADER,
    TURN_DEADLINE_S,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.rerank_replay import validate_replay
from depositarai.api.shared.stage_contract import OverviewStage, TurnStages
from depositarai.api.shared.stages import (
    ACCEPTED_OVERVIEW,
    MAX_OVERVIEW_RESPONSE_BYTES,
    MAX_STAGE_BYTES,
    STAGE_METRICS_HEADER,
    STAGE_TRACE_HEADER,
    cited_datasets,
)
from depositarai.catalog.policy import SHA256_RE
from depositarai.http_server.app_events import EVENT_SESSION_HEADER
from depositarai.http_server.request_audit import (
    REQUEST_ID_HEADER,
    correlation_headers,
    mark_event,
)
from depositarai.secrets import read_secret
from depositarai.serialization import canonical_json, strict_json
from depositarai.transport.version import (
    CONVERSATION_CONTRACT_VERSION,
    COUNT_PAGE_VERSION,
    COUNT_SELECTION_VERSION,
    EARLIER_SEARCHES_VERSION,
    OLDEST_VERSION,
    PLACE_CHOICES_VERSION,
    PLACE_RELATION_VERSION,
    TURN_LOCALE_VERSION,
)

from .settings import WebSettings

_Reply = TypeVar(
    "_Reply",
    bound=TurnResponse | OverviewResponse | EligibilityReply | DatasetReply,
)
_REPLY_MARGIN_S = 5
TURN_TIMEOUT = TURN_DEADLINE_S + _REPLY_MARGIN_S
OVERVIEW_TIMEOUT = OVERVIEW_DEADLINE_S + _REPLY_MARGIN_S
OVERVIEW_BUDGET = 55
READ_MARGIN_SECONDS = 3
# The first contract with each of these fields.
_FIRST_VERSIONS = {
    "locale": TURN_LOCALE_VERSION,
    "earlier_searches": EARLIER_SEARCHES_VERSION,
    "previous_count": COUNT_PAGE_VERSION,
}


@dataclass
class _TurnBudget:
    end: float
    version: dict[str, Any] | None = None


_budget = ContextVar[_TurnBudget | None]("turn_budget", default=None)


def _timeouts(path: str, deadline: float):
    # The turn's margin belongs to its original allowance. A late snapshot
    # still needs its own margin within the time left.
    read_limit = deadline - READ_MARGIN_SECONDS
    now = monotonic()
    end = now + deadline
    if (budget := _budget.get()) is not None:
        end = min(end, budget.end)
    deadline = end - now
    if deadline <= READ_MARGIN_SECONDS:
        raise UpstreamError()
    if path != "/v1/turn":
        read_limit = deadline - READ_MARGIN_SECONDS
    return end, httpx.Timeout(
        min(read_limit, deadline), connect=min(5, deadline)
    )


@asynccontextmanager
async def turn_budget(seconds: float = TURN_TIMEOUT) -> AsyncIterator[None]:
    """Give all private requests of one website turn the same deadline."""
    if _budget.get() is not None:
        yield
        return
    token = _budget.set(_TurnBudget(monotonic() + seconds))
    try:
        yield
    finally:
        _budget.reset(token)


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
    except ValueError:
        return None


def _overview_matches(
    value: OverviewResponse, stage: Mapping[str, Any] | None
):
    if stage is None:
        return False
    kept = [
        sorted(set(row["sources"]))
        for row in stage["candidates"]
        if row["decision"] in ACCEPTED_OVERVIEW
    ]
    if kept != [sentence.sources for sentence in value.sentences]:
        return False
    expected = cited_datasets(stage["candidates"], len(stage["dataset_ids"]))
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
    if size > turn_response_limit(cards):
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


class UpstreamError(Exception):
    def __init__(
        self, status: int = 503, retry_after: int = 2, *, charged: bool = False
    ):
        self.charged = charged
        self.status, self.retry_after = status, retry_after


def retry_hint(value: str | None):
    """Keep the API's whole-second Retry-After, or use the default."""
    if value is not None and re.fullmatch(r"[1-9][0-9]?", value):
        return int(value)
    return 2


def _has_search_words(payload: Mapping[str, Any], texts: Sequence[str]):
    return any("search_words" in (payload.get(name) or {}) for name in texts)


def _downgrade_edit(payload: dict[str, Any], version: int, group: str):
    edit = payload.get("edit") or {}
    if version <= OLDEST_VERSION:
        payload.pop("earlier_topics", None)
        if group.startswith("file_access_"):
            raise UpstreamError(422)
    # Repeat on the resolved state to keep the saved translations and
    # avoid reinterpreting a saved search as a new question.
    if edit.get("op") == "restore" and version <= OLDEST_VERSION:
        payload["state"] = edit["state"]
        payload["edit"] = {"op": "repeat"}
    elif group == "place_choice":
        request = ConditionEditRequest.model_validate(payload)
        payload["state"] = request.plan().apply(request.state).model_dump()
        payload["edit"] = {"op": "repeat"}
    elif edit.get("op") == "restore":
        payload["edit"] = {
            **edit,
            "state": _older_state(edit["state"], version),
        }
    if "state" in payload:
        payload["state"] = _older_state(payload["state"], version)


def _older_state(state: Mapping[str, Any], version: int):
    # Dropping an active filter would silently broaden the search.
    if version <= OLDEST_VERSION and state.get("file_access"):
        raise UpstreamError(422)
    return {
        key: value for key, value in state.items() if key != "place_choices"
    }


def _admission_headers(
    client: str | None, network: str | None, capture_stages: bool
):
    headers = {TURN_CONTRACT_HEADER: str(CONVERSATION_CONTRACT_VERSION)}
    if client is not None:
        headers[CLIENT_HEADER] = client
    if network is not None:
        headers[NETWORK_HEADER] = network
    if capture_stages:
        headers[STAGE_TRACE_HEADER] = headers[STAGE_METRICS_HEADER] = "1"
    return headers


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

    @turn_budget()
    async def turn(
        self,
        payload: Mapping[str, Any],
        client: str | None = None,
        network: str | None = None,
        session: ScoreCacheSessionKey | None = None,
        *,
        capture_replay: bool = False,
    ):
        """Run one turn with any opaque keys set by the website."""
        headers = {OVERVIEW_PUBLISHER_HEADER: "1"}
        headers.update(_admission_headers(client, network, capture_replay))
        if capture_replay:
            headers[RERANK_REPLAY_HEADER] = "1"
        if session is not None and session.event_session_id is not None:
            headers[EVENT_SESSION_HEADER] = session.event_session_id
        headers.update(self._score_headers(session))
        return await self._post(
            "/v1/turn",
            await self._turn_payload(payload),
            TurnResponse,
            MAX_TURN_DOWNLOAD_BYTES,
            TURN_TIMEOUT,
            admission=headers,
        )

    @staticmethod
    def _score_headers(session: ScoreCacheSessionKey | None):
        if session is None:
            return {}
        return {
            SESSION_HEADER: session.key,
            SESSION_EXPIRY_HEADER: str(session.expires_at_ms),
        }

    async def eligible(self, dataset_ids: Sequence[str]):
        """Tell whether all of these datasets may still be shown.

        :raises UpstreamError: if nobody can tell now
        """
        reply = await self._post(
            "/v1/eligibility",
            {"dataset_ids": dataset_ids},
            EligibilityReply,
            256,
            8,
        )
        if reply.status == "unavailable":
            raise UpstreamError()
        return reply.status == "eligible"

    async def dataset(self, identifier: str):
        """Return the check of a dataset, or None if there is no such one."""
        reply = await self._post(
            "/v1/dataset",
            {"dataset_id": identifier},
            DatasetReply,
            65536,
            8,
            admission=_admission_headers(None, None, False),
        )
        if reply.status == "unavailable":
            raise UpstreamError()
        return reply.check

    @turn_budget(OVERVIEW_TIMEOUT)
    async def overview(
        self,
        payload: Mapping[str, Any],
        *,
        capture_stages: bool = False,
        on_dispatch: Callable[[], None] | None = None,
        client: str | None = None,
        network: str | None = None,
    ):
        headers = _admission_headers(client, network, capture_stages)
        if (
            "place" in payload
            and await self._contract() < PLACE_RELATION_VERSION
        ):
            payload = {
                key: value for key, value in payload.items() if key != "place"
            }
        if on_dispatch is not None:
            on_dispatch()
        return await self._post(
            "/v1/overview",
            payload,
            OverviewResponse,
            MAX_OVERVIEW_RESPONSE_BYTES,
            OVERVIEW_TIMEOUT,
            admission=headers,
        )

    async def _version(self) -> dict[str, Any]:
        """Read what the serving API says about itself."""
        raw, response = await self._exchange("/v1/version", None, 65536, 8)
        try:
            value = strict_json(bytes(raw))
            if response.status_code != 200 or not isinstance(value, dict):
                raise ValueError("invalid version reply")
        except ValueError:
            raise UpstreamError() from None
        return value

    async def _contract(self):
        budget = _budget.get()
        info = budget.version if budget is not None else None
        if info is None:
            info = await self._version()
        version = info.get("conversation_contract_version")
        return version if type(version) is int else OLDEST_VERSION

    async def _turn_payload(self, payload: Mapping[str, Any]):
        """Leave out what an API of the previous release would refuse."""
        edit = payload.get("edit") or {}
        state = payload.get("state") or {}
        value = edit.get("value") or {}
        group = edit.get("group") or value.get("group", "")
        texts = ("retrieval_text", "previous_search")
        # Both came with one contract. An older API would rank the count,
        # and search the whole years of the period.
        newest = any((payload.get("count_selection"), value.get("period")))
        if not (
            newest
            or payload.get("previous_count")
            or payload.get("locale")
            or payload.get("earlier_topics")
            or payload.get("earlier_searches")
            or state.get("place_choices")
            or state.get("file_access")
            or edit.get("op") == "restore"
            or group == "place_choice"
            or group.startswith("file_access_")
            or _has_search_words(payload, texts)
        ):
            return payload
        version = await self._contract()
        if version < COUNT_SELECTION_VERSION and newest:
            raise UpstreamError(422)
        old = {
            name: value
            for name, value in payload.items()
            if version >= _FIRST_VERSIONS.get(name, 0)
        }
        if version < COUNT_PAGE_VERSION:
            downgrade_count(old)
        if version >= TURN_LOCALE_VERSION:
            return old
        for name in texts:
            if name in old and old[name] is not None:
                old[name] = dict(old[name])
                old[name].pop("search_words", None)
        if version < PLACE_CHOICES_VERSION:
            _downgrade_edit(old, version, group)
        return old

    async def catalog_snapshot(self) -> tuple[str, str] | None:
        """Name the catalog and the withdrawals that a reply was made from."""
        try:
            version = await self._version()
            if (budget := _budget.get()) is not None:
                budget.version = version
            manifest = version["catalog_manifest_sha256"]
            withdrawals = version["eligibility"]["sha256"]
            for digest in (manifest, withdrawals):
                if not SHA256_RE.fullmatch(digest):
                    return None
        except (KeyError, TypeError, UpstreamError):
            return None
        else:
            return manifest, withdrawals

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
        raw, response = await self._exchange(
            path, payload, limit, deadline, admission
        )
        try:
            value = _upstream_value(raw, model, admission)
            if isinstance(value, OverviewResponse):
                value._sentence_counts = _overview_counts(
                    response.headers.get(OVERVIEW_COUNTS_HEADER)
                )
            if (response.status_code == 503) != (
                value.status == "unavailable"
            ):
                raise ValueError("upstream status mismatch")
        except ValueError:
            raise UpstreamError() from None
        else:
            return value

    async def _exchange(
        self,
        path: str,
        payload: Mapping[str, Any] | None,
        limit: int,
        deadline: float,
        admission: Mapping[str, str] | None = None,
    ):
        end, timeout = _timeouts(path, deadline)
        try:
            async with asyncio.timeout(end - monotonic()):
                async with httpx.AsyncClient(
                    verify=self.tls_context,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=timeout,
                ) as client:
                    headers = {
                        **(admission or {}),
                        **correlation_headers(),
                        "Authorization": "Bearer "
                        + read_secret(self.settings.key_file),
                    }
                    if path in {"/v1/turn", "/v1/overview"}:
                        remaining = end - monotonic() - READ_MARGIN_SECONDS
                        # The API refuses a zero, so whole ones count.
                        if (milliseconds := int(remaining * 1000)) <= 0:
                            raise UpstreamError()
                        headers[REMAINING_MS_HEADER] = str(milliseconds)
                    async with client.stream(
                        "GET" if payload is None else "POST",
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
                                charged=response.headers.get(CHARGED_HEADER)
                                == "1",
                            )
                        if (
                            response.status_code == 422
                            and payload
                            and "edit" in payload
                        ):
                            raise UpstreamError(422)
                        if response.status_code not in {200, 503}:
                            raise UpstreamError()
                        if (
                            response.status_code == 503
                            and REQUEST_ID_HEADER not in response.headers
                        ):
                            mark_event("upstream_503")
                        raw = bytearray()
                        # HTTPX annotates its generator as AsyncIterator,
                        # which omits aclose().
                        blocks = cast(
                            AsyncGenerator[bytes], response.aiter_bytes()
                        )
                        async with aclosing(blocks):
                            async for block in blocks:
                                raw.extend(block)
                                if len(raw) > limit:
                                    raise ValueError("upstream response limit")
                    return raw, response
        except (httpx.HTTPError, TimeoutError, ValueError, OSError):
            raise UpstreamError() from None
