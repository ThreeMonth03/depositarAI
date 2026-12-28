"""Read and validate the website server's settings."""

import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from depositarai.trace.limits import TraceLimits
from depositarai.website_backend.settings import WebSettings
from tests.support.web_support import ORIGIN, SETTINGS


class ConfigurationTests(unittest.TestCase):
    def test_optional_upstream_ca_environment_and_https_boundary(self):
        with patch.dict(
            os.environ,
            {
                "WEB_ORIGIN": ORIGIN,
                "WEB_UPSTREAM": "https://private-api.test",
                "WEB_UPSTREAM_CA_FILE": "/run/certs/upstream-ca.pem",
            },
            clear=True,
        ):
            configured = WebSettings.from_environment()
            self.assertEqual(
                configured.upstream_ca_file, Path("/run/certs/upstream-ca.pem")
            )
            os.environ["WEB_UPSTREAM_CA_FILE"] = ""
            self.assertIsNone(WebSettings.from_environment().upstream_ca_file)
            del os.environ["WEB_UPSTREAM_CA_FILE"]
            self.assertIsNone(WebSettings.from_environment().upstream_ca_file)
        for upstream, ca in (
            ("https://private-api.test", Path("relative.pem")),
            ("http://conversation-api:8000", Path("/ca.pem")),
        ):
            with (
                self.subTest(upstream=upstream),
                self.assertRaises(ValueError),
            ):
                WebSettings(
                    ORIGIN, upstream, Path("/key"), upstream_ca_file=ca
                )

    def test_no_plaintext_remote_upstream_or_url_credentials(self):
        for peer in (
            "http://backend.example.test:8000",
            "https://user:pass@backend.example.test",
            "https://backend.example.test/path",
            "file:///etc/passwd",
        ):
            with self.assertRaises(ValueError):
                WebSettings(ORIGIN, peer, Path("/key"))

    def test_the_scheme_of_the_upstream_can_be_in_capitals(self):
        upstream = "HTTPS://backend.example.test"
        settings = WebSettings(ORIGIN, upstream, Path("/key"))
        self.assertEqual(upstream, settings.upstream)
        with self.assertRaisesRegex(ValueError, "WEB_UPSTREAM"):
            WebSettings(ORIGIN, upstream + "/path", Path("/key"))

    def test_a_wrong_variable_is_named_without_its_text(self):
        good = {"WEB_ORIGIN": ORIGIN, "WEB_UPSTREAM": SETTINGS.upstream}
        for name, value in (
            ("WEB_ORIGIN", None),
            ("WEB_ORIGIN", "https://user:geheim@site.test"),
            ("WEB_ORIGIN", "https://site:geheim"),
            ("WEB_UPSTREAM", None),
            ("WEB_UPSTREAM", "http://geheim.test"),
            ("WEB_UPSTREAM", "https://user:geheim@api.test"),
            ("WEB_UPSTREAM_CA_FILE", "geheim.pem"),
            ("WEB_PUBLIC_ORIGIN", "https://geheim.test"),
            ("WEB_PUBLIC_ORIGIN", "https://geheim.test/path"),
            ("WEB_SHARED_SEARCHES_ROOT", "geheim"),
        ):
            variables = {**good, name: value}
            if value is None:
                del variables[name]
            with (
                self.subTest(name=name, value=value),
                patch.dict("os.environ", variables, clear=True),
                self.assertRaisesRegex(
                    ValueError, f"^{name}: expected "
                ) as caught,
            ):
                WebSettings.from_environment()
            self.assertNotIn("geheim", str(caught.exception))

    def test_website_origin_uses_https_and_is_bare(self):
        for origin in (
            "http://0.0.0.0:18081",
            "http://192.0.2.1",
            "http://website.example",
            "https://site.test/path",
            "https://site.test?x=1",
            "https://site.test?",
            "https://site.test#",
            "https://site.test:65536",
            "https://user:pass@site.test",
            "https://@site.test",
            "https://site.test\\evil",
            "https://site.test\n",
            " https://site.test",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                WebSettings(
                    origin, "http://conversation-api:8000", Path("/key")
                )


class TraceSettingsTests(unittest.TestCase):
    def test_limits_and_root_reject_unbounded_or_unsafe_values(self):
        self.assertEqual(TraceLimits(shutdown_seconds=10).shutdown_seconds, 10)
        for values in (
            {"queue_items": 0},
            {"shutdown_seconds": 11},
            {"shutdown_seconds": float("inf")},
            {"max_turns": 101},
            {"queue_bytes": True},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                TraceLimits(**values)
        for name, raw, message in (
            ("MAX_TURNS", "0", "a whole number from 1 to 100, found 0"),
            ("QUEUE_ITEMS", "geheim", "a whole number .*, found text"),
            ("SHUTDOWN_SECONDS", "inf", "a number above 0 and at most 10"),
        ):
            with (
                self.subTest(name=name),
                patch.dict("os.environ", {"WEB_TRACE_" + name: raw}),
                self.assertRaisesRegex(
                    ValueError, rf"\(WEB_TRACE_{name}\): expected {message}$"
                ),
            ):
                WebSettings.from_environment()
        for root in (Path("relative"), Path("/"), Path("/a/../b")):
            with self.subTest(root=root), self.assertRaises(ValueError):
                replace(SETTINGS, trace_root=root)
        with patch.dict(
            "os.environ",
            {
                "WEB_ORIGIN": ORIGIN,
                "WEB_UPSTREAM": SETTINGS.upstream,
                "WEB_SHARED_SEARCHES_ROOT": "/private/traces",
                "WEB_TRACE_QUEUE_ITEMS": "2",
            },
            clear=True,
        ):
            settings = WebSettings.from_environment()
        self.assertEqual(settings.trace_limits.queue_items, 2)
        self.assertEqual(settings.trace_root, Path("/private/traces"))
