"""Exercise a browser edit and a saved search across the Redis wire."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.http_server.request_audit import RequestAudit, join_cleanup
from depositarai.website_backend import upstream
from depositarai.website_backend.public_models import (
    PublicConditionEditor,
    PublicSavedSearch,
)
from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.session_limits import MAX_TURN_ATTEMPTS
from depositarai.website_backend.session_status import (
    _condition_editor,
    session_status,
)
from depositarai.website_backend.sessions import (
    SavedReply,
    Session,
    SessionError,
    Sessions,
    decode_session,
    encode_session,
)
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.dataset_fixtures import IDS
from tests.support.web_fixture import CATALOG_ROWS
from tests.support.web_support import SETTINGS


def _edit(session, store, edit):
    payload = user_turn({"version": session.version, "edit": edit})
    request = upstream_turn(payload, session, store, None)
    session.state = request.plan().apply(session.state)
    session.version += 1
    return request


def test_an_ordinary_record_omits_the_new_count_fields():
    record = json.loads(encode_session(Session(0), shared=True))
    assert "current_count" not in record
    assert "pending_count" not in record


def test_same_search_in_two_sessions_keeps_separate_edit_and_retry_rights():
    store = Sessions()
    first, second = (store.get(store.create()) for _ in range(2))
    retry = store.search_anyway_token(first, "Rain", judged=True)
    question = user_turn(
        {"version": 0, "query": "Rain", "search_anyway": retry}
    )
    upstream_turn(question, first, store, None)
    with pytest.raises(SessionError):
        upstream_turn(question, second, store, None)

    for session in (first, second):
        session.state = SearchState(topic="Rain", formats={"include": ["PDF"]})
        session.advance_turn()
    chip = store.condition_ids(first)["formats_include"]
    edit = user_turn({"version": 1, "edit": {"op": "remove", "id": chip}})
    upstream_turn(edit, first, store, None)
    with pytest.raises(SessionError):
        upstream_turn(edit, second, store, None)


def test_redis_only_resumes_the_search_for_its_owner():
    async def run():
        store = RedisSessions("example.test", "fixture")
        owner = "guest:" + "a" * 64
        record = Session(0, owner=store._identity(owner), version=1)
        record.state = SearchState(topic="Rain")
        record.remember_search()
        record.last_attempt = record.snapshot_id = "d" * 32
        raw = encode_session(record, shared=True)
        row = [raw, None, b"0:" + b"c" * 32 + b":", 100, 100, b"0"]
        replies = [row] * 4 + [None, row, row]
        with patch.object(store, "_script", side_effect=replies):
            restored = await store.read("token", owner)
            assert restored.history[0].state.topic == "Rain"
            for other in (None, "guest:" + "b" * 64):
                with pytest.raises(SessionError, match="session_expired"):
                    await store.read("token", other)
            _, status, _ = await store.reconcile("token", owner, 1, ["c" * 32])
            assert status == "not_admitted"
            # While the next turn runs, nobody saves this reply any more.
            row[1] = b"e" * 32
            with patch.object(store, "_read_snapshot", return_value=None):
                _, status, reply = await store.reconcile(
                    "token", owner, 0, ["d" * 32]
                )
            assert status == "committed" and reply is None
            row[1] = b"d" * 32
            with patch.object(store, "_read_snapshot", return_value=None):
                with pytest.raises(SessionError, match="busy"):
                    await store.reconcile("token", owner, 0, ["d" * 32])
        await store.close()

    asyncio.run(run())


def test_recovery_keeps_the_owners_version_and_the_original_revision():
    async def run():
        store = Sessions()
        token, session = await store.open("first")
        trace = SearchTrace(SETTINGS, None)
        request = SimpleNamespace(
            headers=httpx.Headers({"Authorization": "Bearer " + token}),
            scope={"state": {"owner": "first", "operator": True}},
        )
        api = upstream.Upstream(SETTINGS)
        fresh = await session_status(request, store, trace, api)
        assert "resume" not in fresh.data
        attempt = "a" * 32
        async with store.turn(token, 0, "first", attempt=attempt):
            session.advance_turn()
            session.last_attempt = attempt
            session.saved_reply = SavedReply(
                revision="b" * 40, result={"message": "Rain"}, context_used={}
            )
        for value, code in (
            ("0:" + "c" * 32, "session_changed"),
            ("0:" + attempt + ",1:" + attempt, "invalid_request"),
            ("v2:0:" + attempt + ",0:" + attempt, "invalid_request"),
        ):
            request.headers["X-Search-Turn"] = value
            with pytest.raises(SessionError, match=code):
                await session_status(request, store, trace, api)
        request.headers["X-Search-Turn"] = "0:" + attempt
        reply = await session_status(request, store, trace, api)
        assert reply.data["result"]["message"] == "Rain"
        assert reply["X-BFF-Revision"] == "b" * 40
        request.scope["state"]["owner"] = "second"
        with pytest.raises(SessionError, match="session_expired"):
            await session_status(request, store, trace, api)

    asyncio.run(run())


def test_only_the_refused_attempt_can_retry_before_the_next_turn():
    async def run():
        store = Sessions()
        token, session = await store.open(None)
        failed, refused = "a" * 32, "b" * 32
        async with store.turn(token, 0, None, attempt=failed):
            pass
        async with store.turn(token, 0, None, attempt=refused):
            session.upstream_busy = True
        for attempts, status in (
            ([failed, refused], "failed"),
            ([refused, failed], "not_admitted"),
        ):
            _, outcome, _ = await store.reconcile(token, None, 0, attempts)
            assert outcome == status
        with pytest.raises(SessionError, match="attempt_failed"):
            store.begin(token, 0, attempt=failed)
        for index in range(MAX_TURN_ATTEMPTS - 1):
            async with store.turn(token, 0, None, attempt=f"{index:032x}"):
                pass
        with pytest.raises(SessionError, match="attempt_capacity"):
            store.begin(token, 0, attempt=refused)
        async with store.turn(token, 0, None, protect_attempt=False):
            session.advance_turn()
        _, outcome, _ = await store.reconcile(token, None, 1, [failed])
        assert outcome == "not_admitted"

    asyncio.run(run())


def test_a_partial_reply_cannot_pass_as_a_complete_document(monkeypatch):
    factory = httpx.AsyncClient
    api = upstream.Upstream(SETTINGS)

    def read(reply, budget=8):
        transport = httpx.MockTransport(
            lambda _: asyncio.sleep(0, result=reply)
        )
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **options: factory(transport=transport, **options),
        )
        return asyncio.run(api._exchange("/v1/version", None, 2, budget))

    monkeypatch.setattr(upstream, "read_secret", lambda _: "a" * 64)
    assert read(httpx.Response(200, content=b"{}"))[0] == b"{}"
    with pytest.raises(upstream.UpstreamError):
        read(httpx.Response(200, content=b"{} "))
    with pytest.raises(upstream.UpstreamError) as busy:
        read(httpx.Response(429, headers={"X-Depositar-Turn-Charged": "1"}))
    assert busy.value.charged
    # The allowance ends before the exchange or as it starts.
    for budget, start in ((upstream.READ_MARGIN_SECONDS, 0), (8, 8)):
        monkeypatch.setattr(upstream, "monotonic", iter([0, start]).__next__)
        with pytest.raises(upstream.UpstreamError):
            read(httpx.Response(200), budget)


@pytest.mark.parametrize("failure", ["visitor", "eof", "timeout"])
def test_interrupted_upstream_closes_stream_and_client(monkeypatch, failure):
    closed = []

    class Reply(httpx.AsyncByteStream):
        async def __aiter__(self):
            try:
                yield b'{"status":'
                if failure == "visitor":
                    asyncio.current_task().cancel()
                    await asyncio.sleep(0)
                if failure == "timeout":
                    raise httpx.ReadTimeout("missing reply")
                raise httpx.RemoteProtocolError("early EOF")
            finally:
                closed.append("reader")

        async def aclose(self):
            closed.append("response")

    class Transport(httpx.MockTransport):
        async def aclose(self):
            closed.append("client")

    async def handle(request):
        return httpx.Response(200, stream=Reply())

    factory = httpx.AsyncClient
    monkeypatch.setattr(upstream, "read_secret", lambda _: "a" * 64)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **options: factory(transport=Transport(handle), **options),
    )
    error = (
        asyncio.CancelledError
        if failure == "visitor"
        else upstream.UpstreamError
    )
    with pytest.raises(error):
        asyncio.run(upstream.Upstream(SETTINGS).turn({"query": "氣候"}))
    assert closed == ["reader", "response", "client"]


def test_a_cancelled_loser_cannot_return_the_winners_offer():
    async def run():
        store = RedisSessions("example.test", "fixture")
        session = Session(
            0,
            version=1,
            overview_version=1,
            overview=OverviewRequest(
                query="Rain",
                catalog_manifest_sha256="b" * 64,
                dataset_ids=IDS[:2],
            ),
        )

        async def lost(*_):
            task.cancel("visitor")
            await asyncio.sleep(0)
            return False

        with (
            patch.object(store, "_load", return_value=(b"record", session)),
            patch.object(store, "_update", lost),
            patch.object(store, "_restore_overview") as restore,
        ):
            task = asyncio.create_task(store._take_overview("key", None, 1))
            with pytest.raises(asyncio.CancelledError, match="visitor"):
                await task
            restore.assert_not_awaited()
        await store.close()

    asyncio.run(run())


def test_cancellation_wins_even_if_returning_the_offer_fails():
    async def run():
        store = RedisSessions("example.test", "fixture")
        offer = OverviewRequest(
            query="Rain",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=IDS[:2],
        )
        session = Session(0, version=1, overview=offer, overview_version=1)
        failed = SessionError(503, "session_store_unavailable")
        with (
            patch.object(store, "_take_overview", return_value=session),
            patch.object(store, "_restore_overview", side_effect=failed),
            pytest.raises(asyncio.CancelledError, match="visitor"),
        ):
            async with store.overview("token", None, 1) as held:
                assert held.overview == offer
                raise asyncio.CancelledError("visitor")
        await store.close()

    asyncio.run(run())


def test_a_failed_release_cannot_hide_the_cancelled_claim(caplog):
    async def run(*_):
        store = RedisSessions("example.test", "fixture")
        failed = SessionError(503, "session_store_unavailable")
        with (
            patch.object(
                store, "_load_turn", return_value=(b"raw", Session(0), 0, 0)
            ),
            patch.object(
                store, "_script", side_effect=asyncio.CancelledError("visitor")
            ),
            patch.object(store, "_release_with_retry", side_effect=failed),
            pytest.raises(asyncio.CancelledError, match="visitor"),
        ):
            async with store.turn("token", 0, None):
                pytest.fail("The claim was cancelled")
        await store.close()

    audit = RequestAudit(run, {}, lambda _: pytest.fail("Unexpected recovery"))
    asyncio.run(audit({"type": "http", "path": "/"}, None, None))
    assert any("SessionError" in record.message for record in caplog.records)


def test_a_store_failure_is_not_a_cancelled_request(caplog):
    async def run(*_):
        store = RedisSessions("example.test", "fixture")
        failure = SessionError(503, "session_store_unavailable")
        with (
            patch.object(
                store, "_load_turn", return_value=(b"raw", Session(0), 0, 0)
            ),
            patch.object(store, "_script", side_effect=failure),
            patch.object(store, "_release_with_retry", side_effect=failure),
            pytest.raises(SessionError) as caught,
        ):
            async with store.turn("token", 0, None):
                pytest.fail("The claim failed")
        assert caught.value is failure
        await store.close()

    audit = RequestAudit(run, {}, lambda _: pytest.fail("Unexpected recovery"))
    asyncio.run(audit({"type": "http", "path": "/"}, None, None))
    assert not any(
        "SessionError" in record.message for record in caplog.records
    )


def test_the_first_cancellation_survives_a_second_during_cleanup():
    async def run():
        async def finish():
            parent.cancel("second")
            await asyncio.sleep(0)

        async def wait():
            child = asyncio.create_task(finish())
            await join_cleanup(child, asyncio.CancelledError("first"))

        parent = asyncio.create_task(wait())
        with pytest.raises(asyncio.CancelledError, match="first"):
            await parent

    asyncio.run(run())


def test_cancelled_turn_propagates_after_the_lease_is_released():
    async def run():
        store = RedisSessions("example.test", "fixture")
        with (
            patch.object(store, "_claim", return_value=Session(0)),
            patch.object(store, "_release_with_retry") as release,
            pytest.raises(asyncio.CancelledError, match="visitor"),
        ):
            async with store.turn("token", 0, None):
                raise asyncio.CancelledError("visitor")
        release.assert_awaited_once()
        await store.close()

    asyncio.run(run())


@settings(max_examples=28)
@given(
    topic=st.sampled_from(["河川水質", "Taipei rainfall", "臺灣 ERA5"]),
    row=st.sampled_from(CATALOG_ROWS),
    files=st.permutations(["PDF", "TIFF", "CSV"]),
    mode=st.sampled_from(["any", "all"]),
    group=st.sampled_from(
        ["formats_include", "formats_exclude", "language_include"]
    ),
)
def test_chips_and_restored_search_preserve_conditions(
    topic, row, files, mode, group
):
    publisher, types, languages, _, year = row
    state = SearchState.model_validate(
        {
            "topic": topic,
            "time": {"start": year, "end": year},
            "place": "county:63000",
            "publisher": {"include": [publisher]},
            "data_type": {"include": types},
            "language": {"include": languages},
            "formats": {
                "mode": mode,
                "include": files[:2],
                "exclude": files[2:],
            },
            "extensions": {"include": ["csv.gz"]},
        }
    )
    text = RetrievalText(query=topic, query_en=["water quality"])
    session = Session(0, state=state, version=1, retrieval_text=text)
    session.remember_search()
    session = decode_session(encode_session(session, shared=True))
    saved = PublicSavedSearch.model_validate(session.history[0].model_dump())
    visible = saved.model_dump(mode="json")
    visible_state = visible["state"]
    assert SearchState.model_validate(visible_state) == state
    store = Sessions()
    editor = PublicConditionEditor.model_validate(
        _condition_editor(session, store)
    )
    ids = editor.model_dump(mode="json")["ids"]
    _edit(session, store, {"op": "remove", "id": ids[group]})
    assert group not in store.condition_ids(session)
    field, side = group.rsplit("_", 1)
    value = {"group": group, "values": visible_state[field][side]}
    if group == "formats_include":
        value["mode"] = mode
    _edit(session, store, {"op": "add", "value": value})
    assert session.state == state

    session.state = SearchState(topic="soil")
    restored = _edit(
        session, store, {"op": "restore", "version": visible["version"]}
    )
    assert session.state == state
    assert restored.retrieval_text == text
