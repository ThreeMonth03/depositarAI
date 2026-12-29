"""Check error replies for invalid model data and backend exceptions."""

from unittest.mock import patch

from tests.api.conversation.fixtures.boundary import BoundaryCase
from tests.support.dataset_fixtures import KEY


class ConversationBoundaryTests(BoundaryCase):
    def test_invalid_model_plan_never_applies_its_fields(self):
        self.fixture.backend.plan |= {
            "model_data": "PRIVATE",
            "outside_schema": True,
        }
        with self.assertLogs("depositarai.api.conversation", level="WARNING"):
            response = self.fixture.turn()
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(
            ("degraded", "plan_unavailable"),
            (result["status"], result["reason"]),
        )
        self.assertEqual(result["state"]["topic"], "找氣候資料")
        self.assertIsNone(result["plan"])
        self.assertIsNone(result["search"]["applied_conditions"])
        self.assertNotIn("PRIVATE", response.text)
        calls = self.fixture.backend.calls
        self.assertEqual(
            [c[0] for c in calls],
            ["scope", "conversation_plan", "conversation_plan", "retrieve"],
        )
        self.assertEqual({}, calls[-1][1]["conditions"])

    def test_unexpected_backend_exception_has_no_diagnostic_or_secret_echo(
        self,
    ):
        with (
            patch.object(
                self.fixture.backend,
                "call",
                side_effect=RuntimeError("PRIVATE " + KEY),
            ),
            self.assertLogs("depositarai.api.conversation") as logs,
        ):
            response = self.fixture.turn()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "unavailable")
        self.assertNotIn("PRIVATE", response.text)
        self.assertNotIn(KEY, response.text)
        self.assertIn(response.headers["x-request-id"], logs.output[0])
        self.assertNotIn("PRIVATE", logs.output[0])
        self.assertNotIn(KEY, logs.output[0])

    def test_invalid_scope_response_cannot_reach_planning_or_echo_model_data(
        self,
    ):
        for verdict in (
            None,
            [],
            {},
            {"decision": "invented"},
            {"decision": "search", "model_data": "PRIVATE"},
        ):
            self.fixture.backend.calls.clear()
            self.fixture.backend.scope = verdict
            with self.assertLogs(
                "depositarai.api.conversation", level="WARNING"
            ):
                response = self.fixture.turn(state={"topic": "河川"})
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers.get_list("retry-after"), ["2"])
            self.assertEqual(response.json()["state"]["topic"], "河川")
            self.assertNotIn("PRIVATE", response.text)
            self.assertEqual(
                [c[0] for c in self.fixture.backend.calls], ["scope"]
            )
