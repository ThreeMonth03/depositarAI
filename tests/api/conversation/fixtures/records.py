import json
import unittest
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation import (
    actions,
)
from depositarai.api.conversation.cues import stated_rank
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.catalog.formats import format_evidence
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    formats,
    record_metadata,
    result,
)

KAOHSIUNG = "64000"
SETTINGS = Settings("a" * 40, "b" * 64, Path("/catalog"), Path("/unused"))


def resource(index: int, name: str, fmt: str, **fields: Any):
    return {
        "id": IDS[index],
        "name": name,
        "format": fmt,
        "description": "",
        "url": "https://example.test/file",
        "size": None,
        "created": "",
        "last_modified": "",
        **fields,
    }


def about_dataset(
    query: str, record: int | None = 1, kind: str = "record_question"
):
    """Plan a question about a shown dataset.

    The program itself reads a position such as 第二筆, so a request with one
    doesn't ask for the number.
    """
    return {"kind": kind} | ({} if stated_rank(query) else {"record": record})


def selection(
    *citations: tuple[int, Sequence[str]],
    status: str = "answer",
    order: str = "as_selected",
):
    return {
        "status": status,
        "order": order,
        "dataset": [],
        "citations": [
            {"resource": number, "fields": list(fields)}
            for number, fields in citations
        ],
    }


class CatalogRecordFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend = ConversationFixture()
        self.engine = ConversationEngine(SETTINGS, self.backend)
        self.docs = [
            {**result(1, 1.0), "title": "河口監測與製圖"},
            {**result(2, 0.5), "title": "沿岸鳥類圖鑑"},
        ]
        self.resources = {
            IDS[0]: [
                resource(2, "測站點位", "CSV", description="供繪製樣站位置。"),
                resource(3, "地圖包", "ZIP", size=132570),
                resource(4, "航拍_2024-02_整理.pdf", "PDF"),
                resource(5, "航拍_2024-03-12_整理.pdf", "PDF"),
                resource(6, "航拍_2024-03_整理.pdf", "PDF"),
            ],
            IDS[1]: [resource(2, "鳥類圖板", "PNG")],
        }
        self.sealed = self.start_patch(
            "depositarai.api.conversation.catalog_records.sealed_bundle"
        )
        self.bundle = self.sealed.return_value = SimpleNamespace(
            documents=self.docs,
            by_id={row["dataset_id"]: row for row in self.docs},
            condition_metadata={
                row["dataset_id"]: record_metadata(row["title"])
                for row in self.docs
            },
        )
        corpus = self.start_patch(
            "depositarai.api.conversation.catalog_records.catalog_display_metadata"
        )
        corpus.return_value = {
            key: {"resources": value, "process_step": "", "citation": {}}
            for key, value in self.resources.items()
        }
        self.metadata = corpus.return_value
        self.read_files()
        self.selection = selection((1, ["format"]))
        backend_call = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "conversation_catalog_answer":
                self.backend.calls.append((operation, payload, timeout))
                return (
                    self.selection(payload)
                    if callable(self.selection)
                    else (self.selection)
                )
            return await backend_call(operation, payload, timeout)

        self.backend.call = call

    def start_patch(self, target: str):
        mock = patch(target)
        self.addCleanup(mock.stop)
        return mock.start()

    def read_files(self):
        """Say what the names and the links of the files show."""
        for key, row in self.bundle.condition_metadata.items():
            files = self.metadata[key]["resources"]
            row["resource_evidence"] = [*map(format_evidence, files)]

    async def turn(
        self,
        query: str,
        record: int | None = 1,
        *,
        ids: Sequence[str] = IDS[:1],
        plan: dict[str, Any] | None = None,
        **context: Any,
    ):
        self.read_files()
        self.backend.calls.clear()
        self.backend.plan = plan or about_dataset(query, record)
        request = TurnRequest(
            query=query,
            state={
                "topic": "河口監測",
                "formats": formats(["PDF"]),
            },
            previous_dataset_ids=list(ids),
            **context,
        )
        return await self.engine.turn(request, "test")

    def choose(self, wanted: str, *fields: str):
        def selected(payload: dict[str, Any]):
            number = next(
                row["number"]
                for row in payload["resources"]
                if wanted in row["name"]
            )
            return selection((number, fields))

        self.selection = selected

    def shown(self):
        """Return the titles that the planner saw, by their number."""
        return json.loads(self.backend.calls[1][1]["message"])["shown"]

    def assert_calls(self, *names: str):
        self.assertEqual(list(names), [op for op, *_ in self.backend.calls])

    async def adjacent_turn(
        self, query: str, period: str | None = None, **kwargs: Any
    ):
        if period is not None:
            self.bundle.condition_metadata[IDS[0]]["temporal"] = {
                "start": period,
                "end": period,
            }
        with patch.object(actions, "sealed_bundle", return_value=self.bundle):
            return await self.turn(query, **kwargs)
