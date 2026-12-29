"""Build an in-memory catalog and run questions through the planner."""

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.index import code_area_members
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import (
    ConversationFixture,
    browse_bundle,
    in_memory,
)

BROWSE = "depositarai.api.conversation.execute.periods"


def count_once(topic=None, **fields):
    """Count, and fail in the second try, which offers no count."""
    first = {"kind": "count", "topic": topic, **fields}
    failed = {"error": "planner_incomplete"}
    return lambda payload: failed if payload["second_try"] else first


def answer(reply: TurnResponse):
    return reply.followup_notice or reply.message


class CatalogCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.backend = ConversationFixture()
        settings = Settings(
            "a" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
        )
        self.engine = ConversationEngine(settings, self.backend)
        self.bundle = browse_bundle()
        self.rows = list(self.bundle.condition_metadata.values())
        self.engine.search.facets.bundle = self.bundle

        def members(settings, place):
            return code_area_members(self.bundle.condition_metadata, place)

        self.enterContext(patch(f"{BROWSE}.area_members", members))
        self.enterContext(
            patch(f"{BROWSE}.sealed_bundle", return_value=self.bundle)
        )

    def run_turn(self, session=None, **fields):
        return asyncio.run(
            self.engine.turn(TurnRequest(**fields), "test", session=session)
        )

    def ask(
        self,
        query,
        kind="count",
        topic=None,
        roles=None,
        back_to=None,
        **fields,
    ):
        self.backend.plan = {
            "kind": kind,
            "topic": topic,
            "roles": roles or {},
            **({"back_to": back_to} if back_to else {}),
        }
        self.backend.calls.clear()
        reply = self.run_turn(query=query, top_k=1, **fields)
        self.assertEqual(reply.reason, "catalog_count")
        previous = fields.get("state", SearchState())
        if reply.count_selection:
            self.assertEqual(reply.state, reply.count_selection.scope)
            self.assertEqual(reply.state, reply.plan.apply(previous))
            self.assertEqual("catalog-selection", reply.search.ranking)
            self.assertTrue(reply.followup_notice)
        else:
            self.assertIsNone(reply.plan)
            self.assertIsNone(reply.search)
            self.assertEqual(previous, reply.state)
        operations = ["scope", "conversation_plan"]
        if (
            (topic or getattr(fields.get("state"), "topic", ""))
            and topic != "發布者"
            and reply.status == "ok"
        ):
            operations.append("conversation_translate")
        self.assertEqual(operations, [op for op, *_ in self.backend.calls])
        return reply

    def _titles(self, titles):
        for index, doc in enumerate(self.bundle.documents):
            title = titles[index] if index < len(titles) else ""
            doc.update(title=title, notes="")

    def expand_count(self, page, *, withdraw=False):
        from depositarai.website_backend.sessions import (
            SESSION_FIELDS,
            Session,
            SessionRecord,
            Sessions,
            encode_session,
        )
        from depositarai.website_backend.turn import _project_result, _settle
        from depositarai.website_backend.user_turn import (
            upstream_turn,
            user_turn,
        )

        page = TurnResponse.model_validate_json(page.model_dump_json())
        session = Session(expires=1)
        _settle(session, page, TurnRequest(query="How many datasets?"))
        result = _project_result(session, page)
        self.assertNotIn("count_selection", result)
        self.assertNotIn("count_version", result)
        self.assertEqual(session.version, 1)
        if withdraw:
            self.withdraw(session)
        self.assertTrue(page.search.more_relevant)
        record = SessionRecord.model_validate_json(encode_session(session))
        restored = Session(
            expires=1,
            **{name: getattr(record, name) for name in SESSION_FIELDS},
        )
        request = upstream_turn(
            user_turn({"version": 1, "edit": {"op": "repeat"}, "top_k": 20}),
            restored,
            Sessions(),
            {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"},
        )
        self.backend.calls.clear()
        other = asyncio.run(self.engine.turn(request, "expanded"))
        self.assertEqual([], self.backend.calls)
        self.assertEqual(page.followup_notice, other.followup_notice)
        self.assertEqual(
            page.search.cards, other.search.cards[: len(page.search.cards)]
        )
        self.assertFalse(other.search.more_relevant)
        return other

    def withdraw(self, session):
        from depositarai.website_backend.trace import SearchTrace

        sink = SimpleNamespace(
            revoke=lambda *_: "complete",
            status=lambda _: {
                "capture_status": "revoked",
                "deletion_status": "complete",
            },
        )
        settings = SimpleNamespace(trace_limits=SimpleNamespace(ttl_seconds=1))
        trace = SearchTrace(settings, sink)

        session.shared_search_id = "shared"
        trace.withdraw(session)
        self.assertIsNone(session.pending_count)
        self.assertEqual("complete", session.deletion_status)
