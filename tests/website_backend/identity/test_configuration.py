"""Check the edge secret and the default private mode."""

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.settings import WebSettings
from tests.support.asgi_client import ASGITestClient
from tests.support.private_files import private_text
from tests.support.web_support import (
    ALICE,
    EDGE_KEY,
    ORIGIN,
    SETTINGS,
    FakeUpstream,
)


class IdentityConfigurationTests(unittest.TestCase):
    def test_environment_opt_in_does_not_change_private_default(self):
        environment = {"WEB_ORIGIN": ORIGIN, "WEB_UPSTREAM": SETTINGS.upstream}
        with patch.dict(os.environ, environment, clear=True):
            self.assertIsNone(WebSettings.from_environment().edge_secret_file)
            os.environ["WEB_EDGE_SECRET_FILE"] = "/run/secrets/public_edge_key"
            self.assertEqual(
                WebSettings.from_environment().edge_secret_file,
                Path("/run/secrets/public_edge_key"),
            )

    def test_an_empty_name_does_not_switch_the_check_off(self):
        environment = {
            "WEB_ORIGIN": ORIGIN,
            "WEB_UPSTREAM": SETTINGS.upstream,
            "WEB_EDGE_SECRET_FILE": "",
        }
        with (
            patch.dict(os.environ, environment, clear=True),
            self.assertRaisesRegex(ValueError, "^invalid secret file$"),
        ):
            create_app(WebSettings.from_environment(), FakeUpstream())

    def test_unsafe_secret_files_fail_before_serving(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = private_text(root / "key", EDGE_KEY)
            link = root / "link"
            link.symlink_to(secret)
            hardlink = root / "hardlink"
            hardlink.hardlink_to(secret)
            for path in (link, hardlink, root):
                with (
                    self.subTest(path=path),
                    self.assertRaises((ValueError, OSError)),
                ):
                    create_app(
                        replace(SETTINGS, edge_secret_file=path),
                        FakeUpstream(),
                    )
            hardlink.unlink()
            secret.chmod(0o644)
            with self.assertRaises(ValueError):
                create_app(
                    replace(SETTINGS, edge_secret_file=secret), FakeUpstream()
                )
            secret.chmod(0o600)
            for value in ("z" * 64, "A" * 64, "a" * 63, "a" * 4096):
                secret.write_text(value)
                with (
                    self.subTest(value=value[:8]),
                    self.assertRaises(ValueError),
                ):
                    create_app(
                        replace(SETTINGS, edge_secret_file=secret),
                        FakeUpstream(),
                    )

    def test_private_mode_ignores_unverified_caller_identity(self):
        store, upstream = Sessions(), FakeUpstream()
        with ASGITestClient(create_app(SETTINGS, upstream, store)) as client:
            response = client.post(
                "/api/session",
                json={},
                headers={"Origin": ORIGIN, "X-Depositar-Subject": ALICE},
            )
            self.assertEqual(response.status_code, 200)
            token = response.json()["token"]
            self.assertIsNone(store.get(token).owner)
            # Without an entrance a browser could name any network.
            response = client.post(
                "/api/turn",
                json={"query": "氣候", "version": 0},
                headers={
                    "Origin": ORIGIN,
                    "Authorization": "Bearer " + token,
                    "X-Depositar-Client-Network": "203.0.113.0/24",
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(
                upstream.clients, [store.client_key(store.get(token))]
            )
        self.assertEqual(upstream.networks, [None])
