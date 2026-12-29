"""Check withdrawal before recall, during ranking and in the metrics."""

import time
from copy import deepcopy
from typing import Any

from depositarai import eligibility
from depositarai.api.shared.admission import SESSION_EXPIRY_HEADER
from depositarai.reranker.contract import rank_scores
from tests.api.conversation.fixtures.withdrawal import WithdrawalCase
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    ConversationHTTPFixture,
    report,
)


class RankedIndex(ConversationFixture):
    """An index of ranked datasets that excludes, during recall, the
    withdrawn IDs a retrieve request names."""

    def __init__(self, count: int):
        super().__init__()
        template = report("氣候", count=1)["results"][0]
        self.rows = []
        for number in range(1, count + 1):
            name = f"ranked-{number}"
            self.rows.append(
                {
                    **deepcopy(template),
                    "dataset_id": f"00000000-0000-4000-8000-{number:012d}",
                    "name": name,
                    "title": f"第 {number} 名的氣候資料",
                    "url": "https://data.depositar.io/dataset/" + name,
                    "rank_fusion_score": 1.0 / number,
                }
            )

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation != "retrieve":
            return await super().call(operation, payload, timeout)
        self.calls.append((operation, deepcopy(payload), timeout))
        excluded = set(payload.get("withdrawn", ()))
        value = report(payload["query"], conditions=payload["conditions"])
        value["results"] = [
            deepcopy(row)
            for row in self.rows
            if row["dataset_id"] not in excluded
        ][: payload["top_k"]]
        return value


class WithdrawalTests(WithdrawalCase):
    def test_metrics_read_projected_freshness_and_entry_count(self):
        response = self.fixture.client.get("/metrics")
        self.assertEqual(200, response.status_code)
        self.assertIn(
            "depositar_eligibility_checked_timestamp_seconds 0\n",
            response.text,
        )
        self.withdraw(IDS[0])
        (self.root / eligibility.CHECKED_AT).write_text("1796472000")
        response = self.fixture.client.get("/metrics")
        self.assertEqual(200, response.status_code)
        self.assertIn(
            "depositar_eligibility_checked_timestamp_seconds 1796472000\n",
            response.text,
        )
        self.assertIn("depositar_withdrawn_datasets 1\n", response.text)
        self.assertEqual(
            401, self.fixture.client.get("/v1/version").status_code
        )
        (self.root / eligibility.FILE_NAME).write_text("{")
        self.assertEqual(503, self.fixture.client.get("/metrics").status_code)

    def test_withdrawal_during_condition_verification_rebuilds_the_ranking(
        self,
    ):
        original = self.backend.call
        warned = False
        ranked = []

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            value = await original(operation, payload, timeout)
            if operation == "condition_states" and warned:
                self.withdraw(IDS[0])
            if operation == "rerank":
                ranked.append(payload["passages"])
                return rank_scores([2.0] * len(payload["passages"]))
            return value

        self.backend.call = call
        self.fixture.headers["X-Depositar-Session"] = "b" * 64
        self.fixture.headers[SESSION_EXPIRY_HEADER] = str(
            int(time.time() * 1000) + 60_000
        )
        self.assertEqual(200, self.fixture.turn().status_code)
        warned = True
        response = self.fixture.turn()
        self.assertEqual(200, response.status_code, response.text)
        search = response.json()["search"]
        self.assertEqual(
            IDS[1:5], [card["dataset_id"] for card in search["cards"]]
        )
        self.assertEqual([5, 4], [len(group) for group in ranked])
        self.assertEqual(ranked[0][1:], ranked[1])
        self.assertEqual(4, search["candidate_count"])
        self.assertEqual(4, search["relevant_count"])
        self.assertEqual(4, search["condition_counts"]["match"])
        self.assertEqual(0, search["condition_counts"]["unknown"])

    def test_withdrawal_during_reranking_fails_closed(self):
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                self.withdraw(IDS[0])
            return await original(operation, payload, timeout)

        self.backend.call = call
        response = self.fixture.turn()
        self.assertEqual(503, response.status_code)
        self.assertIsNone(response.json()["search"])

    def test_unrelated_withdrawal_during_ranking_keeps_cards_and_counts(self):
        before = self.fixture.turn().json()["search"]
        original = self.backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "rerank":
                self.withdraw("00000000-0000-4000-8000-000000000099")
            return await original(operation, payload, timeout)

        self.backend.call = call
        response = self.fixture.turn()
        self.assertEqual(200, response.status_code, response.text)
        after = response.json()["search"]
        for field in ("cards", "candidate_count", "condition_counts"):
            self.assertEqual(before[field], after[field])

    def test_withdrawn_datasets_never_reach_cards_or_condition_checks(self):
        self.check_withdrawn_datasets()

    def test_withdrawn_top_candidates_leave_full_eligible_results(self):
        # Twenty withdrawn datasets rank first, as many as the largest
        # candidate request; public datasets follow them.
        backend = RankedIndex(30)
        fixture = ConversationHTTPFixture(
            self, backend, eligibility_root=self.root
        )
        withdrawn = [row["dataset_id"] for row in backend.rows[:20]]
        self.withdraw(*withdrawn)
        response = fixture.turn(top_k=5)
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()["search"]
        self.assertEqual(
            [row["dataset_id"] for row in backend.rows[20:25]],
            [card["dataset_id"] for card in value["cards"]],
        )
        self.assertEqual(10, value["candidate_count"])
        self.assertEqual(
            [sorted(withdrawn)],
            [
                payload["withdrawn"]
                for operation, payload, _ in backend.calls
                if operation == "retrieve"
            ],
        )

    def test_unreadable_or_unmounted_list_fails_closed(self):
        for prepare in (
            (self.root / eligibility.FILE_NAME).unlink,
            lambda: (self.root / eligibility.FILE_NAME).write_bytes(b"{}"),
            lambda: self.withdraw(IDS[0], version=0),
        ):
            with self.subTest(prepare=prepare):
                prepare()
                self.backend.calls.clear()
                response = self.fixture.turn()
                self.assertEqual(503, response.status_code, response.text)
                self.assertEqual("unavailable", response.json()["status"])
                self.assertIsNone(response.json()["search"])
                # Nothing retrieved goes on to conditions or reranking.
                self.assertFalse(
                    {"condition_states", "rerank"}
                    & {call[0] for call in self.backend.calls}
                )
                self.assertEqual(
                    503,
                    self.fixture.client.get(
                        "/v1/version", headers=self.fixture.headers
                    ).status_code,
                )
        unmounted = ConversationHTTPFixture(
            self, ConversationFixture(), eligibility_root=self.root / "absent"
        )
        response = unmounted.turn()
        self.assertEqual(503, response.status_code, response.text)

    def test_explicit_empty_list_allows_search(self):
        response = self.fixture.turn()
        self.assertEqual(200, response.status_code, response.text)
        version = self.fixture.client.get(
            "/v1/version", headers=self.fixture.headers
        ).json()
        self.assertEqual(eligibility.EMPTY.report(), version["eligibility"])
