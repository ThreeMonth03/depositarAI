"""Check public paths, protected routes and allowed HTTP methods."""

from tests.api.conversation.fixtures.boundary import BoundaryCase


class ConversationBoundaryTests(BoundaryCase):
    def test_public_liveness_and_authenticated_current_endpoints(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        for path in ("/readyz", "/v1/version", "/v1/turn"):
            self.assertEqual(self.client.get(path).status_code, 401)
        self.assertFalse(self.fixture.backend.calls)
        version = self.client.get("/v1/version", headers=self.headers).json()
        self.assertEqual(version["revision"], "a" * 40)
        self.assertEqual(version["catalog_manifest_sha256"], "b" * 64)
        self.assertFalse(version["free_text_search_answers"])
        self.assertEqual(version["filter_scope"], "index_prefilter")

    def test_retired_contracts_and_raw_model_endpoints_are_absent(self):
        for path in ("/v1/search", "/openapi.json", "/docs", "/api/chat"):
            response = self.client.get(path, headers=self.headers)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["error"]["code"], "not_found")
        self.assertEqual(
            self.client.get("/v1/turn", headers=self.headers).status_code, 405
        )
        self.assertFalse(self.fixture.backend.calls)

    def test_only_canonical_paths_and_declared_methods_are_supported(self):
        for method, path in (
            ("HEAD", "/healthz"),
            ("OPTIONS", "/v1/turn"),
            ("GET", "/v1/turn"),
            ("GET", "/v1/turn/"),
        ):
            response = self.client.request(method, path, headers=self.headers)
            self.assertEqual(
                response.status_code, 404 if path.endswith("/") else 405
            )
            self.assertEqual(response.headers["cache-control"], "no-store")
            if method != "HEAD":
                self.assertEqual(
                    response.json()["error"]["code"],
                    "not_found"
                    if path.endswith("/")
                    else "method_not_allowed",
                )
        self.assertFalse(self.fixture.backend.calls)
