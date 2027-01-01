"""Check access and origin before a guest can allocate a session."""

from depositarai.website_backend.origin import OPERATOR_PREFIX
from tests.support.web_support import ALICE, ORIGIN, public_headers

from .fixtures import PublicIdentityFixture


def access_payload(*, kind="guest", subject=ALICE, mode="anonymous"):
    return {
        "mode": mode,
        "principal": {"kind": kind, "id": subject},
        "access_verified": True,
        "can_search": True,
        "limits": {"turns": 10, "window_seconds": 86400},
        "trace_policy": {
            "available": False,
            "consent_version": "search-trace-v2",
            "notice_version": "search-trace-v2",
            "retention_days": 7.0,
        },
    }


def dict_or_pairs(value):
    return list(value.items()) if isinstance(value, dict) else value


class PublicIdentityHTTPTests(PublicIdentityFixture):
    def test_missing_bad_and_duplicate_identity_never_allocate_or_infer(self):
        identity = {
            name: value
            for name, value in self.headers.items()
            if name != "Origin"
        }
        invalid = [{}]
        for name in identity:
            invalid.append(
                {key: value for key, value in identity.items() if key != name}
            )
            invalid.append([*identity.items(), (name, identity[name])])
        for name, value in (
            ("X-Depositar-Subject", "A" * 64),
            ("X-Depositar-Subject", "a" * 63),
            ("X-Depositar-Edge-Key", "e" * 64),
            ("X-Depositar-Principal-Kind", "private"),
            ("X-Depositar-Principal-Kind", "user"),
            ("X-Depositar-Principal-Kind", "admin"),
            ("X-Depositar-Access-Mode", "private"),
            ("X-Depositar-Access-Mode", "invalid"),
            ("X-Depositar-Access-Mode", "mixed"),
            ("X-Depositar-Access-Mode", "login_required"),
            ("X-Depositar-Turn-Limit", "0"),
            ("X-Depositar-Turn-Limit", "10001"),
            ("X-Depositar-Turn-Limit", "01"),
            ("X-Depositar-Turn-Limit", "1.0"),
            ("X-Depositar-Turn-Limit", "1" * 1000),
            ("X-Depositar-Window-Seconds", "59"),
            ("X-Depositar-Window-Seconds", "604801"),
            ("X-Depositar-Window-Seconds", "+60"),
        ):
            invalid.append({**identity, name: value})
        for identity in invalid:
            headers = [("Origin", ORIGIN), *dict_or_pairs(identity)]
            for path in ("/api/session", "/api/turn"):
                with self.subTest(identity=identity, path=path):
                    response = self.client.post(path, json={}, headers=headers)
                    self.assertEqual(response.status_code, 401, response.text)
                    self.assertEqual(
                        response.json()["error"]["code"],
                        "authentication_required",
                    )
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_access_has_no_session_or_model_side_effect(self):
        for headers in (
            self.headers,
            {
                key: value
                for key, value in self.headers.items()
                if key != "Origin"
            },
        ):
            response = self.client.get("/api/access", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(access_payload(), response.json())
        self.assertEqual(self.client.get("/api/access").status_code, 401)
        for origin in ("https://evil.example", "null"):
            response = self.client.get(
                "/api/access", headers={**self.headers, "Origin": origin}
            )
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_a_guest_gets_no_reply_for_operators(self):
        response = self.client.post(
            OPERATOR_PREFIX + "/api/session", json={}, headers=self.headers
        )
        self.assertEqual(404, response.status_code)
        self.assertEqual(self.store.items, {})

    def test_non_post_bodies_do_not_bypass_origin_or_identity_checks(self):
        for method, path in (
            ("GET", "/api/access"),
            ("HEAD", "/api/access"),
            ("DELETE", "/api/session"),
        ):
            for headers, status in (
                ({"Origin": ORIGIN}, 401),
                ({**self.headers, "Origin": "https://evil.example"}, 403),
            ):
                with self.subTest(method=method, status=status):
                    response = self.client.request(
                        method, path, content=b"x", headers=headers
                    )
                    self.assertEqual(response.status_code, status)
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_public_page_and_health_do_not_require_identity(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertNotEqual(self.client.get("/").status_code, 401)

    def test_anonymous_access_reports_a_guest_without_login_or_logout(self):
        headers = public_headers(kind="guest", mode="anonymous")
        response = self.client.get(
            "/api/access",
            headers={**headers, "X-Depositar-Access-Version": "2"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload, access_payload(kind="guest", mode="anonymous")
        )
        response = self.client.post("/api/session", json={}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.store.get(response.json()["token"], "guest:" + ALICE)
        self.assertEqual(self.upstream.calls, [])

    def test_public_policy_limits_are_validated_and_remain_descriptive(self):
        for turns, window in ((1, 60), (10000, 604800)):
            headers = {
                **self.headers,
                "X-Depositar-Turn-Limit": str(turns),
                "X-Depositar-Window-Seconds": str(window),
            }
            response = self.client.get("/api/access", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json()["limits"],
                {"turns": turns, "window_seconds": window},
            )
            self.assertTrue(response.json()["access_verified"])
        self.assertEqual(self.store.items, {})
        self.assertEqual(self.upstream.calls, [])

    def test_exact_origin_still_applies_after_authentication(self):
        for origin in ("https://evil.example", "null", None):
            headers = dict(self.headers)
            if origin is None:
                headers.pop("Origin")
            else:
                headers["Origin"] = origin
            self.assertEqual(
                self.client.post(
                    "/api/session", json={}, headers=headers
                ).status_code,
                403,
            )
        self.assertEqual(self.store.items, {})
