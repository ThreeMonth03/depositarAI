"""The pinned manifests, and the connection to the model registry."""

import hashlib
import json
import re
import unittest
from threading import Event, Timer
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from depositarai.operations.models import preparation as models


class RegistryTests(unittest.TestCase):
    def test_vendored_manifest_bytes_match_product_pins(self):
        for model, pin in {
            **models.PINS,
            models.embedding.MODEL: models.embedding.MODEL_DIGEST,
        }.items():
            with self.subTest(model=model):
                path = models.PINNED_MANIFESTS / (
                    model.replace(":", "/") + ".json"
                )
                self.assertEqual(
                    hashlib.sha256(path.read_bytes()).hexdigest(), pin
                )

    def test_scope_modelfile_matches_pinned_layers(self):
        scope = models.PINNED_MANIFESTS / models.SCOPE_MODEL.replace(":", "/")
        manifest = json.loads(scope.with_suffix(".json").read_bytes())
        config = scope.with_suffix(".config.json").read_bytes()
        recipe = scope.with_name("Modelfile").read_bytes()
        match = re.fullmatch(
            rb"FROM \./ministral-r16-q4_k_m\.gguf\n"
            rb'TEMPLATE """(.*?)"""\n'
            rb'LICENSE """(.*?)"""\n'
            rb'PARSER """([^"]+)"""\n'
            rb"((?:PARAMETER [^\n]+\n)+)",
            recipe,
            re.DOTALL,
        )
        assert match is not None
        template, license_text, parser, parameter_lines = match.groups()
        parameters = {}
        for line in parameter_lines.decode().splitlines():
            _, key, value = line.split(maxsplit=2)
            self.assertNotIn(key, parameters)
            parameters[key] = json.loads(value)
        params = (
            json.dumps(parameters, sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode()

        layers = {entry["mediaType"]: entry for entry in manifest["layers"]}
        for data, descriptor in (
            (config, manifest["config"]),
            (template, layers["application/vnd.ollama.image.template"]),
            (license_text, layers["application/vnd.ollama.image.license"]),
            (params, layers["application/vnd.ollama.image.params"]),
        ):
            with self.subTest(layer=descriptor["mediaType"]):
                self.assertEqual(len(data), descriptor["size"])
                self.assertEqual(
                    "sha256:" + hashlib.sha256(data).hexdigest(),
                    descriptor["digest"],
                )
        settings = json.loads(config)
        self.assertEqual(parser.decode(), settings["parser"])
        self.assertEqual(
            [entry["digest"] for entry in manifest["layers"]],
            settings["rootfs"]["diff_ids"],
        )

    def test_registry_redirect_only_to_allowed_https_hosts(self):
        cdn = "dd20bb891979d25aebc8bec07b2b3bbc.r2.cloudflarestorage.com"
        digest = "a" * 64
        deadline = 20
        for location, allowed in (
            (f"https://{cdn}/blob?signature=example", True),
            (f"http://{cdn}/blob", False),
            ("https://example.test/blob", False),
            (f"https://{cdn}@example.test/blob", False),
            (f"https://{cdn}:8443/blob", False),
        ):
            with self.subTest(location=location):
                registry = self.connection(307, location)
                storage = self.connection(200)
                with (
                    patch.object(models.time, "monotonic", return_value=0),
                    patch.object(
                        models,
                        "_RegistryConnection",
                        side_effect=[registry, storage],
                    ) as connect,
                ):
                    if allowed:
                        with models._registry_blob(
                            "example:one", digest, deadline
                        ):
                            pass
                        self.assertEqual(connect.call_count, 2)
                        self.assertEqual(
                            connect.call_args.args, (cdn, deadline)
                        )
                        self.assertEqual(
                            storage.request.call_args.args,
                            ("GET", "/blob?signature=example"),
                        )
                    else:
                        with self.assertRaisesRegex(ValueError, "allowlist"):
                            with models._registry_blob(
                                "example:one", digest, deadline
                            ):
                                self.fail("unexpected registry response")
                        self.assertEqual(connect.call_count, 1)
                self.assertEqual(
                    registry.request.call_args.args,
                    ("GET", f"/v2/library/example/blobs/sha256:{digest}"),
                )
                registry.finish.assert_called_once()

    def test_registry_aborts_a_blocked_header_read(self):
        connection = self.connection(200)
        clock = Mock(return_value=0.0)
        deadline = 0.15
        reading = Event()
        aborted = Event()
        connection.abort.side_effect = aborted.set

        def blocked_headers():
            reading.set()
            self.assertTrue(aborted.wait(2), "socket was not aborted")
            raise OSError("socket aborted")

        def watchdog_after_read(delay, abort):
            self.assertEqual(deadline, delay)

            def expire():
                if reading.wait(2):
                    clock.return_value = deadline
                    abort()

            return Timer(0, expire)

        connection.getresponse.side_effect = blocked_headers
        with (
            patch.object(
                models, "_RegistryConnection", return_value=connection
            ),
            patch.object(models, "time", SimpleNamespace(monotonic=clock)),
            patch.object(models, "Timer", side_effect=watchdog_after_read),
            self.assertRaisesRegex(TimeoutError, "deadline expired"),
            models._registry_blob("example:one", "a" * 64, deadline),
        ):
            self.fail("accepted an expired response")
        connection.getresponse.assert_called_once()
        connection.abort.assert_called_once()
        connection.finish.assert_called_once()

    def test_stalled_dns_cannot_hold_the_registry_past_deadline(self):
        release = Event()
        entered, resolved = Event(), Event()
        deadline = 0.15
        clock = Mock(return_value=0.0)
        future = models.Future()
        wait = future.result

        def wait_for_dns(timeout=None):
            self.assertEqual(deadline, timeout)
            self.assertTrue(entered.wait(2))
            try:
                return wait(timeout)
            finally:
                clock.return_value = deadline

        def resolve(*args, **kwargs):
            entered.set()
            release.wait(2)
            resolved.set()
            return []

        connection = models._RegistryConnection(models.REGISTRY, deadline)
        with (
            patch.object(
                models, "_RegistryConnection", return_value=connection
            ),
            patch.object(models.socket, "getaddrinfo", side_effect=resolve),
            patch.object(models, "time", SimpleNamespace(monotonic=clock)),
            patch.object(models, "Future", return_value=future),
            patch.object(future, "result", side_effect=wait_for_dns),
        ):
            try:
                with self.assertRaisesRegex(TimeoutError, "deadline expired"):
                    with models._registry_blob(
                        "example:one", "a" * 64, deadline
                    ):
                        self.fail("accepted an expired response")
                self.assertFalse(resolved.is_set())
            finally:
                release.set()
            self.assertTrue(resolved.wait(2))

    def test_registry_connection_waits_for_the_deadline_but_30_s_at_most(self):
        address = (2, 1, 6, "", ("192.0.2.1", 443))
        for left, expected in ((100, 30), (5, 5)):
            connection = models._RegistryConnection(models.REGISTRY, left)
            clock = SimpleNamespace(monotonic=lambda: 0)
            with (
                self.subTest(left=left),
                patch.object(models, "time", clock),
                patch.object(
                    models, "_registry_addresses", return_value=[address]
                ),
                patch.object(models.socket, "socket") as opened,
            ):
                channel = connection._connect_tcp()
                self.assertIs(opened.return_value, channel)
                channel.settimeout.assert_called_once_with(expected)

    @staticmethod
    def connection(status, location=None):
        response = MagicMock(status=status)
        response.getheader.return_value = location
        conn = Mock()
        conn.getresponse.return_value = response
        return conn
