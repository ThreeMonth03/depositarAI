"""Private release sessions with absolute expiry and fenced Redis commits."""

import hashlib
import hmac
import secrets
import zlib
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Annotated

from pydantic import Field
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError, ResponseError

from search.api.conversation.condition_edits import ConditionChoice
from search.api.conversation.decisions import PlaceAnchor
from search.api.conversation.file_edits import MAX_FORMAT_VALUES
from search.api.conversation.planner_models import ClarificationOptions
from search.api.conversation.public_replies import OverviewRequest
from search.api.conversation.wire_types import DatasetId, SearchState
from search.api.retrieval.schemas import (
    CatalogConditions,
    FormatCondition,
    RetrievalText,
)
from search.api.shared.schemas import Feedback, StrictModel
from search.catalog.policy import CATALOG_FIELDS
from search.http.abuse import mark_event
from search.planning.conditions import PLACE_KEY
from search.serialization import canonical_json, strict_json
from search.web.session_limits import (
    MAX_SESSION_STATE_BYTES,
    MAX_SNAPSHOT_BYTES,
    MAX_TURN_ATTEMPTS,
    SESSION_CAPACITY,
    SNAPSHOT_CAPACITY,
    SNAPSHOT_TTL_SECONDS,
)
from search.web.sessions import (
    ROLLBACK_FORMATS,
    TRACE_VISITOR_WINDOW,
    CommittedTurn,
    Session,
    SessionError,
    Sessions,
)

KEY_PREFIX = "depositar:session:"
SCHEMA = 2
CHOICE_SCHEMA = 3
CATALOG_SCHEMA = 4
SNAPSHOT_QUEUE = KEY_PREFIX + "snapshots"
# A single durable allocator keeps reset and session creation ordered. Each
# live session's generation has the same expiry as its session record.
CACHE_GENERATION = KEY_PREFIX + "cache-generation"
TRACE_VISITORS = KEY_PREFIX + "trace-visitors"
# The turn client caps upstream JSON at 1 MiB. Leave room for the BFF envelope
# while also bounding allocations when replaying a compressed snapshot.
MAX_SNAPSHOT_JSON_BYTES = 2 * 1024**2
# Longer than the BFF's upstream turn deadline. An abandoned turn releases
# its claim after this interval, and only the current claimant can commit.
TURN_LEASE_SECONDS = 150
CAS_ATTEMPTS = 4

_CREATE = """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local expiry = ms + tonumber(ARGV[2])
if redis.call('GET', KEYS[1]) then return 2 end
for i = 4, #KEYS do
    redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', ms)
    if redis.call('ZCARD', KEYS[i]) >= tonumber(ARGV[i - 1]) then
        return 0
    end
end
local generation = redis.call('GET', KEYS[2]) or '0'
redis.call('SET', KEYS[3], generation, 'PXAT', expiry)
for i = 4, #KEYS do
    redis.call('ZADD', KEYS[i], expiry, KEYS[1])
    redis.call('PEXPIREAT', KEYS[i], expiry, 'NX')
    redis.call('PEXPIREAT', KEYS[i], expiry, 'GT')
end
redis.call('SET', KEYS[1], ARGV[1], 'PXAT', expiry)
return {generation, expiry}
"""

_CLAIM_TRACE_SLOT = """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local expiry = ms + tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ms)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then return 0 end
local claimed = redis.call('ZADD', KEYS[1], 'NX', expiry, ARGV[1])
if claimed == 1 then
    redis.call('PEXPIREAT', KEYS[1], expiry, 'NX')
    redis.call('PEXPIREAT', KEYS[1], expiry, 'GT')
end
return claimed
"""

_EXPIRY = """
local function expires_at(key)
    local now = redis.call('TIME')
    local ms = now[1] * 1000 + math.floor(now[2] / 1000)
    return ms + redis.call('PTTL', key)
end
"""

# Keep admission history beside the schema-2 record so an older release can
# still read it. Checking the version and taking the lease happen together.
_CLAIM = (
    _EXPIRY
    + """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then return 0 end
if redis.call('GET', KEYS[2]) then return 2 end
if ARGV[5] ~= '' then
    local prefix = ARGV[4] .. ':'
    local seen = redis.call('GET', KEYS[4]) or ''
    if string.sub(seen, 1, #prefix) ~= prefix then seen = prefix end
    if string.find(seen, ':' .. ARGV[5] .. ':', 1, true) then return 3 end
    if ARGV[7] == '1' then
        if #seen - #prefix >= 33 * tonumber(ARGV[6]) then return 4 end
        redis.call('SET', KEYS[4], seen .. ARGV[5] .. ':', 'PX', ttl)
    end
end
redis.call('SET', KEYS[2], ARGV[2], 'PX', math.min(ttl, tonumber(ARGV[3])))
-- A session created before generation tracking starts at generation zero.
return {redis.call('GET', KEYS[3]) or '0', expires_at(KEYS[1])}
"""
)

_UPDATE = """
if ARGV[3] ~= '' and redis.call('GET', KEYS[2]) ~= ARGV[3] then
    return -1
end
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if KEYS[3] then
    local ttl = redis.call('PTTL', KEYS[1])
    if ttl <= 0 then return 0 end
    if ARGV[4] == '' then
        redis.call('DEL', KEYS[3])
    else
        redis.call('SET', KEYS[3], ARGV[4], 'PX', ttl)
    end
    if KEYS[5] then
        if ARGV[5] == '' then
            redis.call('DEL', KEYS[5], KEYS[6])
        else
            redis.call('SET', KEYS[5], ARGV[5], 'PX', ttl)
            redis.call('SET', KEYS[6], ARGV[6], 'PX', ttl)
        end
    end
    if KEYS[7] then
        if ARGV[7] == '' then
            redis.call('DEL', KEYS[7])
        else
            redis.call('SET', KEYS[7], ARGV[7], 'PX', ttl)
        end
    end
    if KEYS[8] then
        if ARGV[8] == '' then
            redis.call('DEL', KEYS[8])
        else
            redis.call('SET', KEYS[8], ARGV[8], 'PX', ttl)
        end
    end
end
redis.call('SET', KEYS[1], ARGV[2], 'XX', 'KEEPTTL')
if KEYS[4] then redis.call('DEL', KEYS[4]) end
return 1
"""

_RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return end
if ARGV[2] ~= '' then
    local seen = redis.call('GET', KEYS[2])
    local suffix = ':' .. ARGV[2] .. ':'
    if seen and string.sub(seen, -#suffix) == suffix then
        local previous = string.sub(seen, 1, -#suffix)
        if previous == ARGV[3] .. ':' then
            redis.call('DEL', KEYS[2])
        else
            redis.call('SET', KEYS[2], previous, 'XX', 'KEEPTTL')
        end
    end
end
redis.call('DEL', KEYS[1])
"""

_READ_TURN = """
return {
    redis.call('GET', KEYS[1]),
    redis.call('GET', KEYS[2]),
    redis.call('GET', KEYS[3]),
    redis.call('GET', KEYS[4]),
    KEYS[5] and redis.call('GET', KEYS[5]) or false,
    KEYS[6] and redis.call('GET', KEYS[6]) or false,
    KEYS[7] and redis.call('GET', KEYS[7]) or false
}
"""

_READ_STATE = """
local catalog = redis.call('GET', KEYS[2])
return {
    redis.call('GET', KEYS[1]),
    catalog,
    catalog and redis.call('GET', KEYS[3]) or false
}
"""

_DISCARD_CATALOG = """
if redis.call('GET', KEYS[1]) == ARGV[1]
    and redis.call('GET', KEYS[2]) == ARGV[2]
    and (redis.call('GET', KEYS[3]) or '') == ARGV[3] then
    redis.call('DEL', KEYS[2], KEYS[3])
end
"""

_SAVE_SNAPSHOT = """
local ttl = math.min(redis.call('PTTL', KEYS[1]), tonumber(ARGV[3]))
if ttl <= 0 or redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
while redis.call('LLEN', KEYS[3]) >= tonumber(ARGV[4]) do
    redis.call('DEL', redis.call('RPOP', KEYS[3]))
end
-- Reserve a slot first so even an error in SET cannot leave an uncounted key.
redis.call('LPUSH', KEYS[3], KEYS[4])
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
redis.call('PEXPIREAT', KEYS[3], ms + tonumber(ARGV[3]))
redis.call('SET', KEYS[4], ARGV[2], 'PX', ttl)
return 1
"""

_CLEAR = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if ARGV[2] == '1' and redis.call('GET', KEYS[2]) then return 2 end
-- Revoke first. Redis can reject an allocating first write at maxmemory,
-- and an error advancing the generation must leave the token revoked.
redis.call('DEL',
    KEYS[1], KEYS[2], KEYS[3], KEYS[5], KEYS[6], KEYS[7], KEYS[8], KEYS[9],
    KEYS[10], KEYS[11])
for i = 12, #KEYS do
    redis.call('ZREM', KEYS[i], KEYS[1])
end
local generation = redis.call('GET', KEYS[4]) or '0'
redis.call('SET', KEYS[4], string.format('%.0f', tonumber(generation) + 1))
return 1
"""

_SAVE_FEEDBACK = """
local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then return false end
local choices = cjson.decode(redis.call('GET', KEYS[2]) or '{}')
local previous = choices[ARGV[1]] or ''
if previous ~= ARGV[2] then
    choices[ARGV[1]] = ARGV[2]
    redis.call('SET', KEYS[2], cjson.encode(choices), 'PX', ttl)
end
return previous
"""


Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
TurnId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class _RecordIdentity(StrictModel):
    owner: Digest | None
    network: Digest | None


class _Record(_RecordIdentity):
    schema_version: int
    state: SearchState
    pending: str | None = Field(max_length=512)
    pending_choice: ClarificationOptions | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    condition_choices: list[ConditionChoice] = Field(
        default_factory=list,
        max_length=MAX_FORMAT_VALUES,
        exclude_if=lambda value: not value,
    )
    version: int = Field(ge=0, le=20)
    overview: OverviewRequest | None
    overview_version: int | None
    client: TurnId
    last_attempt: TurnId | None
    snapshot_id: TurnId | None


class _PreviousResults(StrictModel):
    version: int
    successful: bool
    dataset_ids: tuple[DatasetId, ...] = Field(max_length=20)
    focused_dataset_id: DatasetId | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    record_question: str | None = Field(
        default=None, max_length=512, exclude_if=lambda value: value is None
    )


def _previous_results(session, raw):
    if raw == str(session.version).encode():
        session.has_previous_results = True
    elif raw and raw.startswith(b"{"):
        try:
            previous = _PreviousResults.model_validate_json(raw)
        except ValueError:
            return
        if previous.version == session.version:
            session.has_previous_results = previous.successful
            session.previous_dataset_ids = previous.dataset_ids
            session.focused_dataset_id = previous.focused_dataset_id
            session.record_question = previous.record_question


def _encode_previous_results(session):
    if session.previous_dataset_ids:
        return _PreviousResults(
            version=session.version,
            successful=session.has_previous_results,
            dataset_ids=session.previous_dataset_ids,
            focused_dataset_id=session.focused_dataset_id,
            record_question=session.record_question,
        ).model_dump_json()
    return str(session.version) if session.has_previous_results else ""


class _TurnMetadata(StrictModel):
    version: int = Field(ge=1, le=20)
    retrieval_text: RetrievalText | None
    condition_choices: list[ConditionChoice] = Field(
        max_length=MAX_FORMAT_VALUES
    )


class _CatalogState(CatalogConditions):
    client: TurnId
    version: int = Field(ge=1, le=20)
    generation: TurnId
    commit_id: TurnId
    visible_digest: Digest
    place: Annotated[str, Field(pattern=PLACE_KEY)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    place_anchor: PlaceAnchor | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    formats: FormatCondition | None = None
    condition_choices: list[ConditionChoice] = Field(
        default_factory=list, max_length=MAX_FORMAT_VALUES
    )


def _legacy_formats(formats):
    if formats is None:
        return None
    include = [name for name in formats.include if name in ROLLBACK_FORMATS]
    exclude = [name for name in formats.exclude if name in ROLLBACK_FORMATS]
    if not include and not exclude:
        return None
    return FormatCondition(mode=formats.mode, include=include, exclude=exclude)


def _legacy_choices(choices):
    return [choice for choice in choices if choice.format in ROLLBACK_FORMATS]


def _visible_digest(state):
    # Bind the old writer's condition projection, independent of topic text
    # and metadata such as a consumed overview.
    conditions = state.model_dump(
        mode="json",
        include={"time", "formats", "extensions", "unapplied_time"},
    )
    return hashlib.sha256(canonical_json(conditions)).hexdigest()


def _encode_catalog(session, claim, generation):
    state = session.state
    facets = {
        field: group
        for field in CATALOG_FIELDS
        if (group := getattr(state, field)) is not None
    }
    formats = state.formats
    if formats == _legacy_formats(formats):
        formats = None
    choices = session.condition_choices
    if len(choices) == len(_legacy_choices(choices)):
        choices = []
    if not (facets or formats or choices or state.place or state.place_anchor):
        return b""
    return (
        _CatalogState(
            client=session.client,
            version=session.version,
            generation=generation,
            commit_id=claim,
            visible_digest=_visible_digest(_legacy_state(state)),
            place=state.place,
            place_anchor=state.place_anchor,
            formats=formats,
            condition_choices=choices,
            **facets,
        )
        .model_dump_json()
        .encode()
    )


def _restore_catalog(session, raw, generation):
    try:
        extra = _CatalogState.model_validate(strict_json(raw))
    except (ValueError, TypeError, RecursionError):
        return False
    if (
        extra.client != session.client
        or extra.generation.encode() != generation
        or extra.version != session.version
        or extra.commit_id != session.snapshot_id
        or extra.visible_digest != _visible_digest(session.state)
    ):
        return False
    additions = {
        field: getattr(extra, field)
        for field in (*CATALOG_FIELDS, "place", "place_anchor")
    }
    if extra.formats is not None:
        additions["formats"] = extra.formats
    session.state = session.state.model_copy(update=additions)
    session.topic_generation = extra.generation
    if extra.condition_choices:
        session.condition_choices = extra.condition_choices
    return True


def _encode_metadata(session):
    choices = _legacy_choices(session.condition_choices)
    text = session.retrieval_text
    if text is None and not choices:
        return b""
    return (
        _TurnMetadata(
            version=session.version,
            retrieval_text=text,
            condition_choices=choices,
        )
        .model_dump_json()
        .encode()
    )


def _restore_metadata(session, raw):
    if raw is None:
        return
    try:
        metadata = _TurnMetadata.model_validate(strict_json(raw))
    except (ValueError, TypeError, RecursionError):
        raise SessionError(410, "session_expired") from None
    if metadata.version == session.version:
        session.retrieval_text = metadata.retrieval_text
        session.condition_choices = metadata.condition_choices


def _legacy_state(state):
    return state.model_copy(
        update={
            **dict.fromkeys((*CATALOG_FIELDS, "place", "place_anchor")),
            "formats": _legacy_formats(state.formats),
        }
    )


def _encode_overview_sources(session):
    overview = session.overview
    if overview is None or overview.confirmed_sources is None:
        return b""
    return canonical_json(
        [session.overview_version, overview.confirmed_sources]
    )


def _restore_overview_sources(session, raw):
    if raw is None:
        return
    version, sources = strict_json(raw)
    if version == session.overview_version:
        session.overview = OverviewRequest.model_validate(
            {**session.overview.model_dump(), "confirmed_sources": sources}
        )


def _encode(session, *, preserve_schema_4=False):
    schema = CHOICE_SCHEMA if session.pending_choice else SCHEMA
    state = _legacy_state(session.state)
    choices = _legacy_choices(session.condition_choices)
    if preserve_schema_4 and state != session.state:
        schema, state, choices = (
            CATALOG_SCHEMA,
            session.state,
            session.condition_choices,
        )
    value = (
        _Record(
            schema_version=schema,
            owner=session.owner,
            network=session.network,
            state=state,
            pending=session.pending,
            pending_choice=session.pending_choice,
            condition_choices=choices,
            version=session.version,
            overview=session.overview,
            overview_version=session.overview_version,
            client=session.client,
            last_attempt=session.last_attempt,
            snapshot_id=session.snapshot_id,
        )
        # Older BFFs can still read the record during a gateway rollback.
        .model_dump_json(exclude={"overview": {"confirmed_sources"}})
        .encode()
    )
    if len(value) > MAX_SESSION_STATE_BYTES:
        raise ValueError("session state exceeds its reserved size")
    return value


def _decode(raw):
    try:
        record = _Record.model_validate(strict_json(raw))
        expected = CHOICE_SCHEMA if record.pending_choice else SCHEMA
        # A previous writer stored the extended state in the primary record.
        if _legacy_state(record.state) != record.state:
            expected = CATALOG_SCHEMA
        if record.schema_version != expected:
            raise ValueError("incompatible session schema")
        value = {key: item for key, item in record if key != "schema_version"}
        return Session(expires=0, **value)
    except (ValueError, TypeError, RecursionError):
        raise SessionError(410, "session_expired") from None


class RedisSessions(Sessions):
    """Share committed private-release sessions between BFF processes.

    Redis owns expiry and admission indexes. Compare-and-set updates keep
    overview consumption independent of a running turn. Turn claim IDs
    fence late workers, including after expiry, reset or lease loss.
    """

    def __init__(
        self,
        host,
        password,
        *,
        port=6379,
        trace_allowance_key: bytes | None = None,
        **limits,
    ):
        super().__init__(**limits)
        if self.capacity > SESSION_CAPACITY:
            raise ValueError("session capacity exceeds the Redis reservation")
        self._client_secret = password.encode("ascii")
        self._trace_allowance_key = trace_allowance_key
        self.redis = Redis(
            host=host,
            port=port,
            username="sessions",
            password=password,
            protocol=2,
            socket_connect_timeout=2,
            socket_timeout=2,
            retry=Retry(NoBackoff(), 0),
            max_connections=32,
        )

    async def _call(self, *command, rejected_code="session_store_unavailable"):
        try:
            return await self.redis.execute_command(*command)
        except RedisError as error:
            code = (
                rejected_code
                if isinstance(error, ResponseError)
                else "session_store_unavailable"
            )
            raise SessionError(503, code) from None

    async def _script(
        self, script, keys, *args, rejected_code="session_store_unavailable"
    ):
        return await self._call(
            "EVAL",
            script,
            len(keys),
            *keys,
            *args,
            rejected_code=rejected_code,
        )

    @staticmethod
    def _key(token):
        digest = hashlib.sha256(token.encode("latin-1")).hexdigest()
        return KEY_PREFIX + "record:" + digest

    def _identity(self, owner):
        return None if owner is None else self._digest("identity:" + owner)

    def _indexes(self, session):
        indexes = {KEY_PREFIX + "live": self.capacity}
        if session.owner is not None:
            indexes[KEY_PREFIX + "owner:" + session.owner] = (
                self.owner_capacity
            )
        if session.network is not None:
            indexes[KEY_PREFIX + "network:" + session.network] = (
                self.network_capacity
            )
        return indexes

    @property
    def has_persistent_trace_allowances(self):
        return self._trace_allowance_key is not None

    def _trace_digest(self, value):
        key = self._trace_allowance_key
        if key is None:
            raise SessionError(503, "capture_unavailable")
        return hmac.digest(key, value.encode("ascii"), "sha256").hex()

    @property
    def trace_allowance_index(self):
        # Rotation starts an empty window, even when the old index was full.
        return TRACE_VISITORS + ":" + self._trace_digest("allowance-index")

    async def claim_trace_slot(self, network: str) -> bool:
        """Claim one public recording per source network per 24 hours."""
        if not self.has_persistent_trace_allowances:
            raise SessionError(503, "capture_unavailable")
        return (
            await self._script(
                _CLAIM_TRACE_SLOT,
                [self.trace_allowance_index],
                self._trace_digest("trace-visitor:" + network),
                TRACE_VISITOR_WINDOW * 1000,
                SESSION_CAPACITY,
                rejected_code="capture_unavailable",
            )
            == 1
        )

    async def open(self, owner, *, network=None, capture=False, **_options):
        if capture:
            raise SessionError(503, "capture_unavailable")
        session = Session(
            expires=0,
            owner=self._identity(owner),
            network=None
            if network is None
            else self._digest("cap:" + network),
        )
        indexes = self._indexes(session)
        for _ in range(CAS_ATTEMPTS):
            token = secrets.token_urlsafe(32)
            key = self._key(token)
            result = await self._script(
                _CREATE,
                [key, CACHE_GENERATION, key + ":cache-generation", *indexes],
                _encode(session),
                self.ttl * 1000,
                *indexes.values(),
            )
            if result == 0:
                raise SessionError(429, "session_capacity")
            if isinstance(result, list):
                session.cache_generation = int(result[0])
                session.expires_at_ms = result[1]
                return token, session
        raise SessionError(503, "session_store_unavailable")

    def _owned(self, raw, owner):
        if raw is not None:
            session = _decode(raw)
            if session.owner == self._identity(owner):
                return session
        raise SessionError(410, "session_expired")

    async def _load(self, key, owner):
        raw = await self._call("GET", key)
        return raw, self._owned(raw, owner)

    async def read(self, token, owner):
        key = self._key(token)
        record = await self._script(
            _READ_STATE, [key, key + ":catalog", key + ":catalog-generation"]
        )
        if record is None:
            raise SessionError(503, "session_store_unavailable")
        raw, extra, generation = record
        session = self._owned(raw, owner)
        await self._load_catalog(key, raw, session, extra, generation)
        return session

    async def save_feedback(self, token, _session, feedback: Feedback):
        # Keep older session records readable. The script shares their expiry
        # and serializes concurrent updates, retries and resets.
        key = self._key(token)
        previous = await self._script(
            _SAVE_FEEDBACK,
            [key, key + ":feedback"],
            feedback.target,
            feedback.action,
        )
        if previous is None:
            raise SessionError(410, "session_expired")
        return previous.decode("ascii") or None

    async def _load_catalog(self, key, raw, session, extra, generation):
        if extra is None or _restore_catalog(session, extra, generation):
            return
        mark_event("rollback_conditions_omitted")
        # A concurrent turn may have committed a valid replacement.
        try:
            await self._script(
                _DISCARD_CATALOG,
                [key, key + ":catalog", key + ":catalog-generation"],
                raw,
                extra,
                generation or b"",
            )
        except SessionError:
            # The legacy state is already usable if optional cleanup fails.
            pass

    async def _load_turn(self, key, owner):
        record = await self._script(
            _READ_TURN,
            [
                key,
                key + ":turn",
                key + ":metadata",
                key + ":attempts",
                key + ":catalog",
                key + ":catalog-generation",
                key + ":previous-results",
            ],
        )
        if record is None:
            raise SessionError(503, "session_store_unavailable")
        raw, claim, metadata, attempts, extra, generation, previous = record
        session = self._owned(raw, owner)
        _restore_metadata(session, metadata)
        _previous_results(session, previous)
        await self._load_catalog(key, raw, session, extra, generation)
        return raw, session, claim, attempts

    async def reconcile(self, token, owner, version, attempts):
        key = self._key(token)
        _, session, claim, ledger = await self._load_turn(key, owner)
        seen_version, *seen = (ledger or b"").decode("ascii").split(":")
        status = session.reconcile(
            version,
            attempts,
            busy=claim is not None,
            admitted_attempts=seen if seen_version == str(version) else (),
        )
        if status != "committed" or session.snapshot_id is None:
            return session, status, None
        reply = await self._read_snapshot(key, session.snapshot_id)
        if reply is None and claim == session.snapshot_id.encode():
            # The state is durable. Give the committing worker time to
            # publish the optional snapshot before reporting it missing.
            raise SessionError(429, "busy")
        if reply is not None and reply.result.get("state") != (
            session.state.model_dump()
        ):
            # A replay must agree with the state that passed rollback checks.
            reply = None
        return session, status, reply

    @staticmethod
    def _snapshot_key(key, snapshot_id):
        return f"{key}:reply:{snapshot_id}"

    async def _read_snapshot(self, key, snapshot_id):
        try:
            raw = await self._call("GET", self._snapshot_key(key, snapshot_id))
            if raw is None or len(raw) > MAX_SNAPSHOT_BYTES:
                return None
            stream = zlib.decompressobj()
            data = stream.decompress(raw, MAX_SNAPSHOT_JSON_BYTES + 1)
            if (
                not stream.eof
                or stream.unused_data
                or len(data) > MAX_SNAPSHOT_JSON_BYTES
            ):
                return None
            return CommittedTurn.model_validate(strict_json(data))
        except (SessionError, ValueError, RecursionError, zlib.error):
            return None

    async def _save_snapshot(self, key, reply, claim):
        if reply is None:
            return
        try:
            raw = reply.model_dump_json().encode()
            if len(raw) > MAX_SNAPSHOT_JSON_BYTES:
                return
            packed = zlib.compress(raw, level=1)
            if len(packed) > MAX_SNAPSHOT_BYTES:
                return
            await self._script(
                _SAVE_SNAPSHOT,
                [
                    key,
                    key + ":turn",
                    SNAPSHOT_QUEUE,
                    self._snapshot_key(key, claim),
                ],
                claim,
                packed,
                SNAPSHOT_TTL_SECONDS * 1000,
                SNAPSHOT_CAPACITY,
            )
        except (SessionError, ValueError, RecursionError, zlib.error):
            pass

    async def _read_identity(self, key, owner):
        raw = await self._call("GET", key)
        if raw is None:
            return None
        # Owner and network form the stable envelope even when the state
        # schema changes, so reset also revokes tokens from older releases.
        try:
            value = strict_json(raw)
            identity = _RecordIdentity(
                owner=value["owner"], network=value["network"]
            )
        except (ValueError, TypeError, KeyError, RecursionError):
            return None
        if identity.owner == self._identity(owner):
            return raw, Session(expires=0, **identity.model_dump())
        return None

    async def clear(self, token, owner, withdraw):
        key = self._key(token)
        for _ in range(CAS_ATTEMPTS):
            found = await self._read_identity(key, owner)
            if found is None:
                return None
            raw, session = found
            status = await self._script(
                _CLEAR,
                [
                    key,
                    key + ":turn",
                    key + ":metadata",
                    CACHE_GENERATION,
                    key + ":cache-generation",
                    key + ":attempts",
                    key + ":catalog",
                    key + ":catalog-generation",
                    key + ":previous-results",
                    key + ":overview-sources",
                    key + ":feedback",
                    *self._indexes(session),
                ],
                raw,
                "1" if owner is not None else "0",
            )
            if status == 2:
                raise SessionError(429, "session_busy")
            if status == 1:
                return withdraw(session)
        raise SessionError(409, "session_changed")

    async def _claim(
        self, key, owner, version, claim, attempt, protect_attempt
    ):
        for _ in range(CAS_ATTEMPTS):
            raw, session, _, _ = await self._load_turn(key, owner)
            self.check_turn(session, version)
            result = await self._script(
                _CLAIM,
                [
                    key,
                    key + ":turn",
                    key + ":cache-generation",
                    key + ":attempts",
                ],
                raw,
                claim,
                TURN_LEASE_SECONDS * 1000,
                version,
                attempt or "",
                MAX_TURN_ATTEMPTS,
                int(protect_attempt),
            )
            if result == 2:
                raise SessionError(429, "session_busy")
            if result == 3:
                raise SessionError(409, "attempt_failed")
            if result == 4:
                raise SessionError(409, "attempt_capacity")
            if isinstance(result, list):
                session.cache_generation = int(result[0])
                session.expires_at_ms = result[1]
                return session
        raise SessionError(409, "session_changed")

    async def _update(self, key, raw, value, claim=""):
        generation = value.topic_generation or claim
        catalog_state = (
            _encode_catalog(value, claim, generation) if claim else b""
        )
        # Use the existing commit ID to bind the sidecar to this record,
        # including turns that did not opt into a browser replay snapshot.
        record = _encode(
            replace(
                value,
                condition_choices=[],
                snapshot_id=claim if catalog_state else value.snapshot_id,
            )
            if claim
            else value,
            preserve_schema_4=not claim,
        )
        keys, args = [key, key + ":turn"], [raw, record, claim]
        if claim:
            # The metadata follows the same lease, version and expiry
            # as the record.
            metadata = _encode_metadata(value)
            generation = generation if catalog_state else ""
            # Bind to the committed version so an older writer can advance
            # the session without either consuming or refreshing this proof.
            previous = _encode_previous_results(value)
            overview_sources = _encode_overview_sources(value)
            if (
                len(record)
                + len(metadata)
                + len(catalog_state)
                + len(generation)
                + len(previous)
                + len(overview_sources)
                > MAX_SESSION_STATE_BYTES
            ):
                raise ValueError("session state exceeds its reserved size")
            keys.extend(
                [
                    key + ":metadata",
                    key + ":attempts",
                    key + ":catalog",
                    key + ":catalog-generation",
                    key + ":previous-results",
                    key + ":overview-sources",
                ]
            )
            args.extend(
                [
                    metadata,
                    catalog_state,
                    generation,
                    previous,
                    overview_sources,
                ]
            )
        return await self._script(_UPDATE, keys, *args)

    async def _commit(self, key, owner, version, session, claim):
        # Only the new version can authorize an overview and its sources.
        if session.overview_version != session.version:
            session.clear_overview()
        for _ in range(CAS_ATTEMPTS):
            raw, latest = await self._load(key, owner)
            if latest.version != version:
                break
            status = await self._update(key, raw, session, claim)
            if status == -1:
                break
            if status == 1:
                return
        raise SessionError(409, "session_changed")

    @asynccontextmanager
    async def turn(
        self, token, version, owner, *, attempt=None, protect_attempt=True
    ):
        key, claim = self._key(token), secrets.token_hex(16)
        session = await self._claim(
            key, owner, version, claim, attempt, protect_attempt
        )
        committed = False
        try:
            yield session
            if session.version != version:
                session.snapshot_id = claim if session.last_turn else None
                await self._commit(key, owner, version, session, claim)
                committed = True
                await self._save_snapshot(key, session.last_turn, claim)
        finally:
            try:
                await self._script(
                    _RELEASE,
                    [key + ":turn", key + ":attempts"],
                    claim,
                    attempt
                    if session.upstream_busy and protect_attempt and attempt
                    else "",
                    version,
                )
            except SessionError:
                if not committed:
                    raise

    async def _take_overview(self, key, owner, version):
        for _ in range(CAS_ATTEMPTS):
            raw, session = await self._load(key, owner)
            if not session.can_overview(version):
                break
            sources = await self._call("GET", key + ":overview-sources")
            _restore_overview_sources(session, sources)
            if await self._update(key, raw, replace(session, overview=None)):
                return session
        raise SessionError(409, "overview_unavailable")

    async def _restore_overview(self, key, owner, session):
        raw, latest = await self._load(key, owner)
        if (
            latest.version
            == latest.overview_version
            == session.overview_version
            and latest.overview is None
        ):
            await self._update(
                key, raw, replace(latest, overview=session.overview)
            )

    @asynccontextmanager
    async def overview(self, token, owner, version):
        key = self._key(token)
        session = await self._take_overview(key, owner, version)
        yield session
        # The upstream only leaves this populated when it refused admission.
        if session.overview is not None:
            await self._restore_overview(key, owner, session)

    async def check(self):
        mark_event("redis_health")
        await self._call("PING")

    async def close(self):
        await self.redis.aclose()
