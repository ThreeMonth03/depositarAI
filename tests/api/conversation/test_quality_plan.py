"""Check that the search quality plan expects answers that exist.

The plan runs against the live model, which CI does not have. Here a scripted
planner reads each message well, so only a stale expectation can fail.
"""

import json
import re

from depositarai.operations.shared.paths import repository_root
from depositarai.quality.contract import normalized
from tests.support.conversation_http import ConversationHTTPCase

PLAN = repository_root() / "tests/fixtures/search-quality.json"
SUBJECTS = re.compile("氣候|水質|交通|空氣品質|歷史地圖|土地利用|森林資源調查")
SCOPE = {"off_topic": "out_of_scope", "unsafe": "unsafe"}


class QualityPlanTests(ConversationHTTPCase):
    def test_a_good_planner_gets_every_expected_answer(self):
        for case in json.loads(PLAN.read_text(encoding="utf-8"))["cases"]:
            state = {}
            for turn in case["turns"]:
                query, expected = turn["query"], turn["expected"]
                reason = expected.get("reason", "none")
                subject = SUBJECTS.search(query)
                self.backend.scope = {"decision": SCOPE.get(reason, "search")}
                self.backend.plan = {
                    "kind": "clarify"
                    if reason == "missing_topic"
                    else ("new_search" if subject else "refine"),
                    "topic": subject and subject[0],
                }
                reply = self.send(query=query, state=state).json()
                with self.subTest(case=case["id"], query=query):
                    self.assertEqual(
                        (expected.get("status", "ok"), reason),
                        (reply["status"], reply["reason"]),
                    )
                    self.assertEqual(
                        normalized(expected), normalized(reply["state"])
                    )
                state = reply["state"]
