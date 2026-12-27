"""Exercise a browser edit and a saved search across the Redis wire."""

import asyncio
import json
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
from depositarai.website_backend.redis_sessions import RedisSessions, _decode
from depositarai.website_backend.session_status import _condition_editor
from depositarai.website_backend.sessions import (
    Session,
    SessionError,
    Sessions,
    encode_session,
)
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


def test_a_partial_reply_cannot_pass_as_a_complete_document(monkeypatch):
    factory = httpx.AsyncClient
    api = upstream.Upstream(SETTINGS)

    def read(body):
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, content=body)
        )
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **options: factory(transport=transport, **options),
        )
        return asyncio.run(api._exchange("/v1/version", None, 2, 8))

    monkeypatch.setattr(upstream, "read_secret", lambda _: "a" * 64)
    raw, _ = read(b"{}")
    assert raw == b"{}"
    with pytest.raises(upstream.UpstreamError):
        read(b"{} ")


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
    session = _decode(encode_session(session, shared=True))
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
