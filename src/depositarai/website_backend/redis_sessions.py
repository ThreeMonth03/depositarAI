"""Private release sessions with absolute expiry and fenced Redis commits."""

import asyncio
import hashlib
import hmac
import secrets
import zlib
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError, ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from depositarai.api.shared.schemas import Feedback
from depositarai.http_server.request_audit import join_cleanup, mark_event
from depositarai.serialization import strict_json
from depositarai.website_backend.public_models import ErrorCode
from depositarai.website_backend.session_limits import (
    MAX_EXTENSIONS,
    MAX_SNAPSHOT_BYTES,
    MAX_TURN_ATTEMPTS,
    SESSION_CAPACITY,
    SNAPSHOT_CAPACITY,
    SNAPSHOT_TTL_SECONDS,
    WARNING_SECONDS,
)
from depositarai.website_backend.sessions import (
    SESSION_FIELDS,
    TRACE_VISITOR_WINDOW,
    RecordIdentity,
    RedisRecord,
    SavedReply,
    Session,
    SessionError,
    Sessions,
    encode_session,
)

KEY_PREFIX = "depositar:session:"
# Evict the oldest saved reply first when the replay queue fills.
SNAPSHOT_QUEUE = KEY_PREFIX + "snapshots"
# A single durable allocator keeps reset and session creation ordered. Each
# live session's generation has the same expiry as its session record.
CACHE_GENERATION = KEY_PREFIX + "cache-generation"
# Limit shared recordings to one per source network every 24 hours.
TRACE_VISITORS = KEY_PREFIX + "trace-visitors"
# The turn client caps upstream JSON at 1 MiB. Leave room for the website
# server's envelope and limit the size of a decompressed snapshot.
MAX_SNAPSHOT_JSON_BYTES = 2 * 1024**2
# Longer than the browser waits for a turn. An abandoned turn releases
# its claim after this interval, and only the current claimant can commit.
TURN_LEASE_SECONDS = 150
RELEASE_TIMEOUT_SECONDS = 4
# Retry compare-and-set when another worker changes the session first.
CAS_ATTEMPTS = 4

_FORGET = """
-- Revoke first. Redis can reject an allocating first write at maxmemory,
-- and an error advancing the generation must leave the token revoked.
local function forget(record, generation, indexes)
    local saved = redis.call('GET', record)
    redis.call('DEL', record, record .. ':turn', record .. ':attempts',
        record .. ':cache-generation', record .. ':feedback',
        record .. ':reply:help', record .. ':extensions')
    for index in pairs(indexes) do
        redis.call('ZREM', index, record)
    end
    local reply = saved and cjson.decode(saved).snapshot_id
    if type(reply) == 'string' then
        redis.call('DEL', record .. ':reply:' .. reply)
    end
    local current = redis.call('GET', generation) or '0'
    redis.call('SET', generation, string.format('%.0f', tonumber(current) + 1))
end
"""

# From KEYS[4] on come the indexes: the site, the owner if ARGV[3] is 1, and
# the network. ARGV[5] and the following are their limits, in the same order.
_CREATE = (
    _FORGET
    + """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local expiry = ms + tonumber(ARGV[2])
if redis.call('GET', KEYS[1]) then return 2 end
for i = 4, #KEYS do
    redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', ms)
end
-- A page that is loaded again has lost its token. Its old session must not
-- keep the visitor out, so the oldest one without a running turn gives way.
local replaced
local freed = {}
if ARGV[3] == '1' and redis.call('ZCARD', KEYS[5]) >= tonumber(ARGV[6]) then
    -- After a rollback, an older permission list can be without ZRANGE.
    local held = redis.pcall('ZRANGE', KEYS[5], 0, -1)
    if held.err then return 0 end
    for _, record in ipairs(held) do
        if not redis.call('GET', record .. ':turn') then
            replaced = record
            break
        end
    end
    if not replaced then return 3 end
    freed = {[KEYS[4]] = true, [KEYS[5]] = true}
    local saved = redis.call('GET', replaced)
    local network = saved and cjson.decode(saved).network
    if type(network) == 'string' then freed[ARGV[4] .. network] = true end
end
-- A refusal must not cost the visitor the old session.
for i = 4, #KEYS do
    local held = redis.call('ZCARD', KEYS[i])
    if freed[KEYS[i]] then held = held - 1 end
    if held >= tonumber(ARGV[i + 1]) then return 0 end
end
if replaced then forget(replaced, KEYS[2], freed) end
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
)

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
local function expires_at(ttl)
    local now = redis.call('TIME')
    local ms = now[1] * 1000 + math.floor(now[2] / 1000)
    return ms + ttl
end
"""

# The attempts have their own key, so that a claim doesn't change the record.
# Checking the version and taking the lease happen together.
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
return {redis.call('GET', KEYS[3]) or '0', expires_at(ttl)}
"""
)

# The record is the commit point. All other writes update existing keys
# only. A partial failure can reserve a slot longer, never revive a search
# or drop an attempt fence before its record expires.
_EXTEND = (
    _EXPIRY
    + """
local ttl = redis.call('PTTL', KEYS[1])
if ttl <= 0 then return -1 end
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if redis.call('GET', KEYS[2]) then return -2 end
local count = redis.call('GET', KEYS[1] .. ':extensions') or '0'
if tonumber(count) + 1 ~= tonumber(ARGV[2]) then return 0 end
if ttl > tonumber(ARGV[3]) then return 0 end
local remaining = ttl + tonumber(ARGV[4])
local expiry = expires_at(remaining)
-- The site index can still contain expired entries. Count without pruning.
local now = expiry - remaining
local after = '(' .. string.format('%.0f', now)
local live = redis.call('ZCOUNT', KEYS[6], after, '+inf')
if 2 * live > tonumber(ARGV[5]) then return -3 end
for i = 6, #KEYS do
    if not redis.call('ZSCORE', KEYS[i], KEYS[1]) then return 0 end
end
for i = 6, #KEYS do
    redis.call('ZADD', KEYS[i], 'XX', expiry, KEYS[1])
    redis.call('PEXPIREAT', KEYS[i], expiry, 'GT')
end
-- The generation, attempt ledger and feedback follow the search.
-- A turn lease or a saved reply must keep its own deadline.
for i = 3, 5 do
    redis.call('PEXPIREAT', KEYS[i], expiry)
end
redis.call('SET', KEYS[1] .. ':extensions', ARGV[2], 'PXAT', expiry)
redis.call('PEXPIREAT', KEYS[1], expiry)
return {expiry, remaining}
"""
)

_UPDATE = """
if ARGV[3] ~= '' and redis.call('GET', KEYS[2]) ~= ARGV[3] then
    return -1
end
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if redis.call('PTTL', KEYS[1]) <= 0 then return 0 end
-- Only a committed turn supersedes the previous reply. An overview
-- changes the record in place and keeps the reply of the same turn.
local previous = KEYS[3] and cjson.decode(ARGV[1]).snapshot_id
redis.call('SET', KEYS[1], ARGV[2], 'XX', 'KEEPTTL')
if KEYS[3] then redis.call('DEL', KEYS[3], KEYS[4]) end
if type(previous) == 'string' then
    redis.call('DEL', KEYS[1] .. ':reply:' .. previous)
end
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

_READ_TURN = (
    _EXPIRY
    + """
local ttl = redis.call('PTTL', KEYS[1])
return {
    redis.call('GET', KEYS[1]),
    redis.call('GET', KEYS[2]),
    redis.call('GET', KEYS[3]),
    expires_at(ttl),
    ttl,
    redis.call('GET', KEYS[1] .. ':extensions') or '0'
}
"""
)

# The help reply has one bounded slot per session. Its prefix binds it to
# the primary attempt. Only the claimant can write, and only a reader of
# the same idle session can take it, even across workers.
_SAVE_HELP = """
local ttl = math.min(redis.call('PTTL', KEYS[1]), tonumber(ARGV[3]))
if ttl > 0 and redis.call('GET', KEYS[2]) == ARGV[1] then
    redis.call('SET', KEYS[3], ARGV[2], 'PX', ttl)
end
"""

_TAKE_HELP = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] or redis.call('GET', KEYS[2]) then
    return false
end
local value = redis.call('GET', KEYS[3])
if value and string.sub(value, 1, #ARGV[2]) == ARGV[2] then
    redis.call('DEL', KEYS[3])
    return string.sub(value, #ARGV[2] + 1)
end
return false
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

_CLEAR = (
    _FORGET
    + """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
if ARGV[2] == '1' and redis.call('GET', KEYS[1] .. ':turn') then return 2 end
local indexes = {}
for i = 3, #KEYS do indexes[KEYS[i]] = true end
forget(KEYS[1], KEYS[2], indexes)
return 1
"""
)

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


def _decode(raw: bytes):
    try:
        record = RedisRecord.model_validate_json(raw)
    except ValueError:
        raise SessionError(410, "session_expired") from None
    fields = {name: getattr(record, name) for name in SESSION_FIELDS}
    return Session(expires=0, **fields)


class _UncertainCommandError(SessionError):
    """Redis may have run the command before its reply was lost."""


class RedisSessions(Sessions):
    """Share committed sessions between website server processes.

    Redis owns expiry and admission indexes. Compare-and-set updates keep
    overview consumption independent of a running turn. Turn claim IDs
    fence late workers, including after expiry, reset or lease loss.
    """

    def __init__(
        self,
        host: str,
        password: str,
        *,
        port: int = 6379,
        trace_allowance_key: bytes | None = None,
        **limits: Any,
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

    async def _call(
        self,
        *command: str | int | bytes,
        rejected_code: ErrorCode = "session_store_unavailable",
    ) -> Any:
        try:
            return await self.redis.execute_command(*command)
        except (RedisTimeoutError, RedisConnectionError):
            raise _UncertainCommandError(
                503, "session_store_unavailable"
            ) from None
        except RedisError as error:
            code = (
                rejected_code
                if isinstance(error, ResponseError)
                else "session_store_unavailable"
            )
            raise SessionError(503, code) from None

    async def _script(
        self,
        script: str,
        keys: Sequence[str],
        *args: str | bytes | int,
        **options: ErrorCode,
    ):
        return await self._call(
            "EVAL", script, len(keys), *keys, *args, **options
        )

    @staticmethod
    def _key(token: str):
        digest = hashlib.sha256(token.encode("latin-1")).hexdigest()
        return KEY_PREFIX + "record:" + digest

    def _identity(self, owner: str | None):
        return None if owner is None else self._digest("identity:" + owner)

    def _indexes(self, session: Session):
        """Return the limit of each index, in the order that _CREATE reads."""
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

    def _trace_digest(self, value: str):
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

    async def open(
        self,
        owner: str | None,
        *,
        network: str | None = None,
        capture: bool = False,
        **_options: Any,
    ):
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
                encode_session(session, shared=True),
                self.ttl * 1000,
                int(session.owner is not None),
                KEY_PREFIX + "network:",
                *indexes.values(),
            )
            if result == 0:
                raise SessionError(429, "session_capacity")
            if result == 3:
                raise SessionError(429, "session_busy")
            if isinstance(result, list):
                session.cache_generation = int(result[0])
                session.expires_at_ms = result[1]
                return token, session
        raise SessionError(503, "session_store_unavailable")

    def _owned(self, raw: bytes | None, owner: str | None):
        if raw is not None:
            session = _decode(raw)
            if session.owner == self._identity(owner):
                return session
        raise SessionError(410, "session_expired")

    async def _load(
        self, key: str, owner: str | None
    ) -> tuple[bytes, Session]:
        raw, session, _, _ = await self._load_turn(key, owner)
        return raw, session

    async def read(self, token: str, owner: str | None):
        return (await self._load_turn(self._key(token), owner))[1]

    async def extend(self, token: str, owner: str | None, count: int):
        key = self._key(token)
        for _ in range(CAS_ATTEMPTS):
            raw, session, claim, _ = await self._load_turn(key, owner)
            session.busy = claim is not None
            if not self.needs_extension(session, count, self.clock()):
                return session
            session.extensions += 1
            started = self.clock()
            result = await self._script(
                _EXTEND,
                [
                    key,
                    key + ":turn",
                    key + ":cache-generation",
                    key + ":attempts",
                    key + ":feedback",
                    *self._indexes(session),
                ],
                raw,
                session.extensions,
                WARNING_SECONDS * 1000,
                self.ttl * 1000,
                self.capacity,
            )
            if result == -1:
                raise SessionError(410, "session_expired")
            if result == -2:
                raise SessionError(429, "session_busy")
            if result == -3:
                raise SessionError(429, "session_capacity")
            if isinstance(result, list):
                session.expires_at_ms, remaining = result
                session.expires = started + remaining / 1000
                return session
        raise SessionError(409, "session_changed")

    async def save_feedback(
        self, token: str, session: Session, feedback: Feedback
    ):
        # The script shares the session's expiry and serializes concurrent
        # updates, retries and resets.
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

    async def _load_turn(self, key: str, owner: str | None):
        # Charge the round trip against the lifetime.
        started = self.clock()
        record = await self._script(
            _READ_TURN, [key, key + ":turn", key + ":attempts"]
        )
        if record is None:
            raise SessionError(503, "session_store_unavailable")
        raw, claim, attempts, expiry, ttl, count = record
        if ttl <= 0:
            raise SessionError(410, "session_expired")
        session = self._owned(raw, owner)
        if not count.isdigit() or int(count) > MAX_EXTENSIONS:
            raise SessionError(410, "session_expired")
        session.extensions = int(count)
        session.expires = started + ttl / 1000
        session.expires_at_ms = expiry
        return raw, session, claim, attempts

    async def reconcile(
        self,
        token: str,
        owner: str | None,
        version: int,
        attempts: Sequence[str],
    ):
        key = self._key(token)
        raw, session, claim, ledger = await self._load_turn(key, owner)
        seen_version, *seen = (ledger or b"").decode("ascii").split(":")
        status = session.reconcile(
            version,
            attempts,
            busy=claim is not None,
            admitted_attempts=seen if seen_version == str(version) else (),
        )
        if status == "not_admitted":
            saved = await self._script(
                _TAKE_HELP,
                [key, key + ":turn", key + ":reply:help"],
                raw,
                attempts[0],
            )
            if saved:
                return session, "help", SavedReply.model_validate_json(saved)
        if status != "committed" or session.snapshot_id is None:
            return session, status, None
        reply = await self._read_snapshot(key, session.snapshot_id)
        if reply is None and claim == session.snapshot_id.encode():
            # The state is durable. Give the committing worker time to
            # publish the optional snapshot before reporting it missing.
            raise SessionError(429, "busy")
        return session, status, reply

    @staticmethod
    def _snapshot_key(key: str, snapshot_id: str):
        return f"{key}:reply:{snapshot_id}"

    async def _read_snapshot(self, key: str, snapshot_id: str):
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
            return SavedReply.model_validate(strict_json(data))
        except (SessionError, ValueError, RecursionError, zlib.error):
            return None

    async def _save_help(
        self, key: str, claim: str, help_reply: tuple[str, SavedReply]
    ):
        attempt, reply = help_reply
        value = attempt + reply.model_dump_json()
        # Like a snapshot, recovery is optional for the live reply.
        with suppress(SessionError):
            await self._script(
                _SAVE_HELP,
                [key, key + ":turn", key + ":reply:help"],
                claim,
                value,
                SNAPSHOT_TTL_SECONDS * 1000,
            )

    async def _save_snapshot(
        self, key: str, reply: SavedReply | None, claim: str
    ):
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

    async def _read_identity(self, key: str, owner: str | None):
        raw = await self._call("GET", key)
        if raw is None:
            return None
        # Owner and network form the stable envelope even when the state
        # schema changes, so reset also revokes tokens from older releases.
        try:
            value = strict_json(raw)
            identity = RecordIdentity(
                owner=value["owner"], network=value["network"]
            )
        except (ValueError, TypeError, KeyError, RecursionError):
            return None
        if identity.owner == self._identity(owner):
            return raw, Session(expires=0, **identity.model_dump())
        return None

    async def clear(
        self,
        token: str,
        owner: str | None,
        withdraw: Callable[[Session], dict[str, Any]],
    ):
        key = self._key(token)
        for _ in range(CAS_ATTEMPTS):
            found = await self._read_identity(key, owner)
            if found is None:
                return None
            raw, session = found
            status = await self._script(
                _CLEAR,
                [key, CACHE_GENERATION, *self._indexes(session)],
                raw,
                "1" if owner is not None else "0",
            )
            if status == 2:
                raise SessionError(429, "session_busy")
            if status == 1:
                return withdraw(session)
        raise SessionError(409, "session_changed")

    async def _claim(
        self,
        key: str,
        owner: str | None,
        version: int,
        claim: str,
        attempt: str | None,
        protect_attempt: bool,
    ):
        for _ in range(CAS_ATTEMPTS):
            raw, session, _, _ = await self._load_turn(key, owner)
            self.check_turn(session, version)
            try:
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
            except (SessionError, asyncio.CancelledError) as error:
                # The claim may have run. Release only its lease, retaining
                # the admission even when the search never reached the API.
                with suppress(SessionError):
                    await self._release_claim(
                        key,
                        claim,
                        "",
                        version,
                        error
                        if isinstance(error, asyncio.CancelledError)
                        else None,
                    )
                raise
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

    async def _update(
        self, key: str, raw: bytes, value: Session, claim: str = ""
    ):
        keys = [key, key + ":turn"]
        if claim:
            keys.extend([key + ":attempts", key + ":reply:help"])
        return await self._script(
            _UPDATE, keys, raw, encode_session(value, shared=True), claim
        )

    async def _commit(
        self,
        key: str,
        owner: str | None,
        version: int,
        session: Session,
        claim: str,
    ):
        # Only the new version can authorize an overview and its sources.
        if session.overview_version != session.version:
            session.clear_overview()
        for _ in range(CAS_ATTEMPTS):
            raw, latest = await self._load(key, owner)
            if latest.version != version:
                break
            try:
                status = await self._update(key, raw, session, claim)
            except _UncertainCommandError:
                status = await self._recover_update(
                    key, owner, version, session, claim
                )
            if status == -1:
                break
            if status == 1:
                return
        raise SessionError(409, "session_changed")

    async def _recover_update(
        self,
        key: str,
        owner: str | None,
        version: int,
        session: Session,
        claim: str,
    ):
        """Resolve a lost update reply under the original turn lease."""
        raw, current, holder, _ = await self._load_turn(key, owner)
        if holder != claim.encode():
            return -1
        if current.version == version:
            # Retry the fenced write once, with any concurrent overview
            # change accounted for. The search has already run.
            return await self._update(key, raw, session, claim)
        # Only this claim can have published this snapshot ID.
        if current.version == session.version and current.snapshot_id == claim:
            return 1
        return -1

    @asynccontextmanager
    async def turn(
        self,
        token: str,
        version: int,
        owner: str | None,
        *,
        attempt: str | None = None,
        protect_attempt: bool = True,
    ):
        key, claim = self._key(token), secrets.token_hex(16)
        session = await self._claim(
            key, owner, version, claim, attempt, protect_attempt
        )
        committed = False
        cancellation = None
        # Size the history with the actual snapshot ID before publishing it.
        session.snapshot_id = claim if attempt is not None else None
        try:
            yield session
            if session.version != version:
                session.snapshot_id = claim if session.saved_reply else None
                await self._commit(key, owner, version, session, claim)
                committed = True
                await self._save_snapshot(key, session.saved_reply, claim)
            elif session.help_reply is not None:
                await self._save_help(key, claim, session.help_reply)
        except asyncio.CancelledError as error:
            cancellation = error
            raise
        finally:
            try:
                await self._release_claim(
                    key,
                    claim,
                    attempt
                    if session.upstream_busy and protect_attempt and attempt
                    else "",
                    version,
                    cancellation,
                )
            except SessionError:
                if not committed:
                    raise

    async def _release_claim(
        self,
        key: str,
        claim: str,
        attempt: str,
        version: int,
        cancellation: asyncio.CancelledError | None = None,
    ):
        release = asyncio.create_task(
            self._release_with_retry(key, claim, attempt, version)
        )
        await join_cleanup(release, cancellation)

    async def _release_with_retry(
        self, key: str, claim: str, attempt: str, version: int
    ):
        # The script checks the claim before touching either key. Repeating
        # it once is safe even if the first reply was lost after the refund.
        for _ in range(2):
            try:
                async with asyncio.timeout(RELEASE_TIMEOUT_SECONDS):
                    await self._script(
                        _RELEASE,
                        [key + ":turn", key + ":attempts"],
                        claim,
                        attempt,
                        version,
                    )
            except (_UncertainCommandError, TimeoutError):
                continue
            else:
                return
        raise SessionError(503, "session_store_unavailable")

    async def _take_overview(self, key: str, owner: str | None, version: int):
        for _ in range(CAS_ATTEMPTS):
            raw, session = await self._load(key, owner)
            if not session.can_overview(version):
                break
            # Cancellation can arrive after Redis removed the offer but
            # before it replied. Only the winner may put the offer back.
            take = asyncio.create_task(
                self._update(key, raw, replace(session, overview=None))
            )
            try:
                await join_cleanup(take)
            except asyncio.CancelledError as error:
                if (
                    not take.cancelled()
                    and not take.exception()
                    and take.result()
                ):
                    await self._return_offer(key, owner, session, error)
                raise
            if take.result():
                return session
        raise SessionError(409, "overview_unavailable")

    async def _restore_overview(
        self, key: str, owner: str | None, session: Session
    ):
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

    async def _return_offer(
        self,
        key: str,
        owner: str | None,
        session: Session,
        cancellation: asyncio.CancelledError | None,
    ):
        restore = asyncio.create_task(
            self._restore_overview(key, owner, session)
        )
        await join_cleanup(restore, cancellation)

    @asynccontextmanager
    async def overview(self, token: str, owner: str | None, version: int):
        key = self._key(token)
        session = await self._take_overview(key, owner, version)
        cancellation = None
        try:
            yield session
        except asyncio.CancelledError as error:
            cancellation = error
        # A refusal or cancellation before dispatch leaves the offer intact.
        if session.overview is not None:
            await self._return_offer(key, owner, session, cancellation)
        if cancellation is not None:
            raise cancellation

    async def check(self):
        mark_event("redis_health")
        await self._call("PING")

    async def close(self):
        await self.redis.aclose()
