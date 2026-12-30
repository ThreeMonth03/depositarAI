"""Check what the types for the browser can't say.

web/src/generated has all fields of the replies, and web-contract.sh --check
compares them.
"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.api.conversation.wire.turn_plan import CatalogTurnPlan
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import (
    CountSelection,
    EligibilityReply,
    SearchState,
    TurnRequest,
)
from depositarai.api.retrieval.schemas import RetrievalResponse, RetrievalText
from depositarai.api.shared.admission import (
    CLIENT_HEADER,
    NETWORK_HEADER,
    SESSION_EXPIRY_HEADER,
    SESSION_HEADER,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.stages import StageTrace
from depositarai.http_server.app_events import EVENT_SESSION_HEADER
from depositarai.trace.contract import CaptureChoice
from depositarai.transport.version import COUNT_SELECTION_VERSION
from depositarai.website_backend.boundary import internal_error, problem
from depositarai.website_backend.public_models import (
    PublicConditionEditor,
    PublicConditionIds,
)
from depositarai.website_backend.public_reply import (
    browser_turn,
    data_version,
    filter_headers,
    public_reply,
)
from depositarai.website_backend.session_status import (
    _condition_editor,
    needs_same_catalog,
    session_status,
)
from depositarai.website_backend.sessions import (
    SavedReply,
    Session,
    SessionError,
)
from depositarai.website_backend.trace import SearchTrace, source_revision
from depositarai.website_backend.turn import _project_result, _settle
from depositarai.website_backend.upstream import (
    Upstream,
    UpstreamError,
    _overview_matches,
)
from depositarai.website_backend.visitor_data import read_features
from tests.support.dataset_fixtures import IDS
from tests.support.web_support import SETTINGS

from .search_replies import full_search_reply, recovery_request
from .trace.fixtures import MemorySink


def _count():
    return CountSelection(
        scope=SearchState(topic="Rain", formats={"include": ["PDF"]}),
        forms=["Rain"],
        reference=False,
        quoted=[],
        basis="Rain, PDF",
        lang=1,
    )


class PublicModelTests(unittest.TestCase):
    def test_only_a_commit_can_identify_a_shared_search(self):
        self.assertEqual("a" * 40, source_revision("a" * 40))
        self.assertIsNone(source_revision("development"))

    def test_editor_accepts_what_the_website_sends(self):
        sessions = Mock()
        sessions.condition_ids.return_value = {}
        sent = _condition_editor(Mock(), sessions)
        editor = PublicConditionEditor.model_validate(sent)
        self.assertEqual(sent, editor.model_dump(exclude_unset=True))

    def test_format_match_needs_a_positive_filter(self):
        search = full_search_reply().search.model_dump()
        applied = search["applied_conditions"]
        group = applied["formats"]
        group["exclude"] = ["ZIP"]
        RetrievalResponse.model_validate(search)
        group["include"] = []
        with self.assertRaisesRegex(ValidationError, "format match"):
            RetrievalResponse.model_validate(search)

    def test_a_turn_names_its_visitor_network_and_session(self):
        upstream = Upstream(SETTINGS)
        session = ScoreCacheSessionKey("cache", 123, "event")
        with patch.object(upstream, "_post", AsyncMock()) as post:
            asyncio.run(upstream.turn({}, "visitor", "network", session))
        sent = post.await_args.kwargs["admission"]
        names = {
            CLIENT_HEADER: "visitor",
            NETWORK_HEADER: "network",
            SESSION_HEADER: "cache",
            SESSION_EXPIRY_HEADER: "123",
            EVENT_SESSION_HEADER: "event",
        }
        self.assertEqual(names, {key: sent.get(key) for key in names})

    def test_a_summary_with_a_sentence_from_the_record_is_shown(self):
        trace = StageTrace()
        trace.overview_candidate([1], "no_match")
        trace.overview_candidate([2], "metadata_fallback")
        stage = trace.overview_data(IDS[:2], "ok")
        self.assertEqual([False, True], stage["dataset_cited"])
        summary = OverviewResponse(
            status="ok",
            sentences=[{"text": "Rain", "sources": [2]}],
            revision="b" * 40,
        )
        self.assertTrue(_overview_matches(summary, stage))

    def test_only_consented_judged_turns_reach_the_writer(self):
        sink = MemorySink()
        trace = SearchTrace(SETTINGS, sink)
        context = {
            "reference_time": "2026-01-01T00:00:00Z",
            "timezone": "UTC",
        }
        data = {"query": "氣候", "top_k": 5, "context": context}
        self.assertIsNone(trace.begin(Session(1), data))
        session = Session(1, capture_enabled=True, shared_search_id="a" * 32)
        session.consent_version = "search-trace-v3"
        session.consented_at = context["reference_time"]
        answer = full_search_reply()
        snapshot = trace.begin(session, data)
        trace.finish(session, snapshot, answer, 0)
        answer.log_without_question = False
        snapshot = trace.begin(session, data)
        session.state = answer.state = answer.plan.apply(session.state)
        session.advance_turn()
        trace.withdraw(session)
        trace.finish(session, snapshot, answer, 0)
        self.assertIsNone(trace.begin(session, data))
        self.assertEqual([], sink.gaps)
        self.assertEqual([], sink.events)

    def test_recovery_requires_every_source_to_be_public(self):
        api = Upstream(SETTINGS)
        trace = SearchTrace(SETTINGS, None)
        session = Session(1, version=1)
        store = SimpleNamespace(reconcile=AsyncMock())
        request = recovery_request()
        cards = full_search_reply().model_dump()["search"]["cards"]
        committed = {"status": "committed", "version": 1}
        for result, record in (
            ({"search": {"cards": cards}}, None),
            ({"reason": "catalog_metadata"}, IDS[0]),
            ({"quotes": [{"dataset_id": IDS[1]}]}, None),
            # Without its dataset, nobody asks the search API about it.
            ({"reason": "catalog_metadata"}, None),
        ):
            saved = SavedReply(revision="a", result=result, context_used={})
            saved.catalog_record_id = record
            store.reconcile.return_value = (session, "committed", saved)
            outcome = EligibilityReply(status="ineligible")
            with patch.object(api, "_post", return_value=outcome):
                read = session_status(request, store, trace, api)
                self.assertEqual(committed, asyncio.run(read).data)
            if saved.result.get("reason") and record is None:
                continue
            # Nobody can tell now, so the page asks again and shows nothing.
            outcome = EligibilityReply(status="unavailable")
            with (
                patch.object(api, "_post", return_value=outcome),
                self.assertRaises(SessionError) as waiting,
            ):
                asyncio.run(session_status(request, store, trace, api))
            self.assertEqual(429, waiting.exception.status)

        offers = [{"example": {"dataset_id": IDS[0]}}, {"group": "time"}]
        saved.result = {"search": {"cards": [], "filter_suggestions": offers}}
        with patch.object(api, "eligible", side_effect=UpstreamError):
            reply = asyncio.run(session_status(request, store, trace, api))
        shown = reply.data["result"]["search"]["filter_suggestions"]
        self.assertEqual([offers[1]], shown)
        self.assertEqual(offers, saved.result["search"]["filter_suggestions"])

        # Without a catalog version, nobody knows if the count still holds.
        saved.result = {"catalog_count": True}
        with patch.object(api, "catalog_snapshot", return_value=None):
            read = session_status(request, store, trace, api)
            self.assertEqual(committed, asyncio.run(read).data)

    def test_only_a_whole_lowercase_digest_gets_a_data_version(self):
        key = "1" * 64
        digest = "a9" * 32
        self.assertIsNotNone(data_version(digest, key))
        for invalid in (
            None,
            digest.upper(),
            "g" + digest[1:],
            "x" + digest,
            digest + "0",
            digest + "\n",
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(data_version(invalid, key))

    def test_turn_headers_survive_the_public_boundary(self):
        headers = {
            "X-Search-Summary": "ready",
            "X-Search-Turn-Status": "committed",
            "X-Depositar-Quota-Refund": "proof",
            "X-Depositar-Turn-Charged": "1",
        }
        sent = {**headers, "X-Search-Turn": "private"}
        filter_headers(sent)
        self.assertEqual(headers, sent)

    def test_cards_without_manifest_hide_data_version_and_map_warnings(self):
        result = full_search_reply().model_dump()
        search = result["search"]
        search.pop("catalog_manifest_sha256")
        search["data_version"] = "data-" + "c" * 24
        search["warnings"] = ["unknown", "rerank_timeout"]
        reply = browser_turn(
            {
                "version": 1,
                "context_used": {
                    "reference_date": "2026-01-01",
                    "timezone": "UTC",
                },
                "result": result,
            },
            SETTINGS.key_file,
        )
        public = reply["result"]["search"]
        self.assertNotIn("data_version", public)
        self.assertEqual(["rerank_fallback"], public["warnings"])

    def test_only_a_complete_catalog_identity_can_recover_a_count(self):
        api = Upstream(SETTINGS)
        info = {
            "catalog_manifest_sha256": "a" * 64,
            "eligibility": {"sha256": "b" * 65},
        }
        with (
            patch.object(api, "_version", return_value=info),
            patch.object(api, "_post") as post,
        ):
            self.assertIsNone(asyncio.run(api.catalog_snapshot()))
            count = _count()
            request = ConditionEditRequest(
                state=count.scope, edit={"op": "repeat"}, count_selection=count
            )
            with self.assertRaises(UpstreamError):
                asyncio.run(api.turn(request.model_dump()))
        post.assert_not_awaited()

    def test_count_recovery_binds_both_digests_in_order(self):
        api = Upstream(SETTINGS)
        info = {
            "catalog_manifest_sha256": "a" * 64,
            "eligibility": {"sha256": "b" * 64},
        }
        with patch.object(api, "_version", return_value=info):
            snapshot = asyncio.run(api.catalog_snapshot())
            self.assertEqual(("a" * 64, "b" * 64), snapshot)
            info["eligibility"] = None
            self.assertIsNone(asyncio.run(api.catalog_snapshot()))

    def test_a_follow_up_cannot_borrow_a_different_counts_filters(self):
        count = _count()
        session = Session(expires=1, state=count.scope, current_count=count)
        turn = session.previous_turn()
        request = TurnRequest(query="How many?", state=count.scope, **turn)
        self.assertEqual(count, request.previous_count)
        with self.assertRaisesRegex(ValidationError, "saved search"):
            TurnRequest(
                query="How many?", state=SearchState(topic="Rain"), **turn
            )

    def test_only_the_latest_contract_can_continue_a_count(self):
        api = Upstream(SETTINGS)
        count = _count().model_copy(
            update={
                "kind": "years",
                "translation_failed": True,
                "added_fields": ["formats"],
            }
        )
        turn = TurnRequest(
            query="How many?", state=count.scope, previous_count=count
        ).model_dump()
        edit = ConditionEditRequest(
            state=count.scope, edit={"op": "repeat"}, count_selection=count
        ).model_dump()
        for version in (39, 40):
            with (
                self.subTest(version=version),
                patch.object(api, "_contract", return_value=version),
            ):
                sent = asyncio.run(api._turn_payload(turn))
                selection = asyncio.run(api._turn_payload(edit))[
                    "count_selection"
                ]
                if version == 39:
                    self.assertNotIn("previous_count", sent)
                    self.assertEqual(_count().model_dump(), selection)
                    self.assertEqual(
                        _count(), CountSelection.model_validate(selection)
                    )
                else:
                    self.assertEqual(
                        count.model_dump(), sent["previous_count"]
                    )
                    self.assertEqual(count.model_dump(), selection)
                self.assertEqual(count.model_dump(), edit["count_selection"])

    def test_a_filter_change_cannot_reuse_the_old_count(self):
        count = _count()
        edit = {"op": "remove", "group": "formats_include"}
        session = Session(expires=1, state=count.scope, current_count=count)
        self.assertIsNone(session.previous_search(edit)["count_selection"])
        with self.assertRaises(ValidationError):
            ConditionEditRequest(
                state=count.scope, edit=edit, count_selection=count
            )

    def test_only_the_version_of_the_count_can_open_it(self):
        session = Session(
            expires=1,
            version=2,
            pending_count=_count(),
            retrieval_text=RetrievalText(query="Wind"),
        )
        with self.assertRaises(SessionError):
            session.saved_search(1)
        self.assertIsNone(session.saved_search(2).retrieval_text)
        self.assertEqual(
            session.pending_count, session.saved_search(2).count_selection
        )

    def test_a_count_answer_after_withdrawal_has_no_open_action(self):
        session = Session(expires=1, deletion_status="complete")
        reply = TurnResponse(
            status="ok",
            reason="catalog_count",
            message="Rain",
            state=session.state,
            revision="b" * 40,
            count_selection=_count(),
        )
        _settle(session, reply, TurnRequest(query="How many?"))
        self.assertIsNone(session.pending_count)
        self.assertNotIn("count_version", _project_result(session, reply))
        with self.assertRaisesRegex(ValidationError, "only a count"):
            TurnResponse.model_validate(
                reply.model_dump() | {"status": "clarification_required"}
            )

    def test_a_count_or_an_agent_depends_on_the_whole_catalog(self):
        """Any other page can come back while its own datasets are shown."""
        browse = {"ranking": "catalog-selection"}
        found = {"ranking": "opensearch-haystack-rrf"}
        notice = {"followup_notice": "5 datasets match."}
        for result, whole in (
            ({"catalog_count": True}, True),
            ({"reason": "agent_answer"}, True),
            ({"reason": "catalog_metadata"}, False),
            ({"search": browse, **notice}, True),
            ({"search": browse}, False),
            ({"search": found, **notice}, False),
        ):
            with self.subTest(result=result):
                self.assertEqual(whole, needs_same_catalog(result))

    def test_a_count_can_open_at_the_first_supported_contract(self):
        upstream = Upstream(SETTINGS)
        count = _count()
        request = ConditionEditRequest(
            state=count.scope, edit={"op": "repeat"}, count_selection=count
        )
        info = {"conversation_contract_version": COUNT_SELECTION_VERSION}
        with (
            patch.object(upstream, "_version", AsyncMock(return_value=info)),
            patch.object(upstream, "_post", AsyncMock()) as post,
        ):
            asyncio.run(upstream.turn(request.model_dump()))
        self.assertEqual(
            count.model_dump(), post.await_args.args[1]["count_selection"]
        )

    def test_an_earlier_link_uses_the_last_available_topic(self):
        session = Session(
            expires=1, state=SearchState(topic="Rain"), version=1
        )
        session.remember_search()
        session.state = SearchState(topic="Snow")
        session.advance_turn()
        session.remember_search()
        session.state = SearchState(topic="Wind")
        reply = TurnResponse(
            status="ok",
            reason="earlier_search",
            message="Rain",
            state=session.state,
            revision="b" * 40,
            plan=CatalogTurnPlan(
                action="ask_about_earlier_search",
                earlier_search=2,
                record_rank=None,
            ),
        )
        self.assertEqual(
            1, _project_result(session, reply)["earlier_search_version"]
        )
        reply.plan.earlier_search = 1
        self.assertEqual(
            2, _project_result(session, reply)["earlier_search_version"]
        )
        session.history = ()
        self.assertNotIn(
            "earlier_search_version", _project_result(session, reply)
        )

    def test_only_temporary_errors_suggest_a_retry(self):
        for status, code, retry in (
            (429, "busy", "7"),
            (503, "upstream_unavailable", "7"),
            (408, "request_timeout", None),
        ):
            response = problem(status, code, retry_after=7)
            self.assertEqual(retry, response.get("Retry-After"))
            self.assertEqual("no-store", response["Cache-Control"])
        failure = internal_error({})
        self.assertEqual(503, failure.status_code)
        self.assertEqual("2", failure["Retry-After"])
        self.assertEqual("no-store", failure["Cache-Control"])

    def test_withdrawal_removes_the_count_link_from_a_lost_reply(self):
        session = Session(
            expires=1,
            version=1,
            shared_search_id="shared",
            pending_count=_count(),
            saved_reply=SavedReply(
                revision="a" * 40,
                result={"catalog_count": True, "count_version": 1},
                context_used={},
            ),
        )
        SearchTrace(SETTINGS, MemorySink()).withdraw(session)
        with self.assertRaises(SessionError):
            session.saved_search(1)
        self.assertNotIn("count_version", session.saved_reply.result)

    def test_withdrawal_removes_the_earlier_link_from_a_lost_reply(self):
        session = Session(
            expires=1,
            shared_search_id="shared",
            saved_reply=SavedReply(
                revision="a" * 40,
                result={"message": "Rain", "earlier_search_version": 1},
                context_used={},
            ),
        )
        SearchTrace(SETTINGS, MemorySink()).withdraw(session)
        self.assertEqual({"message": "Rain"}, session.saved_reply.result)

    def test_literal_search_reaches_the_public_policy(self):
        policy = {
            "available": False,
            "consent_version": "search-trace-v3",
            "retention_days": 7.0,
            **read_features({"WEB_LITERAL_SEARCH": "1"}),
        }
        reply = public_reply("tracePolicy", policy)
        self.assertTrue(reply["features"]["literal_search"])
        self.assertFalse(reply["features"]["ai_summary"])
        self.assertNotIn("ai_services", reply)

    def test_open_page_can_continue_after_sharing_is_refused(self):
        old = {"capture": True, "notice_version": "search-trace-v3"}
        choice = CaptureChoice.model_validate(old)
        self.assertEqual(choice.consent_version, old["notice_version"])
        with self.assertRaises(ValidationError):
            CaptureChoice.model_validate(
                {**old, "consent_version": choice.consent_version}
            )
        session = {
            "token": "a" * 43,
            "version": 0,
            "extensions": 0,
            "expires_in": 1800,
            "max_turns": 20,
            "trace": {
                "enabled": False,
                "shared_search_id": None,
                "consent_version": choice.consent_version,
                "retention_days": 7.0,
                "capture_status": "network_limit",
                "deletion_status": "none",
            },
        }
        reply = public_reply(
            "session", session, request=SimpleNamespace(data=old, headers={})
        )
        self.assertEqual(reply["trace"]["capture_status"], "visitor_limit")
        self.assertNotIn("extensions", reply)
        self.assertEqual(
            reply["trace"]["notice_version"], old["notice_version"]
        )
        self.assertIsNone(reply["trace"]["test_session_id"])
        current = public_reply("session", session)
        self.assertEqual(current["trace"]["capture_status"], "network_limit")
        self.assertEqual(0, current["extensions"])

    def test_condition_id_can_be_omitted_but_cannot_be_null(self):
        model = PublicConditionIds.model_validate({})
        self.assertEqual({}, model.model_dump(mode="json", exclude_unset=True))
        with self.assertRaises(ValidationError):
            PublicConditionIds.model_validate({"time": None})
