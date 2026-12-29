"""Check withdrawal at the conversation boundary under any site flow."""

import tempfile
import unittest
from pathlib import Path

from depositarai import eligibility
from depositarai.api.shared import catalog
from tests.support.dataset_fixtures import (
    ConversationFixture,
    ConversationHTTPFixture,
)

AT = "2026-12-05T12:00:00Z"


class WithdrawalCase(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.withdraw(version=0)
        catalog.clear()
        self.addCleanup(catalog.clear)
        self.backend = ConversationFixture()
        self.backend.plan["roles"] = {"2025 年": "include"}
        self.fixture = ConversationHTTPFixture(
            self,
            self.backend,
            query="找 2025 年的氣候資料",
            eligibility_root=self.root,
        )

    def withdraw(self, *ids: str, version: int = 1):
        (self.root / eligibility.FILE_NAME).write_bytes(
            eligibility.encode(
                version,
                {
                    key: {"evidence": "private", "observed_at": AT}
                    for key in ids
                },
            )
        )

    def check_withdrawn_datasets(self):
        # This index ignores the exclusion, as when a dataset is withdrawn
        # after recall; the final recheck must still remove it.
        before = self.fixture.turn(top_k=5).json()["search"]["cards"]
        withdrawn = before[0]["dataset_id"]
        self.withdraw(withdrawn)
        self.backend.calls.clear()
        response = self.fixture.turn(top_k=5)
        self.assertEqual(200, response.status_code, response.text)
        ids = [
            card["dataset_id"] for card in response.json()["search"]["cards"]
        ]
        self.assertNotIn(withdrawn, ids)
        self.assertEqual(
            [card["dataset_id"] for card in before[1:]], ids[: len(before) - 1]
        )
        checked = [
            call[1]["ids"]
            for call in self.backend.calls
            if call[0] == "condition_states"
        ]
        self.assertTrue(checked)
        self.assertNotIn(withdrawn, checked[0])
        version = self.fixture.client.get(
            "/v1/version", headers=self.fixture.headers
        ).json()
        self.assertEqual(
            {"version": 1, "count": 1},
            {key: version["eligibility"][key] for key in ("version", "count")},
        )
