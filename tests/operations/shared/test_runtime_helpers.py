from __future__ import annotations

import importlib.util
import io
import re
import unittest
import urllib.error
from unittest import mock

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
HEALTHCHECK_PATH = ROOT / "deploy/docker/opensearch/opensearch_healthcheck.py"


def load_healthcheck_module():
    spec = importlib.util.spec_from_file_location(
        "depositar_opensearch_healthcheck", HEALTHCHECK_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load OpenSearch healthcheck")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse(io.BytesIO):
    def __init__(
        self,
        value: bytes,
        *,
        status: int = 200,
        url: str = "https://127.0.0.1:9200/_plugins/_security/health",
    ) -> None:
        super().__init__(value)
        self.status = status
        self.url = url

    def geturl(self) -> str:
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


class OpenSearchHealthcheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_healthcheck_module()

    def test_only_reviewed_loopback_https_endpoint_is_accepted(self) -> None:
        with mock.patch.object(
            self.module.sys, "argv", ["check", "http://127.0.0.1:9200"]
        ):
            self.assertEqual(2, self.module.main())

    def test_ca_verified_security_plugin_up_is_healthy(self) -> None:
        response = FakeResponse(
            b'{"message":null,"mode":"strict","status":"UP"}'
        )
        with (
            mock.patch.object(
                self.module.sys, "argv", ["check", "https://127.0.0.1:9200"]
            ),
            mock.patch.object(
                self.module.ssl,
                "create_default_context",
                return_value=object(),
            ) as create_context,
            mock.patch.object(
                self.module.urllib.request,
                "urlopen",
                return_value=response,
            ) as urlopen,
        ):
            self.assertEqual(0, self.module.main())
        create_context.assert_called_once_with(cafile=str(self.module.CA_PATH))
        request = urlopen.call_args.args[0]
        self.assertEqual("https", request.type)
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(self.module.HEALTH_URL, request.full_url)
        self.assertTrue(response.closed)

    def test_unauthorized_cluster_response_is_never_treated_as_ready(
        self,
    ) -> None:
        for status in (401, 403):
            with self.subTest(status=status):
                error = urllib.error.HTTPError(
                    self.module.HEALTH_URL,
                    status,
                    "access denied",
                    None,
                    None,
                )
                with (
                    mock.patch.object(
                        self.module.sys,
                        "argv",
                        ["check", "https://127.0.0.1:9200"],
                    ),
                    mock.patch.object(
                        self.module.ssl,
                        "create_default_context",
                        return_value=object(),
                    ),
                    mock.patch.object(
                        self.module.urllib.request,
                        "urlopen",
                        side_effect=error,
                    ),
                ):
                    self.assertEqual(1, self.module.main())

    def test_malformed_down_redirected_or_oversized_response_is_unhealthy(
        self,
    ) -> None:
        responses = (
            FakeResponse(b"{}"),
            FakeResponse(b'{"status":"DOWN"}'),
            FakeResponse(b'{"status":"up"}'),
            FakeResponse(b'{"status":"UP","status":"DOWN"}'),
            FakeResponse(b'["UP"]'),
            FakeResponse(b'{"status":"UP"}', status=201),
            FakeResponse(
                b'{"status":"UP"}', url="https://127.0.0.1:9200/redirected"
            ),
            FakeResponse(b"x" * (4096 + 1)),
        )
        for response in responses:
            with (
                self.subTest(value=response.getvalue()[:40]),
                mock.patch.object(
                    self.module.sys,
                    "argv",
                    ["check", "https://127.0.0.1:9200"],
                ),
                mock.patch.object(
                    self.module.ssl,
                    "create_default_context",
                    return_value=object(),
                ),
                mock.patch.object(
                    self.module.urllib.request,
                    "urlopen",
                    return_value=response,
                ),
            ):
                self.assertEqual(1, self.module.main())

    def test_http_or_transport_failure_is_unhealthy(self) -> None:
        errors = (
            urllib.error.HTTPError(
                self.module.HEALTH_URL,
                500,
                "failure",
                None,
                None,
            ),
            urllib.error.URLError("offline"),
        )
        for error in errors:
            with (
                self.subTest(error=type(error).__name__),
                mock.patch.object(
                    self.module.sys,
                    "argv",
                    ["check", "https://127.0.0.1:9200"],
                ),
                mock.patch.object(
                    self.module.ssl,
                    "create_default_context",
                    return_value=object(),
                ),
                mock.patch.object(
                    self.module.urllib.request, "urlopen", side_effect=error
                ),
            ):
                self.assertEqual(1, self.module.main())


class SearchRuntimeStaticTests(unittest.TestCase):
    def test_security_templates_have_no_demo_credentials_or_disable_switch(
        self,
    ) -> None:
        template_dir = ROOT / "deploy/config/opensearch"
        rendered = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(template_dir.iterdir())
            if path.name != "dictionary"
        ).lower()
        self.assertNotIn("admin/admin", rendered)
        self.assertNotIn("plugins.security.disabled", rendered)
        self.assertNotIn("disable_security_plugin", rendered)
        self.assertIn("__admin_hash__", rendered)
        self.assertIn("plugins.security.ssl.http.enabled: true", rendered)

    def test_security_rest_api_is_enabled_only_for_the_operator_role(
        self,
    ) -> None:
        template_dir = ROOT / "deploy/config/opensearch"
        config = (template_dir / "opensearch.yml").read_text(encoding="utf-8")
        key = "plugins.security.restapi.roles_enabled"
        self.assertEqual(
            [key + ": [all_access]"],
            [line for line in config.splitlines() if key in line],
        )
        self.assertNotIn("plugins.security.restapi.admin.enabled", config)
        # The image has a Kafka client, which only this log could use.
        self.assertIn("\nplugins.security.audit.type: none\n", config)
        roles = (template_dir / "roles.yml").read_text(encoding="utf-8")
        self.assertNotIn("restapi:admin", roles)
        mapping = (template_dir / "roles_mapping.yml").read_text(
            encoding="utf-8"
        )
        for role, backend in (("all_access", "admin"),):
            with self.subTest(role=role):
                blocks = re.findall(
                    rf"(?ms)^{role}:\n(.*?)(?=^\S|\Z)", mapping
                )
                self.assertEqual(1, len(blocks))
                self.assertEqual(
                    [
                        "  reserved: false",
                        "  backend_roles:",
                        "    - " + backend,
                    ],
                    [line for line in blocks[0].splitlines() if line],
                )


if __name__ == "__main__":
    unittest.main()
