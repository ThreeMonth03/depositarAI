"""Check the office VM listener configuration and shared mTLS assets."""

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from search.operations.deployment import edge_tls_cli, edge_tls_ssh
from search.operations.deployment import edge_tls_config as edge
from search.operations.deployment import office_edge_config as vm
from tests.support.public_entry_images import WEB_COMMAND


class EdgeTransportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.entry = SimpleNamespace(
            public_origin="https://office.test:8445",
        )

    def reverse_settings(self, **overrides):
        settings = {
            "ssh_target": "fixture@vm.example.test",
            "ssh_port": 22,
            "forward_port": 18443,
            "k3s_origin_port": 29443,
            **overrides,
        }
        path = self.root / "reverse.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(settings))
        return path

    def reject_reverse_settings(self, settings):
        result = subprocess.run(
            [
                sys.executable,
                "-S",
                "-B",
                str(edge.ASSETS.parents[1] / "scripts/edge_tls.py"),
                "run-reverse",
                "--settings",
                settings,
            ],
            capture_output=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"edge_tls_operation_failed\n")

    def test_reverse_rejects_invalid_ports_and_a_destination_override(self):
        for field in ("ssh_port", "forward_port"):
            for invalid in (0, -1, 65536, "0x16", "22x", 2.2e1, True):
                with self.subTest(field=field, invalid=invalid):
                    self.reject_reverse_settings(
                        self.reverse_settings(**{field: invalid})
                    )
        self.reject_reverse_settings(self.reverse_settings(origin_port=9444))

    def test_reverse_command_uses_the_verified_origin_port(self):
        (self.root / "id").touch(mode=0o600)
        command = edge_tls_ssh.reverse_command(self.reverse_settings())
        self.assertEqual(command.count("-R"), 1)
        self.assertEqual(
            command[command.index("-R") + 1],
            "127.0.0.1:18443:127.0.0.1:29443",
        )
        effective = subprocess.check_output(
            [command[0], "-G", "-q", *command[1:]], text=True
        ).splitlines()
        forwards = [
            line.translate(str.maketrans("", "", "[]"))
            for line in effective
            if line.startswith("remoteforward ")
        ]
        self.assertEqual(
            forwards, ["remoteforward 127.0.0.1:18443 127.0.0.1:29443"]
        )
        proxy = next(
            line for line in effective if line.startswith("proxycommand ")
        )
        self.assertIn("-- fixture@vm.example.test edge-tls-transport", proxy)

    def test_origin_keeps_local_bad_gateway_json(self):
        origin = edge.render_origin(
            self.entry.public_origin,
            "192.0.2.20",
            ["a" * 64],
            "192.0.2.10",
            8080,
        )
        self.assertIn(b"error_page 502 = @bad_gateway;", origin)
        self.assertIn(b"default_type application/json;", origin)
        self.assertIn(
            b"""return 502 '{"error":{"code":"bad_gateway"}}';""", origin
        )

    def test_vm_keeps_transient_statuses_out_of_maintenance(self):
        rendered = vm.render_vm(
            self.entry.public_origin,
            "origin.example.test",
            "192.0.2.20",
            8443,
            client_cidrs=("192.0.2.0/24",),
        )
        self.assertIn(b"proxy_intercept_errors off;", rendered)
        self.assertIn(
            b'if ($vm_maintenance_state != "") { return 418; }', rendered
        )
        self.assertIn(b"error_page 418 = @maintenance;", rendered)
        self.assertIn(b"js_content maintenance.respond;", rendered)
        self.assertIn(b'data-public-entry-mode="maintenance"', rendered)
        self.assertIn(b"<p>$vm_maintenance_zh</p>", rendered)
        self.assertIn(b"<p>$vm_maintenance_en</p>", rendered)

    def test_vm_renders_bilingual_html_and_keeps_local_gateway_json(self):
        rendered = vm.render_vm(
            self.entry.public_origin,
            "origin.example.test",
            "192.0.2.20",
            8443,
            client_cidrs=("192.0.2.0/24",),
        ).decode()
        page = rendered.split("map $vm_outage_status $vm_outage_page {", 1)[1]
        page = page.split("</html>", 1)[0]
        self.assertIn('<html lang="zh-Hant">', page)
        self.assertIn("<h1>服務暫時無法使用</h1>", page)
        self.assertIn("<p>請稍後再試。</p>", page)
        self.assertIn('<section lang="en">', page)
        self.assertIn("<h2>Service temporarily unavailable</h2>", page)
        self.assertIn("<p>Please try again shortly.</p>", page)
        self.assertNotIn("origin.example.test", page)
        self.assertNotIn("192.0.2.20", page)
        self.assertNotIn("data-public-entry-mode", page)
        self.assertIn("map $uri $vm_maintenance_response {", rendered)
        self.assertIn("~^/api(?:/|$) json;", rendered)
        self.assertIn(
            "js_set $vm_outage_navigation maintenance.outageNavigation;",
            rendered,
        )

        for status, code in ((502, "bad_gateway"), (504, "gateway_timeout")):
            with self.subTest(status=status):
                self.assertIn(f"error_page {status} = @{code};", rendered)
                handler = rendered.split(f"location @{code} {{", 1)[1]
                handler = handler.split("\n        }", 1)[0]
                self.assertIn("if ($vm_outage_navigation = 0)", handler)
                body = '{"error":{"code":"' + code + '"}}'
                self.assertIn(f"return {status} '{body}';", handler)
                self.assertIn(f"set $vm_outage_status {status};", handler)
                self.assertIn("js_content maintenance.outage;", handler)

    def test_render_vm_cli_keeps_mtls_and_uses_only_reverse_loopback(self):
        python = [sys.executable, "-I", "-S", "-B"]
        cli = [
            str(edge.ASSETS.parents[1] / "scripts/edge_tls.py"),
            "render-vm",
            "--public-origin",
            self.entry.public_origin,
            "--origin-name",
            "origin.test",
            "--origin-port",
            "18443",
        ]
        missing = subprocess.run(
            [*python, *cli, "--origin-address", edge.LOOPBACK],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, b"")
        self.assertIn(b"--allow-client-cidr", missing.stderr)
        cli.extend(("--allow-client-cidr", f"{edge.LOOPBACK}/32"))
        render = subprocess.run(
            [
                *python,
                "-X",
                "importtime",
                *cli,
                "--origin-address",
                "192.0.2.10",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        modules = {
            line.rsplit("|", 1)[-1].strip()
            for line in render.stderr.splitlines()
        }
        for suffix in (
            "edge_tls",
            "edge_tls_config",
            "cutover",
            "runtime_docker",
        ):
            self.assertNotIn(f"search.operations.deployment.{suffix}", modules)
        direct = render.stdout
        self.assertIn("listen 8443 backlog=64;", direct)
        self.assertIn(
            "listen unix:/tmp/edge-https.sock ssl proxy_protocol;", direct
        )
        self.assertIn("limit_conn vm_peer 16;", direct)
        self.assertIn("limit_conn vm_total 4096;", direct)
        self.assertIn(
            "proxy_set_header X-Real-IP $proxy_protocol_addr;", direct
        )
        self.assertIn("client_header_timeout 10s;", direct)
        self.assertIn("large_client_header_buffers 2 8k;", direct)
        self.assertIn("proxy_pass https://192.0.2.10:18443;", direct)
        self.assertIn(
            'add_header Strict-Transport-Security "max-age=86400" always;',
            direct,
        )
        lab = subprocess.check_output(
            [*python, *cli, "--origin-address", "192.0.2.10", "--no-hsts"],
            text=True,
        )
        self.assertIn('add_header Strict-Transport-Security "" always;', lab)
        self.assertIn(
            "add_header Content-Security-Policy $edge_csp always;", direct
        )
        self.assertIn("font-src 'self' data:", direct)
        self.assertIn("worker-src 'self' blob:", direct)
        reverse = [
            *cli,
            "--transport",
            "ssh-reverse",
            "--vm-bind-address",
            "192.0.2.20",
        ]
        output = io.BytesIO()
        with (
            patch.object(
                sys, "argv", [*reverse, "--origin-address", edge.LOOPBACK]
            ),
            io.TextIOWrapper(output, encoding="utf-8") as stdout,
            redirect_stdout(stdout),
        ):
            self.assertEqual(edge_tls_cli.main(), 0)
            stdout.flush()
            config = output.getvalue().decode()
        self.assertIn("listen 192.0.2.20:8445 backlog=64;", config)
        self.assertIn("proxy_pass https://127.0.0.1:18443;", config)
        for directive in (
            "proxy_ssl_server_name on;",
            "proxy_ssl_name origin.test;",
            "proxy_ssl_verify on;",
            "proxy_ssl_certificate /run/edge-tls/client.crt;",
            "proxy_next_upstream off;",
        ):
            self.assertIn(directive, config)
        rejected = subprocess.run(
            [*python, *reverse, "--origin-address", "192.0.2.10"],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(rejected.stdout, b"")

    def test_vm_limits_and_allowlist_apply_to_both_transports(self):
        cidrs = (f"{edge.LOOPBACK}/32", "192.0.2.0/24")
        for config in (
            vm.render_vm(
                self.entry.public_origin,
                "origin.test",
                edge.LOOPBACK,
                443,
                client_cidrs=cidrs,
            ),
            vm.render_vm(
                self.entry.public_origin,
                "origin.test",
                edge.LOOPBACK,
                18443,
                transport=edge.SSH_REVERSE,
                vm_bind_address=edge.LOOPBACK,
                client_cidrs=cidrs,
            ),
        ):
            stream, http = config.split(b"\nhttp {", 1)
            self.assertIn(
                (
                    "\n".join(f"        allow {cidr};" for cidr in cidrs)
                    + "\n        deny all;"
                ).encode(),
                stream,
            )
            self.assertNotIn(b"deny all;", http)
            for directive in (
                b"limit_conn vm_peer 16;",
                b"limit_conn vm_total 4096;",
                b"worker_connections 18432;",
                b"client_header_timeout 10s;",
                b"client_body_timeout 10s;",
                b"client_max_body_size 4k;",
                b"keepalive_time 2m;",
                b"lingering_time 5s;",
                b'add_header Strict-Transport-Security "max-age=86400"',
                b"proxy_protocol on;",
                b"listen unix:/tmp/edge-https.sock ssl proxy_protocol;",
                b"set_real_ip_from unix:;",
                b"real_ip_header proxy_protocol;",
                b"limit_req_zone $binary_remote_addr"
                b" zone=vm_http_rate:1m rate=30r/s;",
                b"limit_req zone=vm_http_rate burst=90 nodelay;",
                b"limit_req_status 429;",
            ):
                self.assertIn(directive, config)

    def test_render_vm_refuses_invalid_or_empty_client_allowlists(self):
        for cidrs in (
            (),
            ("0.0.0.0/0",),
            ("2001:db8::/32",),
            ("192.0.2.1/24",),
            ("192.0.2.1/33",),
            ("192.0.2.0/255.255.255.0",),
            (edge.LOOPBACK,),
            ("192.0.2.0/24 ",),
            (None,),
            ("192.0.2.0/24", "bad"),
        ):
            with (
                self.subTest(cidrs=cidrs),
                self.assertRaises(vm.VMClientAllowlistError),
            ):
                vm.render_vm(
                    self.entry.public_origin,
                    "origin.test",
                    edge.LOOPBACK,
                    443,
                    client_cidrs=cidrs,
                )


class VmRunbookTests(unittest.TestCase):
    def test_vm_deployments_share_retention_gate(self):
        handbook = (
            Path(__file__).resolve().parents[3] / "docs/guide/operations.md"
        ).read_text()

        def blocks(anchor, next_anchor):
            section = handbook.split(f'id="{anchor}"', 1)[1]
            section = section.split(f'id="{next_anchor}"', 1)[0]
            return re.findall(
                r"^ *```bash\n(.*?)^ *```$", section, re.M | re.S
            )

        setup, direct_deploy = blocks(
            "office-vm-start-gate", "change-office-edge-authority"
        )
        reverse_deploy = blocks(
            "office-edge-ssh-reverse", "rollback-office-edge-transport"
        )[-1]
        for path, recipe, generation in (
            ("direct deploy", direct_deploy, "initial VM"),
            ("reverse deploy", reverse_deploy, "reverse VM"),
        ):
            with self.subTest(path=path):
                self.assert_vm_start_gate(setup, recipe, generation)

    def assert_vm_start_gate(self, setup, recipe, generation):
        fixture = r"""
python3() { [[ "$1 $2" == 'scripts/edge_tls.py render-vm' ]]; }
docker() {
  case "$*" in
    "$FIXTURE_COMPOSE pull") return 0 ;;
    "$FIXTURE_COMPOSE config --format json")
      printf '%s\n' "$FIXTURE_RENDERED"; return 0 ;;
    "$FIXTURE_COMPOSE ps -q edge") printf '%s\n' edge-id; return 0 ;;
    "inspect --format {{json .HostConfig.LogConfig}} edge-id")
      printf '%s\n' "$FIXTURE_INSPECTED"; return 0 ;;
  esac
  [[ "$*" == "$FIXTURE_COMPOSE up -d --pull never" &&
     "$EDGE_TLS_VM_DIR" == "$FIXTURE_VM_DIR" &&
     $(<"$EDGE_TLS_VM_DIR/maintenance") == unknown ]] || return 98
  printf '%s\n' up
  return "$FIXTURE_STARTUP_RC"
}
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vm_dir = root / generation
            vm_dir.mkdir()
            cidrs = root / "cidrs"
            cidrs.write_text("192.0.2.0/24\n")
            checks = root / "retention steps"
            checks.write_text(
                '[[ $(<"$FIXTURE_VM_DIR/maintenance") == unknown ]]\n'
                "printf '%s\\n' retention\n"
                'exit "$FIXTURE_RETENTION_RC"\n'
            )
            compose = "compose -f deploy/edge-tls/vm.compose.json"
            if generation == "reverse VM":
                compose += " -f deploy/edge-tls/vm.ssh-reverse.compose.yaml"
            env = {
                "PATH": os.defpath,
                "EDGE_TLS_VM_DIR": str(root / "initial VM"),
                "direct_vm_dir": str(root / "direct VM"),
                "reverse_vm_dir": str(root / "reverse VM"),
                "office_client_cidrs_file": str(cidrs),
                "office_retention_steps": str(checks),
                "FIXTURE_COMPOSE": compose,
                "FIXTURE_VM_DIR": str(vm_dir),
            }
            marker = vm_dir / vm.VM_MAINTENANCE_FILE
            for stage, missing, expected_rc, events in (
                ("render", "max-size", 1, []),
                ("render", "max-file", 1, []),
                ("startup", None, 12, ["up"]),
                ("inspect", "max-size", 1, ["up"]),
                ("inspect", "max-file", 1, ["up"]),
                ("retention", None, 23, ["up", "retention"]),
                ("ready", None, 0, ["up", "retention"]),
            ):
                with self.subTest(stage=stage, option=missing):
                    options = {"max-size": "10m", "max-file": "3"}
                    rendered = {"driver": "local", "options": options.copy()}
                    inspected = {"Type": "local", "Config": options.copy()}
                    if stage == "render":
                        rendered["options"].pop(missing)
                    if stage == "inspect":
                        inspected["Config"].pop(missing)
                    marker.unlink(missing_ok=True)
                    result = subprocess.run(
                        ["bash", "-c", fixture + setup + recipe],
                        env={
                            **env,
                            "FIXTURE_STARTUP_RC": (
                                "12" if stage == "startup" else "0"
                            ),
                            "FIXTURE_RETENTION_RC": (
                                "23" if stage == "retention" else "0"
                            ),
                            "FIXTURE_RENDERED": json.dumps(
                                {"services": {"edge": {"logging": rendered}}}
                            ),
                            "FIXTURE_INSPECTED": json.dumps(inspected),
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, expected_rc, result)
                    self.assertEqual(result.stdout.splitlines(), events)
                    self.assertEqual(marker.exists(), bool(expected_rc))


class NativeBudgetTests(unittest.TestCase):
    def test_native_policy_preserves_gateway_capacity_and_wait(self):
        concurrency = int(
            WEB_COMMAND[WEB_COMMAND.index("--limit-concurrency") + 1]
        )
        gateway = edge.ASSETS.parent / "config/web-nginx/website-server.conf"
        read = re.search(r"proxy_read_timeout (\d+)s;", gateway.read_text())
        self.assertEqual(edge.GATEWAY_CONNECTIONS, concurrency)
        self.assertEqual(edge.GATEWAY_READ_SECONDS, int(read[1]))
        budget = edge.ConnectionBudget()
        for fields in (
            {"total": concurrency - 1},
            {"total": edge.FIRST_HOP_CONNECTIONS + 1},
            {"peer": edge.FIRST_HOP_CONNECTIONS},
            {"upstream_read": int(read[1]) - 1},
            {"idle": 30},
        ):
            with (
                self.subTest(fields=fields),
                self.assertRaises(edge.ConnectionBudgetError),
            ):
                replace(budget, **fields).verify()

    def test_first_hop_process_limits_accommodate_the_socket_budget(self):
        budget = edge.ConnectionBudget()
        self.assertGreaterEqual(
            budget.worker_connections - 4 * budget.total, 2048
        )
        compose = json.loads((edge.ASSETS / "vm.compose.json").read_bytes())
        service = compose["services"]["edge"]
        self.assertEqual(service["mem_limit"], "512m")
        for limit in ("soft", "hard"):
            self.assertGreater(
                service["ulimits"]["nofile"][limit], budget.worker_connections
            )
