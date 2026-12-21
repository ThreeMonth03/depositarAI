"""Check the CPU website fixture policy."""

import copy
import json
import re
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

import pytest

from scripts.ci.web_fixture_config import render_website
from scripts.validate_search_web import validate
from search.api.conversation.civil_dates import stated_coverage_dates
from search.api.conversation.file_grounding import stated_format_edit
from search.api.conversation.places import resolve_area
from search.operations.shared.paths import repository_root

pytestmark = [pytest.mark.web, pytest.mark.web_contract]

ROOT = repository_root()


@pytest.mark.parametrize("locale", ["en", "zh-tw"])
def test_home_examples_state_literal_conditions(locale):
    source = (ROOT / f"web/src/locale-{locale}.ts").read_text(encoding="utf-8")
    examples = re.search(
        r"searchExamples: \[(.*?)^\s*\],", source, re.M | re.S
    )
    assert examples is not None
    queries = re.findall(r'\bquery:\s*("(?:[^"\\]|\\.)*")', examples[1])
    expected = [("region:北部", 2022), (f"prefer:{63000}", 2024), (None, None)]
    assert len(queries) == len(expected)
    for literal, (place, year) in zip(queries, expected, strict=True):
        query = json.loads(literal)
        assert resolve_area(query) == (place, None, ()), query
        periods = [bounds for _, bounds in stated_coverage_dates(query)]
        formats = stated_format_edit(query, include_standard=True)
        if year is None:
            assert periods == [], query
            assert formats is None, query
        else:
            assert periods == [
                (date(year, 1, 1).toordinal(), date(year, 12, 31).toordinal())
            ], query
            assert formats == {"mode": "any", "values": ["CSV"]}, query


class WebsiteDeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.remote = render_website()

    def test_remote_frontend_has_no_api_model_or_catalog_inputs(self):
        self.assertEqual({"web", "web-nginx"}, set(self.remote["services"]))
        web = self.remote["services"]["web"]
        self.assertEqual(
            {
                "WEB_ORIGIN",
                "WEB_UPSTREAM",
                "WEB_UPSTREAM_CA_FILE",
                "WEB_TRACE_ROOT",
                "DEPOSITAR_APP_EVENTS",
                "DEPOSITAR_APP_EVENTS_RAW_TEXT",
                "NVIDIA_VISIBLE_DEVICES",
            },
            set(web["environment"]),
        )
        self.assertEqual("/run/secrets/api_key", web["volumes"][0]["target"])
        self.assertEqual("", web["environment"]["WEB_UPSTREAM_CA_FILE"])
        validate(self.remote)

    def test_private_ca_override_renders_fixed_read_only_mount(self):
        value = render_website(
            "ca", WEB_UPSTREAM_CA_FILE="/fixture/certificates/upstream ca.pem"
        )
        web = value["services"]["web"]
        self.assertEqual(
            "/run/certs/upstream-ca.pem",
            web["environment"]["WEB_UPSTREAM_CA_FILE"],
        )
        ca = next(
            mount
            for mount in web["volumes"]
            if mount["target"] == "/run/certs/upstream-ca.pem"
        )
        self.assertEqual("/fixture/certificates/upstream ca.pem", ca["source"])
        self.assertTrue(ca["read_only"])
        self.assertFalse(ca["bind"]["create_host_path"])
        validate(value)

    def test_private_ca_requires_exact_env_mount_pair_and_absolute_source(
        self,
    ):
        for mutation in (
            "missing-mount",
            "missing-env",
            "wrong-env",
            "wrong-target",
            "relative-source",
            "writable",
            "auto-create",
            "duplicate",
        ):
            value = copy.deepcopy(self.remote)
            web = value["services"]["web"]
            web["environment"]["WEB_UPSTREAM_CA_FILE"] = (
                "/run/certs/upstream-ca.pem"
            )
            mount = {
                "type": "bind",
                "source": "/private/ca.pem",
                "target": "/run/certs/upstream-ca.pem",
                "read_only": True,
                "bind": {"create_host_path": False},
            }
            web["volumes"].append(mount)
            if mutation == "missing-mount":
                web["volumes"].pop()
            elif mutation == "missing-env":
                web["environment"]["WEB_UPSTREAM_CA_FILE"] = ""
            elif mutation == "wrong-env":
                web["environment"]["WEB_UPSTREAM_CA_FILE"] = (
                    "/arbitrary/ca.pem"
                )
            elif mutation == "wrong-target":
                mount["target"] = "/arbitrary/ca.pem"
            elif mutation == "relative-source":
                mount["source"] = "ca.pem"
            elif mutation == "writable":
                mount["read_only"] = False
            elif mutation == "auto-create":
                mount["bind"]["create_host_path"] = True
            else:
                web["volumes"].append(copy.deepcopy(mount))
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(ValueError),
            ):
                validate(value)

    def test_trace_override_uses_fixed_output_and_preserves_readonly_key(self):
        value = render_website(
            "traces", WEB_TRACE_DIRECTORY="/fixture/synthetic-traces"
        )
        web = value["services"]["web"]
        self.assertEqual(
            "/var/lib/depositar/traces", web["environment"]["WEB_TRACE_ROOT"]
        )
        writable = [m for m in web["volumes"] if not m.get("read_only")]
        self.assertEqual(1, len(writable))
        self.assertEqual("/fixture/synthetic-traces", writable[0]["source"])
        self.assertFalse(writable[0]["bind"]["create_host_path"])
        self.assertTrue(web["volumes"][0]["read_only"])
        validate(value)

    def test_remote_requires_bare_https_upstream(self):
        for upstream in (
            "http://conversation-api:8000",
            "http://private-api.example.org",
            "https://user:secret@private-api.example.org",
            "https://private-api.example.org/v1/turn",
            "https://private-api.example.org?key=secret",
            "https://private-api.example.org#fragment",
            "https://private-api.example.org:99999",
            "https://private-api.example.org\n",
        ):
            value = copy.deepcopy(self.remote)
            value["services"]["web"]["environment"]["WEB_UPSTREAM"] = upstream
            with (
                self.subTest(upstream=upstream),
                self.assertRaises(ValueError),
            ):
                validate(value)

    def test_remote_rejects_extra_mounts_networks_and_backend_ports(self):
        for mutation in (
            "mount",
            "network",
            "port",
            "root-group",
            "privileges",
        ):
            value = copy.deepcopy(self.remote)
            web = value["services"]["web"]
            if mutation == "mount":
                web["volumes"].append(copy.deepcopy(web["volumes"][0]))
            elif mutation == "network":
                value["networks"]["catalog"] = {"external": True}
            elif mutation == "port":
                web["ports"] = [{"host_ip": "127.0.0.1", "published": "8000"}]
            elif mutation == "root-group":
                web["user"] = "1000:0"
            else:
                web["security_opt"] = []
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(ValueError),
            ):
                validate(value)

    def test_public_or_other_port_rejected(self):
        for address, port in (
            ("0.0.0.0", "18081"),
            ("127.0.0.1", "28082"),
            ("127.0.0.1", "443"),
        ):
            value = copy.deepcopy(self.remote)
            value["services"]["web-nginx"]["ports"][0].update(
                host_ip=address, published=port
            )
            with self.assertRaises(ValueError):
                validate(value)


def drift_intranet_origin(value, mutation):
    """Apply one project, access-mode or origin mutation."""
    web = value["services"]["web"]
    if mutation == "project":
        value["name"] = "depositar-search-web"
    elif mutation == "missing-mode":
        web["environment"].pop("WEB_ACCESS_MODE")
    elif mutation == "public-origin":
        web["environment"]["WEB_ORIGIN"] = "http://8.8.8.8:28082"


def drift_intranet_ports(value, mutation):
    """Apply one published-port or network mutation."""
    web = value["services"]["web"]
    nginx = value["services"]["web-nginx"]
    if mutation == "bind-ip":
        nginx["ports"][0]["host_ip"] = "0.0.0.0"
    elif mutation == "bind-port":
        nginx["ports"][0]["published"] = "18081"
    elif mutation == "udp":
        nginx["ports"][0]["protocol"] = "udp"
    elif mutation == "extra-port":
        nginx["ports"].append(copy.deepcopy(nginx["ports"][0]))
    elif mutation == "backend-port":
        web["ports"] = [{"target": 8000, "published": "18083"}]
    elif mutation == "extra-network":
        value["networks"]["other-service"] = {"external": True}


def drift_intranet_mount(value, mutation, access_file):
    """Apply one admission-file bind-mount mutation."""
    nginx = value["services"]["web-nginx"]
    mount = nginx["volumes"][0]
    if mutation == "missing-mount":
        nginx["volumes"] = []
    elif mutation == "extra-mount":
        nginx["volumes"].append(copy.deepcopy(mount))
    elif mutation == "mount-target":
        mount["target"] = "/etc/nginx/nginx.conf"
    elif mutation == "mount-relative":
        mount["source"] = "intranet-allow.conf"
    elif mutation == "mount-name":
        mount["source"] = str(access_file.parent / "other.conf")
    elif mutation == "mount-writable":
        mount["read_only"] = False
    elif mutation == "mount-auto-create":
        mount["bind"]["create_host_path"] = True


class IntranetDeploymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rendered = render_website("intranet", intranet=True)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.access_file = Path(temporary.name) / "intranet-allow.conf"
        self.config = copy.deepcopy(self.rendered)
        self.config["services"]["web-nginx"]["volumes"][0]["source"] = str(
            self.access_file
        )

    def test_rendered_entry_is_opt_in_and_separate_from_private_demo(self):
        with self.assertRaises(ValueError):
            validate(self.config)
        self.assertFalse(self.access_file.exists())
        validate(self.config, intranet=True, prepare=True)
        validate(self.config, intranet=True)
        self.assertEqual("depositar-search-intranet", self.config["name"])
        web = self.config["services"]["web"]
        nginx = self.config["services"]["web-nginx"]
        self.assertEqual(
            "intranet-http", web["environment"]["WEB_ACCESS_MODE"]
        )
        self.assertEqual("10.20.30.40", nginx["ports"][0]["host_ip"])
        self.assertEqual("28082", nginx["ports"][0]["published"])
        self.assertEqual(
            "10.20.30.0/24", nginx["environment"]["WEB_ALLOWED_CIDRS"]
        )
        self.assertEqual(
            "# Direct TCP peers only. Loopback is for container "
            "health checks.\n"
            "allow 127.0.0.1;\nallow ::1;\nallow 10.20.30.0/24;\ndeny all;\n",
            self.access_file.read_text(),
        )
        self.assertEqual(0o444, self.access_file.stat().st_mode & 0o777)

    def reject_before_writing(self, value, mutation):
        with (
            self.subTest(mutation=mutation),
            self.assertRaises(ValueError),
        ):
            validate(value, intranet=True, prepare=True)
        self.assertFalse(self.access_file.exists(), mutation)

    def test_entry_rejects_origin_bind_mount_and_runtime_drift_before_writing(
        self,
    ):
        for mutation in ("project", "missing-mode", "public-origin"):
            value = copy.deepcopy(self.config)
            drift_intranet_origin(value, mutation)
            self.reject_before_writing(value, mutation)
        for mutation in (
            "bind-ip",
            "bind-port",
            "udp",
            "extra-port",
            "backend-port",
            "extra-network",
        ):
            value = copy.deepcopy(self.config)
            drift_intranet_ports(value, mutation)
            self.reject_before_writing(value, mutation)
        for mutation in (
            "missing-mount",
            "extra-mount",
            "mount-target",
            "mount-relative",
            "mount-name",
            "mount-writable",
            "mount-auto-create",
        ):
            value = copy.deepcopy(self.config)
            drift_intranet_mount(value, mutation, self.access_file)
            self.reject_before_writing(value, mutation)

    def test_intranet_requires_explicit_canonical_private_client_cidrs(self):
        for cidrs in (
            None,
            "",
            "0.0.0.0/0",
            "140.109.21.56/32",
            "127.0.0.1/32",
            "169.254.0.0/16",
            "10.20.30.40/24",
            "10.20.30.0/24, 192.168.200.0/24",
            "10.20.30.0/24,10.20.30.0/24",
            "10.20.30.0/24;allow all",
            "10.20.30.0/24\ndeny all",
        ):
            value = copy.deepcopy(self.config)
            value["services"]["web-nginx"]["environment"][
                "WEB_ALLOWED_CIDRS"
            ] = cidrs
            with self.subTest(cidrs=cidrs), self.assertRaises(ValueError):
                validate(value, intranet=True, prepare=True)
            self.assertFalse(self.access_file.exists())

    def test_verification_rejects_missing_tampered_and_symlink_admission_file(
        self,
    ):
        with self.assertRaises(OSError):
            validate(self.config, intranet=True)
        validate(self.config, intranet=True, prepare=True)
        self.access_file.chmod(0o600)
        self.access_file.write_text("allow all;\n")
        with self.assertRaises(ValueError):
            validate(self.config, intranet=True)
        target = self.access_file.parent / "other-service.conf"
        target.write_text("leave this service alone\n")
        self.access_file.unlink()
        self.access_file.symlink_to(target)
        for prepare in (False, True):
            with self.subTest(prepare=prepare), self.assertRaises(ValueError):
                validate(self.config, intranet=True, prepare=prepare)
        self.assertEqual("leave this service alone\n", target.read_text())

    def test_cli_prepares_only_after_complete_policy_and_sanitizes_failure(
        self,
    ):
        command = [
            "python3",
            "-m",
            "scripts.validate_search_web",
            "--intranet",
            "--prepare-access",
        ]
        invalid = copy.deepcopy(self.config)
        invalid["services"]["web"]["volumes"][0]["source"] = "/secret/api-key"
        invalid["services"]["web"]["ports"] = [{"target": 8000}]
        failed = subprocess.run(
            command,
            input=json.dumps(invalid),
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(0, failed.returncode)
        self.assertEqual(
            "Intranet website deployment policy failed.\n", failed.stderr
        )
        self.assertNotIn("/secret/api-key", failed.stdout + failed.stderr)
        self.assertFalse(self.access_file.exists())
        passed = subprocess.run(
            command,
            input=json.dumps(self.config),
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, passed.returncode, passed.stderr)
        self.assertTrue(self.access_file.exists())
        with self.assertRaises(ValueError):
            validate(self.config, prepare=True)


if __name__ == "__main__":
    unittest.main()
