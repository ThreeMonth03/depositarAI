"""Provide the land-use records and planned summary for language tests."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

from depositarai.api.conversation.overview import ask as overview
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import IDS, condition_document
from tests.support.overview_fixtures import draft

from .fixtures import ScoredFixture


class LandUseFixture(ScoredFixture):
    title = (
        "Water quality and multi-scale landscape metrics of 25 ponds "
        "in Taoyuan, Taiwan (2026)"
    )

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.plan = {
            "kind": "new_search",
            "topic": "土地利用",
            "roles": {"CSV": "include"},
        }
        self.documents = (
            {
                "dataset_id": IDS[0],
                "title": self.title,
                "notes": (
                    "Water quality and multi-scale landscape metrics of "
                    "25 ponds in Taoyuan, Taiwan using six land-use "
                    "categories."
                ),
                "resource_formats": ["CSV", "TXT", "XLSX", "ZIP"],
            },
            {
                "dataset_id": IDS[1],
                "title": "土地用分區",
                "resource_formats": ["JPEG", "RAR"],
            },
        )
        self.planner = Mock()
        self.planner.generate.return_value = {
            "status": "ok",
            "model_http_ms": 1.0,
            "visible_output": json.dumps(
                {
                    "datasets": [
                        draft(2, "提供 JPEG 檔，見 https://example.test"),
                        draft(1, "收錄池塘周圍的土地利用類別與景觀指標"),
                    ]
                }
            ),
        }

    async def call(self, operation, payload, timeout):
        if operation == "conversation_overview":
            self.calls.append((operation, payload, timeout))
            return await asyncio.to_thread(
                overview.generate, payload, self.planner, self.settings
            )
        if operation == "rerank" and len(payload["passages"]) != 5:
            scores = (5.0, 4.0)
            return rank_scores(
                [
                    next(
                        (
                            score
                            for document, score in zip(
                                self.documents, scores, strict=True
                            )
                            if document["title"] in passage
                        ),
                        -11.0,
                    )
                    for passage in payload["passages"]
                ]
            )
        value = await super().call(operation, payload, timeout)
        if operation == "retrieve":
            for row, document in zip(value["results"], self.documents):
                row.update(document)
            self.bundle = SimpleNamespace(
                documents=value["results"][:2],
                by_id={row["dataset_id"]: row for row in value["results"][:2]},
                condition_metadata={
                    IDS[0]: condition_document("2026-01", "2026-10"),
                    IDS[1]: condition_document(),
                },
            )
        if operation == "condition_states":
            for dataset_id, state in zip(
                IDS[:2], ("match", "unknown"), strict=True
            ):
                value["states"][dataset_id] = state
                value["parts"][dataset_id]["formats"] = state
        return value
