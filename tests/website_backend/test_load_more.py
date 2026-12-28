"""Load more, through the website and the API: the cards on the page stay."""

import re
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx

from depositarai import eligibility
from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.catalog import CatalogLookups
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import public_key_index
from depositarai.reranker.contract import rank_scores
from depositarai.trace.worker import TraceSink
from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.upstream import Upstream
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    ConversationFixture,
    ConversationHTTPFixture,
    condition_document,
    condition_parts,
    report,
    result,
)
from tests.support.web_support import ORIGIN, SETTINGS
from tests.trace.fixtures import NOTICE_VERSION

SUBJECT = "潮間帶調查"
NEWEST = "找最新的潮間帶調查資料"
DATASETS = 14
FIRST_PAGE = 10


def dataset_id(number: int):
    return result(number, 1.0)["dataset_id"]


class Catalog(ConversationFixture):
    """Fourteen datasets. The first is the most relevant and the oldest."""

    def __init__(self):
        super().__init__()
        self.plan = {"kind": "new_search", "topic": SUBJECT}
        self.scores = {n: 6 - n / 10 for n in range(1, DATASETS + 1)}
        # A search finds these only when it asks for their exact ID.
        self.only_by_id = set()
        self.reranks = True
        self.titles = {}

    def rows(self):
        for number in sorted(self.scores):
            yield {
                **result(number, 1 / number),
                "title": self.titles.get(number, f"{SUBJECT} {number}"),
                "metadata_modified": f"{2000 + number}-06-01T00:00:00",
                "temporal_coverage": {
                    "start": str(2000 + number),
                    "end": str(2000 + number),
                    "status": "complete",
                },
            }

    @property
    def bundle(self):
        rows = list(self.rows())
        return SimpleNamespace(
            documents=rows,
            by_id={row["dataset_id"]: row for row in rows},
            display={},
            condition_metadata={
                row["dataset_id"]: {
                    **condition_document("2020", "2020", formats=["CSV"]),
                    "title": row["title"],
                }
                for row in rows
            },
            manifest_sha256="b" * 64,
        )

    def _retrieve(self, payload: dict[str, Any], settings: Settings):
        exact = set(payload.get("exact_ids", ()))
        known = {dataset_id(number) for number in self.scores}
        # The index refuses the search when it doesn't know an exact ID.
        assert exact <= known, "exact recall IDs disagree with the catalog"
        hidden = {dataset_id(number) for number in self.only_by_id} - exact
        found = report(payload["query"], conditions=payload["conditions"])
        found["manifest_sha256"] = settings.manifest_sha256
        found["results"] = [
            row
            for row in self.rows()
            if row["dataset_id"] not in hidden.union(payload["withdrawn"])
        ]
        return found

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        reply = await super().call(operation, payload, timeout)
        if operation == "condition_states":
            states = dict.fromkeys(payload["ids"], "match")
            parts = condition_parts(states, payload["conditions"])
            return {**reply, "states": states, "parts": parts}
        if operation != "rerank":
            return reply
        if not self.reranks:
            raise BackendFailure("no reranker")
        numbers = (
            int(re.search(r"第 (\d+) 個候選", passage)[1])
            for passage in payload["passages"]
        )
        return rank_scores([self.scores[number] for number in numbers])


class LoadMoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.withdraw()
        self.catalog = Catalog()
        api = ConversationHTTPFixture(
            self, self.catalog, eligibility_root=self.root
        )
        transport = httpx.ASGITransport(
            app=create_api(api.settings, self.catalog)
        )
        client = httpx.AsyncClient
        self.enterContext(
            patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                side_effect=lambda **settings: client(
                    **{"transport": transport, **settings}
                ),
            )
        )
        for module in ("catalog_answers", "execute.periods"):
            self.enterContext(
                patch(
                    f"depositarai.api.conversation.{module}.sealed_bundle",
                    side_effect=lambda _: self.catalog.bundle,
                )
            )
        self.enterContext(
            patch(
                "depositarai.api.conversation.catalog_answers.lookups",
                side_effect=lambda _: CatalogLookups(
                    public_key_index(self.catalog.rows(), {}), {}
                ),
            )
        )
        self.upstream = Upstream(replace(SETTINGS, key_file=api.key_file))
        self.client = ASGITestClient(
            create_app(SETTINGS, self.upstream, Sessions()),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.start()

    def start(self):
        self.headers = {"Origin": ORIGIN}
        reply = self.client.post("/api/session", json={}, headers=self.headers)
        self.headers["Authorization"] = "Bearer " + reply.json()["token"]
        self.version = 0

    def withdraw(self, *numbers: int):
        entry = {"evidence": "manual", "observed_at": "2026-12-05T12:00:00Z"}
        (self.root / eligibility.FILE_NAME).write_bytes(
            eligibility.encode(
                len(numbers), {dataset_id(n): entry for n in numbers}
            )
        )

    def send(self, **turn: Any):
        """Run one turn and return the numbers of its datasets, in order."""
        response = self.client.post(
            "/api/turn",
            json={"version": self.version, "top_k": FIRST_PAGE, **turn},
            headers=self.headers,
        )
        self.assertEqual(200, response.status_code, response.text)
        self.version += 1
        self.search = response.json()["result"]["search"]
        cards = self.search["cards"]
        self.assertEqual(
            list(range(1, len(cards) + 1)), [card["rank"] for card in cards]
        )
        return [int(card["dataset_id"][-12:]) for card in cards]

    def load_more(self):
        self.catalog.calls.clear()
        return self.send(edit={"op": "repeat"}, top_k=20)

    def searched_ids(self):
        """Return the exact IDs that the last search asked the index for."""
        (payload,) = (
            payload
            for operation, payload, _ in self.catalog.calls
            if operation == "retrieve"
        )
        return payload.get("exact_ids", [])

    def test_the_newest_first_stay_in_their_places(self):
        first = self.send(query=NEWEST)
        self.assertEqual([10, 9, 8, 7, 6, 5, 4, 3, 2, 1], first)
        self.assertEqual([*first, 11, 12, 13, 14], self.load_more())

    def test_failed_expansion_keeps_the_previous_page_for_retry(self):
        first = self.send(query=NEWEST)
        self.catalog.fail = "retrieve"
        failed = self.client.post(
            "/api/turn",
            json={
                "version": self.version,
                "top_k": 20,
                "edit": {"op": "repeat"},
            },
            headers=self.headers,
        )
        self.assertEqual(503, failed.status_code)
        self.assertEqual(
            "upstream_unavailable", failed.json()["error"]["code"]
        )
        self.catalog.fail = None
        self.assertEqual([*first, 11, 12, 13, 14], self.load_more())

    def test_the_dataset_of_a_typed_id_stays_first(self):
        self.catalog.only_by_id = {14}
        named = dataset_id(14)
        self.catalog.scope = {"decision": "search", "exact_ids": [named]}
        first = self.send(query=f"潮間帶調查，編號 {named}")
        self.assertEqual([14, *range(1, 10)], first)
        self.assertEqual([*first, 10, 11, 12, 13], self.load_more())
        # The list is already long, and it still doesn't move.
        self.assertEqual([*first, 10, 11, 12, 13], self.load_more())

    def test_two_datasets_of_typed_ids_both_stay(self):
        self.catalog.only_by_id = {13, 14}
        self.catalog.scores |= {13: 7, 14: 8}
        named = [dataset_id(13), dataset_id(14)]
        self.catalog.scope = {"decision": "search", "exact_ids": named}
        first = self.send(query="比較潮間帶調查 " + " 和 ".join(named))
        self.assertEqual([14, 13, *range(1, 9)], first)
        self.assertEqual([*first, 9, 10, 11, 12], self.load_more())
        self.assertEqual(named, self.searched_ids())

    def test_an_id_that_is_only_mentioned_does_not_lead(self):
        first = self.send(query=f"潮間帶調查，類似 {dataset_id(3)}")
        self.assertEqual(list(range(1, 11)), first)
        self.assertEqual([*first, 11, 12, 13, 14], self.load_more())
        self.assertEqual([], self.searched_ids())

    def test_weak_cards_stay_weak(self):
        self.catalog.scores = dict.fromkeys(self.catalog.scores, -13)
        first = self.send(query="潮間帶調查")
        self.assertEqual(0, self.search["relevant_count"])
        self.assertEqual([*first, 11, 12, 13, 14], self.load_more())
        self.assertEqual(0, self.search["relevant_count"])

    def test_a_dataset_that_is_gone_does_not_come_back(self):
        def withdraw():
            self.withdraw(10, 6)

        def refresh():
            del self.catalog.scores[10], self.catalog.scores[6]

        for leave in (withdraw, refresh):
            with self.subTest(leave=leave.__name__):
                self.withdraw()
                self.start()
                self.assertEqual(10, self.send(query=NEWEST)[0])
                leave()
                self.assertEqual(
                    [9, 8, 7, 5, 4, 3, 2, 1, 11, 12, 13, 14], self.load_more()
                )
                self.assertEqual([], self.searched_ids())

    def test_a_dataset_with_the_same_name_can_take_the_first_place(self):
        name = "河口生物圖鑑"
        self.catalog.plan = {"kind": "new_search", "topic": name}
        self.catalog.titles = dict.fromkeys((11, 12), name)
        self.catalog.scores[12] = -13
        first = self.send(query=f"找《{name}》")
        self.assertEqual([11, *range(1, 10)], first)
        self.withdraw(11)
        self.assertEqual([12, *range(1, 11), 13, 14], self.load_more())

    def test_more_cards_come_when_a_shown_one_is_not_found_again(self):
        first = self.send(query=NEWEST)
        self.catalog.only_by_id = {5}
        more = self.load_more()
        first.remove(5)
        self.assertEqual([*first, 11, 12, 13, 14], more)

    def test_another_search_starts_without_the_shown_cards(self):
        years = {"group": "time", "start_year": 2000, "end_year": 2025}
        relevant = list(range(1, FIRST_PAGE + 1))
        for turn in (
            {"edit": {"op": "add", "value": years}},
            {"query": "潮間帶調查"},
        ):
            with self.subTest(turn=turn):
                self.start()
                self.assertNotEqual(relevant, self.send(query=NEWEST))
                self.catalog.calls.clear()
                self.assertEqual(relevant, self.send(**turn))
                self.assertEqual([], self.searched_ids())

    def test_a_preferred_area_moves_only_the_new_cards(self):
        async def in_area(
            _engine: FacetLabels, _area: str, identifiers: Sequence[str]
        ):
            return {dataset_id(13)}.intersection(identifiers)

        self.enterContext(patch.object(FacetLabels, "supports_place", True))
        self.enterContext(
            patch.object(FacetLabels, "preferred_area_matches", in_area)
        )
        # Equal scores, so the area alone could move a card to the top.
        self.catalog.scores = dict.fromkeys(self.catalog.scores, 5)
        self.catalog.plan["roles"] = {"宜蘭縣": "include"}
        first = self.send(query="找宜蘭縣的潮間帶調查")
        self.assertEqual(list(range(1, 11)), first)
        self.assertEqual([*first, 13, 11, 12, 14], self.load_more())

    def test_a_shared_browse_records_load_more_without_a_subject(self):
        root = self.root / "records"
        sink = TraceSink(root)
        settings = replace(SETTINGS, trace_root=root)
        app = create_app(settings, self.upstream, Sessions(), sink)
        self.client = self.enterContext(ASGITestClient(app))
        opened = self.client.post(
            "/api/session",
            headers={"Origin": ORIGIN},
            json={"capture": True, "consent_version": NOTICE_VERSION},
        ).json()
        self.headers["Authorization"] = "Bearer " + opened["token"]
        self.catalog.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"CSV": "include", "2020 年": "include"},
        }
        self.send(query="CSV、2020 年")
        self.load_more()
        self.client.close()
        assert sink.store is not None
        record = sink.store.export(opened["trace"]["shared_search_id"])
        self.assertEqual([], record["manifest"]["gaps"])
        first, more = record["events"]
        self.assertEqual(first["state_after"], more["state_before"])
        self.assertEqual("", more["input"]["query"])

    def test_browse_more_keeps_unknowns_after_confirmed_cards(self):
        self.catalog.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"CSV": "include", "2020 年": "include"},
        }
        bundle = self.catalog.bundle
        for number in (1, 2, 3, 4, 5, 14):
            bundle.condition_metadata[dataset_id(number)] = condition_document(
                formats=["CSV"]
            )
        with patch(
            "depositarai.api.conversation.execute.periods.sealed_bundle",
            return_value=bundle,
        ):
            first = self.send(query="CSV、2020 年")
            self.assertEqual([*range(13, 5, -1), 14, 5], first)
            self.assertEqual(
                {"match": 8, "unknown": 2, "outside": 0, "not_checked": 0},
                self.search["condition_counts"],
            )
            self.assertEqual([*first, 4, 3, 2, 1], self.load_more())
        self.assertEqual(6, self.search["condition_counts"]["unknown"])
        self.assertIsNone(self.search["relevant_count"])
        self.assertEqual(
            ["match"] * 8 + ["unknown"] * 6,
            [card["condition_status"] for card in self.search["cards"]],
        )

    def test_a_list_without_a_subject_keeps_its_cards(self):
        self.catalog.plan = {
            "kind": "new_search",
            "topic": None,
            "roles": {"CSV": "include", "2020 年": "include"},
        }
        newest = self.catalog.scores.pop(14)
        first = self.send(query="CSV、2020 年")
        self.assertEqual(list(range(13, 3, -1)), first)
        self.catalog.scores[14] = newest
        self.assertEqual([*first, 14, 3, 2, 1], self.load_more())

    def test_a_weaker_card_goes_behind_the_relevant_ones(self):
        self.catalog.reranks = False
        first = self.send(query="潮間帶調查")
        self.assertEqual(list(range(1, 11)), first)
        self.catalog.reranks = True
        self.catalog.scores |= {1: -13, 4: -14, 12: -15}
        more = self.load_more()
        self.assertEqual([2, 3, 5, 6, 7, 8, 9, 10, 11, 13, 14, 1, 4, 12], more)
        self.assertEqual(11, self.search["relevant_count"])
