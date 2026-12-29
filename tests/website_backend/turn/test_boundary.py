"""Check the origin, authorization and body of browser requests."""

from tests.support.web_support import ORIGIN

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_origin_is_required_and_exact(self):
        for origin in (
            None,
            "null",
            "https://evil.test",
            ORIGIN + ".evil",
            ORIGIN + "/",
        ):
            headers = {"Origin": origin} if origin else {}
            self.assertEqual(
                self.client.post(
                    "/api/session", json={}, headers=headers
                ).status_code,
                403,
            )
        self.assertFalse(self.upstream.calls)

    def test_api_secrets_and_model_knobs_not_browser_inputs(self):
        for extra in (
            {"state": {}},
            {"context": {}},
            {"upstream": "http://evil"},
            {"model": "x"},
            {"top_k": 21},
            {"version": True},
            {"timezone": "bad/zone"},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(self.turn(**extra).status_code, 422)
        self.assertFalse(self.upstream.calls)

    def test_missing_expired_and_stale_tokens(self):
        response = self.client.post(
            "/api/turn",
            json={"query": "氣候", "version": 0},
            headers={"Origin": ORIGIN},
        )
        self.assertEqual(401, response.status_code)
        self.assertEqual("Bearer", response.headers["WWW-Authenticate"])
        self.assertEqual(self.turn(version=1).status_code, 409)
        self.store.delete(self.token)
        self.assertEqual(self.turn().status_code, 410)

    def test_reset_deletes_and_new_session_is_empty(self):
        self.turn()
        self.assertEqual(
            self.client.delete(
                "/api/session", headers=self.headers
            ).status_code,
            200,
        )
        new = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.assertEqual(self.store.get(new).state.topic, "")
        self.assertNotIn(self.token, self.store.items)

    def test_security_headers_and_no_store(self):
        headers = self.turn().headers
        self.assertIn("no-store", headers["cache-control"])
        self.assertIn(
            "frame-ancestors 'none'", headers["content-security-policy"]
        )
        self.assertIn("geolocation=()", headers["permissions-policy"])
        self.assertEqual("no-referrer", headers["referrer-policy"])
        self.assertNotIn("access-control-allow-origin", headers)

    def test_json_routes_keep_their_methods_and_ignore_browser_accept(self):
        response = self.client.get("/healthz", headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        for method, path, allowed in (
            ("HEAD", "/healthz", "GET"),
            ("OPTIONS", "/api/turn", "POST"),
            ("PUT", "/api/session", "GET, POST, PATCH, DELETE"),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.request(
                    method, path, headers=self.headers
                )
                self.assertEqual(response.status_code, 405)
                self.assertEqual(allowed, response.headers["Allow"])

    def test_non_post_bodies_are_rejected_before_views(self):
        for method, path in (
            ("GET", "/healthz"),
            ("GET", "/api/access"),
            ("HEAD", "/"),
            ("DELETE", "/api/session"),
        ):
            for length in ("0", "1"):
                with self.subTest(method=method, path=path, length=length):
                    response = self.client.request(
                        method,
                        path,
                        content=b"x",
                        headers={**self.headers, "Content-Length": length},
                    )
                    self.assertEqual(response.status_code, 400)
        self.assertFalse(self.upstream.calls)
        self.assertIn(self.token, self.store.items)
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(
            self.client.get("/api/access", headers=self.headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.delete(
                "/api/session", headers=self.headers
            ).status_code,
            200,
        )

    def test_body_bounds_duplicate_keys_and_compression(self):
        raw = b"{}".ljust(4096)
        reply = self.client.post(
            "/api/session",
            content=raw,
            headers={**self.headers, "Content-Type": "application/json"},
        )
        self.assertEqual(200, reply.status_code)
        for raw, expected in (
            (b"a" * 4097, 413),
            (b'{"query":"a","query":"b"}', 400),
        ):
            response = self.client.post(
                "/api/turn",
                content=raw,
                headers={**self.headers, "Content-Type": "application/json"},
            )
            self.assertEqual(response.status_code, expected)
        response = self.client.post(
            "/api/session",
            json={},
            headers={**self.headers, "Content-Encoding": "gzip"},
        )
        self.assertEqual(response.status_code, 415)
        response = self.client.post(
            "/api/session",
            json={},
            headers={**self.headers, "Content-Length": "02"},
        )
        self.assertEqual(
            (411, {"error": {"code": "length_required"}}),
            (response.status_code, response.json()),
        )

    def test_ambiguous_headers_query_strings_and_length_mismatch_are_rejected(
        self,
    ):
        for name, value in (
            ("Origin", ORIGIN),
            ("Host", "testserver"),
            ("Authorization", "Bearer " + self.token),
            ("Content-Type", "application/json"),
            ("Content-Length", "2"),
        ):
            headers = [
                ("Origin", ORIGIN),
                (name, value),
                (name, value),
                ("Content-Type", "application/json"),
            ]
            with self.subTest(name=name):
                self.assertEqual(
                    self.client.post(
                        "/api/session", content=b"{}", headers=headers
                    ).status_code,
                    400,
                )
        self.assertEqual(
            self.client.post(
                "/api/session?extra=1", json={}, headers=self.headers
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/session",
                content=b"{}",
                headers={
                    **self.headers,
                    "Content-Type": "application/json",
                    "Content-Length": "1",
                },
            ).status_code,
            400,
        )
        self.assertFalse(self.upstream.calls)
