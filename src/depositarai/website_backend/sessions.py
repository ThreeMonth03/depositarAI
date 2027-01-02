"""Search sessions and the in-memory backend for standalone websites."""

import hmac
import secrets
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, model_validator

from depositarai.api.conversation.wire.condition_edits import (
    removable_conditions,
)
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.types import (
    EVERY_DATASET,
    MAX_SAVED_SEARCHES,
    MAX_SAVED_TOPIC_CHARS,
    CountSelection,
    DatasetId,
    PreviousAnswer,
    SearchState,
)
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.api.shared.admission import (
    SESSION_TTL_SECONDS,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.schemas import (
    OMITTED,
    Feedback,
    FeedbackAction,
    StrictModel,
)
from depositarai.catalog.policy import SHA256_RE
from depositarai.catalog.query import MAX_QUERY_CHARS, MAX_TOP_K
from depositarai.limits import LIMITS

from .public_models import ErrorCode
from .session_limits import (
    MAX_EXTENSIONS,
    MAX_QUESTIONS,
    MAX_SESSION_STATE_BYTES,
    MAX_TURN_ATTEMPTS,
    NETWORK_SESSION_CAPACITY,
    SESSION_CAPACITY,
    SNAPSHOT_TTL_SECONDS,
    WARNING_SECONDS,
)

if TYPE_CHECKING:
    from .user_turn import UserTurn

TRACE_VISITOR_WINDOW = LIMITS["sharingHours"] * 60 * 60


class SessionError(Exception):
    def __init__(self, status: int, code: ErrorCode):
        self.status = status
        self.code: ErrorCode = code


class ExtendChoice(StrictModel):
    """The number of extensions the page has already seen."""

    extensions: int = Field(ge=0, lt=MAX_EXTENSIONS)


class SavedReply(StrictModel):
    """Keep a reply for a client that lost the connection."""

    revision: str
    result: dict[str, object]
    context_used: dict[str, str]
    count_snapshot: tuple[str, str] | None = OMITTED
    catalog_record_id: DatasetId | None = OMITTED

    def dataset_ids(self) -> list[str]:
        result = self.result
        quotes = result.get("quotes") or []
        if not isinstance(quotes, list):
            raise ValueError("invalid saved quotes")
        if (
            self.catalog_record_id is None
            and not quotes
            and (
                result.get("reason") == "catalog_metadata"
                or result.get("catalog_sources")
            )
        ):
            # Older snapshots excluded the private record ID.
            raise ValueError("missing saved catalog source")
        ids = (
            [] if self.catalog_record_id is None else [self.catalog_record_id]
        )
        ids.extend(quote["dataset_id"] for quote in quotes)
        if (search := result.get("search")) is not None:
            if not isinstance(search, dict) or not isinstance(
                search.get("cards"), list
            ):
                raise ValueError("missing saved search sources")
            ids.extend(card["dataset_id"] for card in search["cards"])
        return ids


class SavedSearch(StrictModel):
    version: int = Field(ge=1, le=MAX_QUESTIONS)
    state: SearchState
    retrieval_text: RetrievalText | None
    count_selection: CountSelection | None = OMITTED

    @model_validator(mode="after")
    def has_search(self):
        if not self.state.has_search:
            raise ValueError("missing saved search")
        return self


def _wanted(search: SavedSearch):
    """Return what makes a search another one.

    A message sets the year 2020, and a button its first and last day.
    """
    count, text = search.count_selection, search.retrieval_text
    time = search.state.time
    return (
        search.state.model_copy(update={"time": time and time.compile()}),
        # Its scope is the state.
        count and count.model_dump(exclude={"scope"}),
        text.query if text else "",
    )


@dataclass
class Session:
    # Local expiry uses monotonic seconds so clock changes cannot extend it.
    expires: float
    # Only the private operator mode uses None. Public owners include kind.
    owner: str | None = None
    state: SearchState = field(default_factory=SearchState)
    retrieval_text: RetrievalText | None = None
    history: tuple[SavedSearch, ...] = ()
    pending_count: CountSelection | None = None
    current_count: CountSelection | None = None
    has_previous_results: bool = False
    previous_dataset_ids: tuple[str, ...] = ()
    focused_dataset_id: str | None = None
    record_question: str | None = None
    # The message that selected the previous results.
    message: str | None = None
    previous_answer: PreviousAnswer | None = None
    version: int = 0
    busy: bool = False
    # Only the worker holding the turn uses this upstream admission outcome.
    upstream_busy: bool = False
    capture_enabled: bool = False
    # The search in force repeats words that no record may keep.
    trace_paused: bool = False
    consented_at: str | None = None
    consent_version: str | None = None
    shared_search_id: str | None = None
    trace_epoch: int = 0
    trace_attempt: int = 0
    capture_status: str = "disabled"
    deletion_status: str = "none"
    # The latest turn's relevant datasets; one overview per turn version.
    overview: OverviewRequest | None = None
    overview_version: int | None = None
    overview_trace: tuple[int, int, str] | None = None
    last_attempt: str | None = None
    admitted_attempts: set[str] = field(default_factory=set)
    snapshot_id: str | None = None
    saved_reply: SavedReply | None = None
    reply_expires: float = 0.0
    # A single-use reply, separate from the last committed snapshot.
    # The attempt, and its reply until the page has read it once.
    help_reply: tuple[str, SavedReply | None] | None = None
    help_expires: float = 0.0
    # Server-owned identity used for owner-less admission and cache scoping.
    client: str = field(default_factory=lambda: secrets.token_hex(16))
    cache_generation: int = 0
    # Opaque key of the source network a capped session counts under.
    network: str | None = None
    extensions: int = 0
    # The API cache needs Unix milliseconds across processes.
    expires_at_ms: int = 0
    feedback: dict[str, FeedbackAction] = field(default_factory=dict)

    def remaining_seconds(self, now: float):
        """Return the time left on a live session, or raise at expiry."""
        remaining = self.expires - now
        if remaining <= 0:
            raise SessionError(410, "session_expired")
        return remaining

    def remember_search(self, count_selection: CountSelection | None = None):
        """Keep the active list even when the visitor has cleared history."""
        self.current_count = count_selection
        if self.deletion_status != "none" or not self.state.has_search:
            return
        saved = SavedSearch(
            version=self.version,
            state=self.state,
            retrieval_text=self.retrieval_text,
            count_selection=count_selection,
        )
        # A newer list of the same search replaces the older one. Two messages
        # with the same topic can look for other words beside it.
        new = _wanted(saved)
        others = (old for old in self.history if _wanted(old) != new)
        self.history = (*others, saved)[-MAX_SAVED_SEARCHES:]

    def saved_search(self, version: int) -> SavedSearch:
        if version == self.version and self.pending_count:
            return SavedSearch(
                version=version,
                state=self.pending_count.scope,
                retrieval_text=None,
                count_selection=self.pending_count,
            )
        for saved in self.history:
            if saved.version == version:
                return saved
        raise SessionError(422, "earlier_search_unavailable")

    def earlier_searches(self):
        """Return the last search of each other topic, newest first.

        A question can only be told apart by its topic, so other filters
        for the present one are no choice.
        """
        latest = {}
        for saved in reversed(self.history):
            topic = saved.state.topic
            if topic and topic != self.state.topic:
                latest.setdefault(topic, saved)
        return list(latest.values())

    def _earlier_topics(self):
        """Keep the return-link order and change only ambiguous labels."""
        saved = self.earlier_searches()
        limit = MAX_SAVED_TOPIC_CHARS
        labels = [item.state.topic[:limit] for item in saved]
        page = self.state.topic or EVERY_DATASET
        counts = Counter([page, *labels])
        used = set(counts)
        for index, item in enumerate(saved):
            if counts[labels[index]] == 1:
                continue
            topic = item.state.topic
            half = limit // 2
            label = topic[: half - 3] + "..." + topic[-half:]
            if label in used:
                # Even the ends can agree, or match another saved label.
                prefix = f"{item.version}. "
                label = (prefix + topic)[:limit]
                while label in used:
                    prefix = "." + prefix
                    label = (prefix + topic)[:limit]
            labels[index] = label
            used.add(label)
        return labels

    def previous_turn(self):
        """Return what a new message can go on with."""
        # Also those of the topic on the page. Their filters tell them apart.
        # A list and a count can have the same filters.
        earlier: list[SearchState] = []
        for saved in reversed(self.history):
            if saved.state not in (self.state, *earlier):
                earlier.append(saved.state)
        return {
            "earlier_topics": self._earlier_topics(),
            "earlier_searches": earlier,
            "previous_answer": self.previous_answer,
            "previous_search": self.retrieval_text,
            "previous_count": self.current_count,
            "previous_dataset_ids": list(self.previous_dataset_ids),
            "focused_dataset_id": self.focused_dataset_id,
            "record_question": self.record_question,
        }

    def previous_search(self, edit: Mapping[str, Any]):
        """Return what an edit of the results starts from."""
        more = edit["op"] == "repeat"
        shown = self.previous_dataset_ids if more else ()
        return {
            "count_selection": self.current_count if more else None,
            "retrieval_text": self.retrieval_text,
            "previous_message": self.message if more else None,
            "previous_dataset_ids": list(shown),
        }

    def clear_overview(self):
        self.overview = self.overview_version = self.overview_trace = None

    def advance_turn(self):
        self.version += 1
        self.clear_overview()

    def can_overview(self, version: int):
        return (
            self.version == self.overview_version == version
            and self.overview is not None
        )

    def reconcile(
        self,
        version: int,
        attempts: Sequence[str],
        *,
        busy: bool,
        admitted_attempts: Collection[str],
    ):
        if self.version == version:
            if busy:
                raise SessionError(429, "busy")
            # Only the primary attempt's admission can authorize a resend.
            if attempts[0] in admitted_attempts:
                return "failed"
            return "not_admitted"
        if self.version == version + 1 and self.last_attempt in attempts:
            return "committed"
        raise SessionError(409, "session_changed")


Digest = Annotated[str, Field(pattern=SHA256_RE.pattern)]
TurnId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class RecordIdentity(StrictModel):
    owner: Digest | None
    network: Digest | None


class SessionRecord(StrictModel):
    """The bounded state shared by the two stores and Redis workers."""

    # In memory the owner includes its kind. Redis stores a digest instead.
    owner: str | None
    network: Digest | None
    # Raise this number if a field gets another meaning.
    schema_version: Literal[5] = 5
    state: SearchState
    retrieval_text: RetrievalText | None
    pending_count: CountSelection | None = OMITTED
    current_count: CountSelection | None = OMITTED
    version: int = Field(ge=0, le=MAX_QUESTIONS)
    history: tuple[SavedSearch, ...] = Field(
        default=(),
        max_length=MAX_SAVED_SEARCHES,
        exclude_if=lambda value: not value,
    )
    # Only a server of an older version reads this one.
    has_previous_results: bool
    previous_dataset_ids: tuple[DatasetId, ...] = Field(max_length=MAX_TOP_K)
    focused_dataset_id: DatasetId | None
    record_question: str | None = Field(max_length=MAX_QUERY_CHARS)
    message: str | None = Field(max_length=MAX_QUERY_CHARS)
    previous_answer: PreviousAnswer | None = OMITTED
    overview: OverviewRequest | None
    overview_version: int | None
    client: TurnId
    last_attempt: TurnId | None
    snapshot_id: TurnId | None

    @model_validator(mode="after")
    def ordered_history(self):
        versions = [search.version for search in self.history]
        if versions != sorted(set(versions)) or (
            versions and versions[-1] > self.version
        ):
            raise ValueError("invalid saved versions")
        return self


class RedisRecord(RecordIdentity, SessionRecord):
    """Only digests may be written to the shared store."""


SESSION_FIELDS = SessionRecord.model_fields.keys() - {"schema_version"}


def encode_session(session: Session, *, shared: bool = False) -> bytes:
    fields = {name: getattr(session, name) for name in SESSION_FIELDS}
    record = (RedisRecord if shared else SessionRecord)(**fields)
    while True:
        value = record.model_dump_json().encode()
        if len(value) <= MAX_SESSION_STATE_BYTES:
            session.history = record.history
            return value
        if not record.history:
            raise ValueError("session state exceeds its reserved size")
        record.history = record.history[1:]


def decode_session(raw: bytes):
    try:
        record = RedisRecord.model_validate_json(raw)
    except ValueError:
        raise SessionError(410, "session_expired") from None
    fields = {name: getattr(record, name) for name in SESSION_FIELDS}
    return Session(expires=0, **fields)


class Sessions:
    """Hold live search sessions within site, owner and network bounds.

    A session is small, so the site holds many. Each owner holds at most
    ``owner_capacity`` and each capped source network ``network_capacity``,
    so identities from one place cannot take every session. A new session of
    an owner with too many ends the oldest idle one.

    A question holds its session until it ends. That needs no lease here: its
    own time limit ends it, and the session can't outlive this process. In
    Redis, a session outlives the process of its question. So there, another
    question may take it after ``TURN_LEASE_SECONDS``.
    """

    has_persistent_trace_allowances = False

    def __init__(
        self,
        *,
        capacity: int = SESSION_CAPACITY,
        owner_capacity: int = 2,
        network_capacity: int = NETWORK_SESSION_CAPACITY,
        ttl: int = SESSION_TTL_SECONDS,
        max_turns: int = MAX_QUESTIONS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.capacity, self.ttl, self.max_turns, self.clock = (
            capacity,
            ttl,
            max_turns,
            clock,
        )
        self.owner_capacity = owner_capacity
        self.network_capacity = network_capacity
        self.items = {}
        self._client_secret = secrets.token_bytes(32)
        # New sessions take the current generation. A reset retires its
        # record and advances the allocator without changing live peers.
        self._cache_generation = 0

    def reap(self, now: float | None = None):
        if now is None:
            now = self.clock()
        for token in list(self.items):
            session = self.items[token]
            if session.reply_expires <= now:
                session.saved_reply = None
            if session.help_expires <= now:
                session.help_reply = None
            if session.expires <= now and not (
                session.owner is not None and session.busy
            ):
                del self.items[token]

    def create(
        self,
        owner: str | None = None,
        *,
        network: str | None = None,
        capture: bool = False,
        consented_at: str | None = None,
        consent_version: str | None = None,
    ):
        """Create a session, or raise 429 without one.

        The code is ``session_busy`` if every session of the owner still
        runs a search, and ``session_capacity`` if there is no room.

        :param network: the entrance's source network when it caps sessions;
            None leaves only the site and owner bounds.
        """
        self.reap()
        network = self._capacity_key(network)
        replaced = self._replaced(owner)
        held = [
            item for token, item in self.items.items() if token != replaced
        ]
        if len(held) >= self.capacity or (
            network is not None
            and sum(item.network == network for item in held)
            >= self.network_capacity
        ):
            raise SessionError(429, "session_capacity")
        if replaced is not None:
            self.delete(replaced, owner)
        token = secrets.token_urlsafe(32)
        self.items[token] = Session(
            self.clock() + self.ttl,
            expires_at_ms=int((time.time() + self.ttl) * 1000),
            cache_generation=self._cache_generation,
            owner=owner,
            network=network,
            capture_enabled=capture,
            consented_at=consented_at if capture else None,
            consent_version=consent_version if capture else None,
            shared_search_id=secrets.token_hex(16) if capture else None,
            capture_status="ready" if capture else "disabled",
        )
        return token

    def _replaced(self, owner: str | None):
        """Return the token of the session that a new one replaces.

        A page that is loaded again has lost its token. Its old session must
        not keep the visitor out until it expires.
        """
        own = {
            token: item
            for token, item in self.items.items()
            if owner is not None and item.owner == owner
        }
        if len(own) < self.owner_capacity:
            return None
        if all(item.busy for item in own.values()):
            raise SessionError(429, "session_busy")
        # The page of a recorded search has the button that deletes the
        # record. It needs the session until the record is gone.
        idle = [
            token
            for token, item in own.items()
            if not (
                item.busy
                or item.capture_enabled
                or item.deletion_status in {"pending", "unavailable"}
            )
        ]
        if not idle:
            raise SessionError(429, "session_capacity")
        return min(idle, key=lambda token: own[token].expires)

    def get(self, token: str, owner: str | None = None):
        self.reap()
        return self._active(token, owner, self.clock())

    def _active(self, token: str, owner: str | None, now: float):
        if (
            token not in self.items
            or self.items[token].owner != owner
            or self.items[token].expires <= now
        ):
            raise SessionError(410, "session_expired")
        return self.items[token]

    def begin(
        self,
        token: str,
        version: int,
        owner: str | None = None,
        *,
        attempt: str | None = None,
        protect_attempt: bool = True,
    ):
        session = self.get(token, owner)
        self.check_turn(session, version)
        if attempt in session.admitted_attempts:
            raise SessionError(409, "attempt_failed")
        if attempt is not None and protect_attempt:
            if len(session.admitted_attempts) >= MAX_TURN_ATTEMPTS:
                raise SessionError(409, "attempt_capacity")
            session.admitted_attempts.add(attempt)
        session.busy = True
        return session

    def check_turn(self, session: Session, version: int):
        # A question for an earlier version can't run after a wait either.
        if version != session.version:
            raise SessionError(409, "session_changed")
        if session.version >= self.max_turns:
            raise SessionError(410, "turn_limit")
        if session.busy:
            raise SessionError(429, "session_busy")

    def client_key(self, session: Session, *, owner: str | None = None):
        """Return the API admission key: one per public owner, else session.

        A verified request owner can be used for a session held by another
        backend. The digest keeps subjects and tokens out of admission keys.
        """
        identity = session.owner if owner is None else self._identity(owner)
        return self._digest(
            "session:" + session.client
            if identity is None
            else "owner:" + identity
        )

    def _identity(self, owner: str | None):
        return owner

    def condition_ids(self, session: Session):
        """Bind each committed group to this session and turn."""
        return {
            group: self._digest(
                f"condition:{session.client}:{session.version}:{group}"
            )
            for group in removable_conditions(session.state)
        }

    def search_anyway_token(
        self, session: Session, query: str, *, judged: bool
    ):
        """Bind a refusal to its session, version and query."""
        return self._digest(
            f"search-anyway:{judged}:{session.client}:{session.version}:{query}"
        )

    def was_judged(self, session: Session, payload: "UserTurn"):
        """Tell whether the refused message of a token was judged."""
        for judged in (True, False):
            token = self.search_anyway_token(
                session, payload.query, judged=judged
            )
            if payload.search_anyway is not None and hmac.compare_digest(
                payload.search_anyway, token
            ):
                return judged
        raise SessionError(422, "invalid_search_anyway")

    def _capacity_key(self, network: str | None):
        return None if network is None else self._digest("cap:" + network)

    def network_key(self, network: str | None):
        """Return the API's opaque key for an entrance network, or None."""
        return None if network is None else self._digest("network:" + network)

    def cache_key(self, session: Session):
        """Return an opaque key for an ownership-checked conversation."""
        return self._digest(
            f"query-cache:{session.client}:{session.cache_generation}"
        )

    def score_session(self, session: Session) -> ScoreCacheSessionKey | None:
        if session.client and session.expires_at_ms > 0:
            # A turn just after renewal can have more than one period left.
            # Keep the API cache within its original per-entry lifetime.
            expiry = session.expires_at_ms
            if session.extensions:
                extra = max(0, session.expires - self.clock() - self.ttl)
                expiry -= int(extra * 1000)
            return ScoreCacheSessionKey(
                self.cache_key(session),
                expiry,
                self.event_session_id(session),
            )
        return None

    def event_session_id(self, session: Session) -> str:
        """Join event records across requests without using bearer tokens."""
        return self._digest("app-events:" + session.client)

    def _digest(self, source: str):
        return hmac.new(
            self._client_secret, source.encode(), "sha256"
        ).hexdigest()

    def delete(self, token: str, owner: str | None = None):
        session = self.items.get(token)
        if session is not None and session.owner == owner:
            if owner is not None and session.busy:
                raise SessionError(429, "session_busy")
            self._cache_generation += 1
            self.items.pop(token, None)

    async def open(self, owner: str | None, **options: Any):
        token = self.create(owner, **options)
        return token, self.get(token, owner)

    async def read(self, token: str, owner: str | None):
        return self.get(token, owner)

    def needs_extension(self, session: Session, count: int, now: float):
        """A second tab or a retry can read the same extension once."""
        remaining = session.remaining_seconds(now)
        if session.busy:
            raise SessionError(429, "session_busy")
        if count == session.extensions - 1:
            return False
        if (
            not session.version
            or count != session.extensions
            or count >= MAX_EXTENSIONS
            or remaining > WARNING_SECONDS
        ):
            raise SessionError(409, "session_changed")
        return True

    async def extend(self, token: str, owner: str | None, count: int):
        # Even unrelated expired entries stay untouched on refusal.
        now = self.clock()
        session = self._active(token, owner, now)
        if self.needs_extension(session, count, now):
            live = sum(item.expires > now for item in self.items.values())
            if 2 * live > self.capacity:
                raise SessionError(429, "session_capacity")
            self.reap(now)
            session.extensions += 1
            session.expires += self.ttl
            session.expires_at_ms += self.ttl * 1000
        return session

    async def claim_trace_slot(self, network: str) -> bool:
        """Refuse: only a store with lasting allowances records visitors."""
        raise SessionError(503, "capture_unavailable")

    async def save_feedback(
        self, token: str, session: Session, feedback: Feedback
    ):
        return feedback.upsert(self.get(token, session.owner).feedback)

    async def reconcile(
        self,
        token: str,
        owner: str | None,
        version: int,
        attempts: Sequence[str],
    ):
        session = self.get(token, owner)
        status = session.reconcile(
            version,
            attempts,
            busy=session.busy,
            admitted_attempts=session.admitted_attempts,
        )
        if status == "not_admitted" and session.help_reply is not None:
            attempt, reply = session.help_reply
            if attempt == attempts[0]:
                session.help_reply = attempt, None
                return session, "help" if reply else "unknown", reply
        return (
            session,
            status,
            session.saved_reply if status == "committed" else None,
        )

    async def clear(
        self,
        token: str,
        owner: str | None,
        withdraw: Callable[[Session], dict[str, Any]],
    ):
        session = self.items.get(token)
        if session is None or session.owner != owner:
            return None
        self.delete(token, owner)
        return withdraw(session)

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
        session = self.begin(
            token,
            version,
            owner,
            attempt=attempt,
            protect_attempt=protect_attempt,
        )
        try:
            yield session
            if (
                session.version != version
                and self.items.get(token) is not session
            ):
                raise SessionError(410, "session_expired")
        finally:
            if session.version != version:
                session.help_reply = None
                session.admitted_attempts.clear()
                if session.saved_reply is not None:
                    session.reply_expires = self.clock() + SNAPSHOT_TTL_SECONDS
            elif session.upstream_busy and attempt is not None:
                if protect_attempt:
                    session.admitted_attempts.discard(attempt)
                if session.help_reply and session.help_reply[0] == attempt:
                    session.help_expires = self.clock() + SNAPSHOT_TTL_SECONDS
            session.upstream_busy = False
            session.busy = False

    @asynccontextmanager
    async def overview(self, token: str, owner: str | None, version: int):
        session = self.get(token, owner)
        if not session.can_overview(version):
            raise SessionError(409, "overview_unavailable")
        yield session

    async def check(self):
        pass

    async def close(self):
        self.items.clear()
