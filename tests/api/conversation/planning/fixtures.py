"""Run a scripted planner through the HTTP and engine boundaries."""

import asyncio
import json
import unittest
from itertools import count
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import ShownRecord, TurnRequest
from depositarai.api.shared.config import Settings
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import (
    IDS,
    SHOWN_RECORDS,
    ConversationFixture,
    browse_bundle,
    in_memory,
)
from tests.support.dataset_fixtures import formats as format_state
from tests.support.model_requests import OurModel, dispatch

CENSUS = "度冬族群同步普查"
WATERBIRDS = {
    "topic": "水鳥",
    "time": {"start": "2011", "end": "2013"},
    "formats": format_state(["CSV"]),
}


def planner_requests(backend):
    return [
        payload
        for op, payload, _ in backend.calls
        if op == "conversation_plan"
    ]


class PlannerHTTPCase(ConversationHTTPCase):
    def retrieved(self):
        (payload,) = (
            sent for op, sent, _ in self.backend.calls if op == "retrieve"
        )
        return payload

    def planned_turn(
        self, query, *plans, state=WATERBIRDS, shown=(CENSUS,), **fields
    ):
        """Return a turn's reply and the messages that the planner read."""
        shown = [
            ShownRecord(rank=rank, dataset_id=dataset, title=title)
            for rank, dataset, title in zip(count(1), IDS, shown, strict=False)
        ]
        call, left = self.backend.call, [*plans]

        async def answer(operation, payload, timeout):
            if operation == "conversation_plan":
                self.backend.plan = left.pop(0)
                if isinstance(self.backend.plan, Exception):
                    raise self.backend.plan
            return await call(operation, payload, timeout)

        self.backend.calls.clear()
        with (
            patch(SHOWN_RECORDS, return_value=shown),
            patch.object(self.backend, "call", answer),
        ):
            fields.setdefault(
                "previous_dataset_ids", [record.dataset_id for record in shown]
            )
            reply = self.send(query=query, state=state, **fields)
        self.assertEqual([], left)
        return reply.json(), [
            json.loads(sent["message"])
            for sent in planner_requests(self.backend)
        ]


class PlanningCase(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
        )
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(self.settings, self.backend)

    def scripted_turn(self, query, *plans, first_search=False, **fields):
        shown = [
            ShownRecord(rank=1, dataset_id=IDS[0], title=CENSUS),
            ShownRecord(rank=2, dataset_id=IDS[1], title="水鳥"),
        ]
        self.backend.calls.clear()
        if first_search:
            shown = []
        request = TurnRequest(
            query=query,
            context=fields.pop("context", CLOCK),
            state={} if first_search else WATERBIRDS,
            previous_dataset_ids=[record.dataset_id for record in shown],
            **fields,
        )
        call, left = self.backend.call, list(plans)

        async def answer(operation, payload, timeout):
            if operation == "conversation_plan":
                plan = left.pop(0)
                if isinstance(plan, OurModel):
                    return dispatch(operation, payload, plan)
                self.backend.plan = plan
            return await call(operation, payload, timeout)

        with (
            patch("asyncio.to_thread", in_memory),
            patch(
                "depositarai.api.conversation.execute.periods.sealed_bundle",
                return_value=browse_bundle(),
            ),
            patch(SHOWN_RECORDS, return_value=shown),
            patch.object(self.backend, "call", answer),
            patch(
                "depositarai.api.conversation.file_quotes.answer",
                return_value=None,
            ),
        ):
            result = asyncio.run(self.engine.turn(request, "test"))
        self.assertEqual([], left)
        self.assertLessEqual(len(planner_requests(self.backend)), 2)
        return result
