"""Check what replies can expose or allow a client to cache."""

from tests.api.conversation.fixtures.boundary import BoundaryCase
from tests.support.dataset_fixtures import KEY


class ConversationBoundaryTests(BoundaryCase):
    def test_keys_in_query_string_are_rejected_and_responses_are_not_cached(
        self,
    ):
        response = self.client.get(
            "/v1/version?api_key=" + KEY, headers=self.headers
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(KEY, response.text)
        response = self.fixture.turn()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(len(response.headers["x-request-id"]), 32)

    def test_secret_rotation_and_unsafe_secret_permissions_fail_closed(self):
        self.fixture.key_file.write_text("2" * 64 + "\n")
        self.assertEqual(self.fixture.turn().status_code, 401)
        self.fixture.key_file.chmod(0o644)
        refused = self.fixture.turn()
        self.assertEqual(refused.status_code, 503)
        self.assertEqual(refused.headers["retry-after"], "2")
        self.assertFalse(self.fixture.backend.calls)

    def test_json_contract_does_not_negotiate_html_or_browsable_api(self):
        response = self.client.get(
            "/v1/version", headers={**self.headers, "Accept": "text/html"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(
            response.json()["revision"], self.fixture.settings.revision
        )
