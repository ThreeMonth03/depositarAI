"""Check origin seal and GPU admission against synthetic Docker evidence."""

from dataclasses import replace
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.operations.deployment import edge_tls, edge_tls_config as edge
from search.operations.deployment.gpu import collect
from search.operations.deployment.release.runtime import WEB_COMMAND
from search.operations.deployment.source_bundle import NGINX_BASE
from search.operations.shared import private_io
from search.serialization import canonical_json
from tests.unit.deployment.gpu.fixtures import (
    CONFIG,
    CPU_ID,
    FakeRunner,
    IMAGE,
    container,
)


NETWORK = "b" * 64
SUBNET = edge.link_network("10.240.10.0/29")
BASELINE = "33efb67192ba46afb50df2a001df5bae308cc15c"
REVERSE_READERS = ("686c181", "f883cc0")
BASELINE_FIXTURE = (
    Path(__file__).with_name("edge_rollback_fixture.py").resolve()
)


class OriginRunner(FakeRunner):
    def __init__(self, directory):
        row = container()
        row["NVIDIAEnv"] = ["NVIDIA_VISIBLE_DEVICES=void"]
        row["Mounts"] = [
            {
                "Type": "bind",
                "Source": str(directory / name),
                "Destination": f"{edge.DIRECTORY}/{name}",
                "Propagation": "rprivate",
                "RW": False,
            }
            for name in edge.FILES
        ]
        row["HostConfig"]["MountSpecsCount"] = len(row["Mounts"])
        super().__init__([row])
        self.network = {
            "Name": edge.LINK,
            "Id": NETWORK,
            "Driver": "bridge",
            "Scope": "local",
            "Internal": False,
            "EnableIPv6": False,
            "Labels": {edge.LINK_LABEL: "1"},
            "IPAM": {"Driver": "default", "Config": [edge.link_ipam(SUBNET)]},
        }
        self.settings = {
            "ImageRef": NGINX_BASE,
            "User": f"{os.geteuid()}:{os.getegid()}",
            "Entrypoint": [edge.ENTRYPOINT],
            "Args": list(edge.ARGS),
            "Host": {
                "NetworkMode": edge.LINK,
                "PortBindings": {
                    "8443/tcp": [
                        {"HostIp": "192.0.2.10", "HostPort": "9443"},
                    ]
                },
                "ReadonlyRootfs": True,
                "PidsLimit": 32,
                "NanoCpus": 500000000,
                "Memory": 67108864,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "Tmpfs": {"/tmp": edge.TMPFS},
            },
            "Networks": {
                edge.LINK: {
                    "NetworkID": NETWORK,
                    "IPAddress": str(SUBNET[2]),
                    "IPAMConfig": {"IPv4Address": str(SUBNET[2])},
                },
            },
        }
        self.created = {
            "Name": "/" + edge_tls.NAME,
            "Image": IMAGE,
            "Labels": {},
            "Status": "created",
            "Mounts": row["Mounts"],
        }
        self.logging = {
            "Type": "local",
            "Config": {"max-size": "10m", "max-file": "3"},
        }
        self.named = ""
        self.actions = []

    def _docker_output(self, argv):
        action = argv[len(collect.DOCKER_PREFIX) :][:2]
        if action == ["network", "inspect"]:
            return json.dumps(self.network)
        if action == ["container", "inspect"]:
            return json.dumps(self.settings)
        return super()._docker_output(argv)

    def docker(self, argv):
        action = tuple(argv[:2])
        if argv[2:4] == ["--format", "{{json .HostConfig.LogConfig}}"]:
            return json.dumps(self.logging)
        read = {
            ("container", "ls"): lambda: self.named,
            ("image", "inspect"): lambda: IMAGE,
            ("network", "inspect"): lambda: json.dumps(self.network),
            ("container", "inspect"): lambda: json.dumps(
                self.created
                if argv[-2] == edge_tls.CREATED_FORMAT
                else self.settings
            ),
            ("inspect", "--format"): lambda: self._docker_output(
                [*collect.DOCKER_PREFIX, *argv]
            ),
        }.get(action)
        if read:
            return read()
        self.actions.append(action[1])
        if action == ("container", "create"):
            self.named = CPU_ID
            label = argv[argv.index("--label") + 1]
            self.created["Labels"] = dict([label.split("=", 1)])
            return CPU_ID
        if action == ("container", "rm"):
            self.named = ""
        return ""


class EdgeLockTests(unittest.TestCase):
    def test_exclusive_flock_uses_a_writable_descriptor(self):
        flock = fcntl.flock

        def nfs_flock(fd, operation):
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR:
                raise OSError(
                    errno.EBADF, "NFS exclusive lock needs write access"
                )
            flock(fd, operation)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(edge_tls.fcntl, "flock", nfs_flock),
            edge_tls._locked(Path(directory)),
        ):
            with self.assertRaises(BlockingIOError):
                with edge_tls._locked(Path(directory)):
                    self.fail("a competing operator acquired the origin lock")


def write_fixture_materials(materials):
    materials.mkdir(mode=0o700)
    for name in edge.MATERIAL:
        file = materials / name
        file.write_text("fixture material\n")
        file.chmod(0o600)


class EdgeTransportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.materials = self.root / "materials"
        write_fixture_materials(self.materials)
        self.entry = SimpleNamespace(
            edge_tls_subnet=str(SUBNET),
            public_origin="https://office.test:8445",
        )

    def prepare(self, **overrides):
        options = {
            "bind_address": "127.0.0.1",
            "port": 9443,
            "vm_address": "127.0.0.1",
            "fingerprints": ["a" * 64],
            "transport": "ssh-reverse",
            **overrides,
        }
        return edge_tls.prepare(
            self.root, self.entry, self.materials, **options
        )

    def test_reverse_origin_requires_loopback_and_enrollment(self):
        for overrides, error in (
            ({"bind_address": "192.0.2.10"}, "loopback_required"),
            ({"vm_address": "192.0.2.20"}, "loopback_required"),
            ({"fingerprints": []}, "fingerprint_invalid"),
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaisesRegex(ValueError, error):
                    self.prepare(**overrides)
                self.assertFalse((self.root / edge_tls.STATE).exists())

    def test_reverse_origin_seals_loopback_and_exact_docker_source(self):
        generation = self.prepare()
        state = self.root / edge_tls.STATE
        plan = edge_tls._load_plan(state, generation)
        self.assertEqual(plan["schema_version"], 2)
        self.assertEqual(plan["image"], NGINX_BASE)
        self.assertNotIn("transport", plan)
        self.assertEqual(plan["bind"], "127.0.0.1")
        config = (state / generation / "nginx.conf").read_text()
        self.assertLess(
            config.index("map_hash_bucket_size 128;"),
            config.index("map $uri $edge_csp"),
        )
        self.assertIn("geo $proxy_protocol_addr $approved_vm_source", config)
        self.assertIn(f"{SUBNET[1]}/32 1;", config)
        self.assertIn("if ($approved_vm_source = 0) { return 403; }", config)
        self.assertIn("ssl_verify_client on;", config)
        self.assertIn(f'"{"a" * 64}" 1;', config)

    def test_historical_readers_verify_the_reverse_seal(self):
        with patch.object(
            edge_tls, "NGINX_BASE", edge_tls.PREVIOUS_ORIGIN_IMAGE
        ):
            generation = self.prepare()
        record_fixture_origin(self.root, generation)
        probe = """
from pathlib import Path
import sys
from search.operations.deployment import edge_tls
from search.operations.deployment.gpu.collect import DOCKER_PREFIX
from tests.unit.deployment.test_edge_tls import OriginRunner, SUBNET, CPU_ID

root, generation = Path(sys.argv[1]), sys.argv[2]
runner = OriginRunner(root / edge_tls.STATE / generation)
runner.named = CPU_ID
runner.settings["Host"]["PortBindings"]["8443/tcp"][0]["HostIp"] = "127.0.0.1"
def docker(argv):
    assert tuple(argv[:len(DOCKER_PREFIX)]) == DOCKER_PREFIX
    return runner.docker(argv[len(DOCKER_PREFIX):])

with edge_tls.switch_origin(root, str(SUBNET), runner.docker):
    proof, = edge_tls.gpu_proofs(root, (CPU_ID,), docker)
    assert proof.container_id == CPU_ID, proof
assert not runner.actions, runner.actions
"""
        for revision in REVERSE_READERS:
            with self.subTest(revision=revision):
                checkout = export_revision(self.root, revision)
                result = subprocess.run(
                    [
                        sys.executable,
                        "-S",
                        "-B",
                        "-c",
                        probe,
                        self.root,
                        generation,
                    ],
                    cwd=checkout,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_new_operator_can_restart_a_sealed_previous_origin(self):
        image = edge_tls.PREVIOUS_ORIGIN_IMAGE
        with patch.object(edge_tls, "NGINX_BASE", image):
            generation = self.prepare()
        runner = OriginRunner(self.root / edge_tls.STATE / generation)
        runner.settings["ImageRef"] = image
        runner.settings["Host"]["PortBindings"]["8443/tcp"][0]["HostIp"] = (
            "127.0.0.1"
        )
        with patch.object(runner, "docker", wraps=runner.docker) as docker:
            edge_tls.start(self.root, generation, docker)
            docker.assert_any_call(
                ["image", "inspect", "--format", "{{.Id}}", image]
            )
            (create,) = (
                args.args[0]
                for args in docker.call_args_list
                if args.args[0][:2] == ["container", "create"]
            )
            self.assertIn(image, create)
        self.assertEqual(runner.actions, ["create", "start", "exec"])

    def reverse_settings(self, **overrides):
        settings = {
            "ssh_target": "fixture@vm.example.test",
            "ssh_port": 22,
            "forward_port": 18443,
            "state_root": str(self.root),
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
        record_fixture_origin(self.root, self.prepare())
        for field in ("ssh_port", "forward_port"):
            for invalid in (0, -1, 65536, "0x16", "22x", 2.2e1, True):
                with self.subTest(field=field, invalid=invalid):
                    self.reject_reverse_settings(
                        self.reverse_settings(**{field: invalid})
                    )
        self.reject_reverse_settings(self.reverse_settings(origin_port=9444))

    def test_reverse_refuses_an_invalid_or_non_loopback_active_seal(self):
        direct = self.prepare(transport="direct", bind_address="192.0.2.10")
        record_fixture_origin(self.root, direct)
        settings = self.reverse_settings()
        self.reject_reverse_settings(settings)
        state = self.root / edge_tls.STATE
        (state / edge_tls.ACTIVE).unlink()
        reverse = self.prepare()
        record_fixture_origin(self.root, reverse)
        (state / reverse / "nginx.conf").write_bytes(b"tampered\n")
        self.reject_reverse_settings(settings)

    def test_reverse_command_uses_the_verified_origin_port(self):
        record_fixture_origin(self.root, self.prepare(port=29443))
        (self.root / "id").touch(mode=0o600)
        command = edge_tls.reverse_ssh_command(self.reverse_settings())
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

    def test_direct_origin_keeps_legacy_plan_and_vm_source(self):
        options = {"bind_address": "192.0.2.10", "vm_address": "192.0.2.20"}
        generation = self.prepare(transport="direct", **options)
        state = self.root / edge_tls.STATE
        plan = edge_tls._load_plan(state, generation)
        self.assertEqual(plan["schema_version"], 2)
        self.assertNotIn("transport", plan)
        self.assertEqual(plan["bind"], options["bind_address"])
        config = (state / generation / "nginx.conf").read_text()
        self.assertIn("192.0.2.20/32 1;", config)
        self.assertIn("client_header_timeout 5s;", config)
        self.assertIn("client_body_timeout 5s;", config)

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
        rendered = edge.render_vm(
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
        rendered = edge.render_vm(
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
        cli = [
            sys.executable,
            "-S",
            "-B",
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
            [*cli, "--origin-address", edge.LOOPBACK],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(missing.stdout, b"")
        self.assertIn(b"--allow-client-cidr", missing.stderr)
        cli.extend(("--allow-client-cidr", f"{edge.LOOPBACK}/32"))
        direct = subprocess.check_output(
            [*cli, "--origin-address", "192.0.2.10"], text=True
        )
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
            [*cli, "--origin-address", "192.0.2.10", "--no-hsts"], text=True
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
        config = subprocess.check_output(
            [*reverse, "--origin-address", "127.0.0.1"], text=True
        )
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
            [*reverse, "--origin-address", "192.0.2.10"],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(rejected.stdout, b"")

    def test_vm_limits_and_allowlist_apply_to_both_transports(self):
        cidrs = (f"{edge.LOOPBACK}/32", "192.0.2.0/24")
        for config in (
            edge.render_vm(
                self.entry.public_origin,
                "origin.test",
                edge.LOOPBACK,
                443,
                client_cidrs=cidrs,
            ),
            edge.render_vm(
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
                self.assertRaises(edge.VMClientAllowlistError),
            ):
                edge.render_vm(
                    self.entry.public_origin,
                    "origin.test",
                    edge.LOOPBACK,
                    443,
                    client_cidrs=cidrs,
                )


class VmRunbookTests(unittest.TestCase):
    def test_vm_deploy_switch_and_rollback_share_retention_gate(self):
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
        switch, rollback = blocks(
            "rollback-office-edge-transport", "rotate-office-edge-tls"
        )
        # Run the final VM step without the commands for the product host.
        switch = switch.rsplit("\n# VM\n", 1)[1]
        rollback = rollback.rsplit("\n# VM\n", 1)[1]

        for path, recipe, generation in (
            ("direct deploy", direct_deploy, "initial VM"),
            ("reverse deploy", reverse_deploy, "reverse VM"),
            ("switch to direct", switch, "direct VM"),
            ("restore SSH reverse", rollback, "reverse VM"),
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
            marker = vm_dir / edge.VM_MAINTENANCE_FILE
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
    def cli(self, action, *arguments):
        return subprocess.run(
            [
                sys.executable,
                "-S",
                "-B",
                edge.ASSETS.parents[1] / "scripts/edge_tls.py",
                action,
                "--public-origin",
                "https://public.example.test",
                "--bind-address",
                "192.0.2.10",
                *arguments,
            ],
            capture_output=True,
            check=False,
            timeout=5,
        )

    def assert_budget_error(self, result):
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(
            result.stderr, b"edge_tls_connection_budget_invalid\n"
        )

    def test_native_policy_preserves_gateway_capacity_and_wait(self):
        concurrency = int(
            WEB_COMMAND[WEB_COMMAND.index("--limit-concurrency") + 1]
        )
        gateway = edge.ASSETS.parent / "config/web-nginx/website-server.conf"
        read = re.search(r"proxy_read_timeout (\d+)s;", gateway.read_text())
        self.assertEqual(edge.GATEWAY_CONNECTIONS, concurrency)
        self.assertEqual(edge.GATEWAY_READ_SECONDS, int(read[1]))
        for flag, value in (
            ("--total-connections", str(concurrency - 1)),
            ("--total-connections", str(edge.FIRST_HOP_CONNECTIONS + 1)),
            ("--total-connections", "invalid"),
            ("--peer-connections", str(edge.FIRST_HOP_CONNECTIONS)),
            ("--upstream-read-seconds", str(int(read[1]) - 1)),
            ("--idle-seconds", "30"),
        ):
            with self.subTest(flag=flag, value=value):
                self.assert_budget_error(
                    self.cli("render-native", flag, value)
                )

    def test_native_activation_checks_generated_file_before_issuing_digest(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            options = ("--directory", directory)
            path = Path(directory) / "nginx.conf"
            config = self.cli("render-native")
            self.assertEqual(config.returncode, 0, config.stderr)
            self.assert_budget_error(self.cli("verify-native", *options))
            path.touch(mode=0o600)
            path.write_bytes(config.stdout)
            result = self.cli("verify-native", *options)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout.decode().strip(), edge_tls._sha(config.stdout)
            )
            for directive in (
                b"limit_conn native_peer 16;",
                b"limit_conn native_total 4096;",
                b"worker_connections 18432;",
                b"proxy_connect_timeout 1s;",
                b"client_header_timeout 10s;",
                b"client_body_timeout 10s;",
                b"client_max_body_size 4k;",
                b"keepalive_timeout 5s;",
                b"keepalive_time 2m;",
                b"lingering_time 5s;",
                b"large_client_header_buffers 2 8k;",
                b"proxy_timeout 150s;",
                b'add_header Strict-Transport-Security "max-age=86400"',
            ):
                with self.subTest(directive=directive):
                    self.assertIn(directive, config.stdout)
                    path.write_bytes(config.stdout.replace(directive, b""))
                    self.assert_budget_error(
                        self.cli("verify-native", *options)
                    )

    def test_native_lab_opt_out_requires_matching_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.cli("render-native", "--no-hsts")
            self.assertEqual(config.returncode, 0, config.stderr)
            self.assertIn(
                b'add_header Strict-Transport-Security ""', config.stdout
            )
            path = Path(directory) / "nginx.conf"
            path.touch(mode=0o600)
            path.write_bytes(config.stdout)
            options = ("--directory", directory)
            self.assert_budget_error(self.cli("verify-native", *options))
            verified = self.cli("verify-native", *options, "--no-hsts")
            self.assertEqual(verified.returncode, 0, verified.stderr)

    def test_first_hop_process_limits_accommodate_the_socket_budget(self):
        budget = edge.ConnectionBudget()
        self.assertGreaterEqual(
            budget.worker_connections - 4 * budget.total, 2048
        )
        for profile in ("native", "vm"):
            compose = json.loads(
                (edge.ASSETS / f"{profile}.compose.json").read_bytes()
            )
            service = compose["services"]["edge"]
            self.assertEqual(service["mem_limit"], "512m")
            for limit in ("soft", "hard"):
                self.assertGreater(
                    service["ulimits"]["nofile"][limit],
                    budget.worker_connections,
                )

    def test_native_activation_refuses_overlapping_loopback_endpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nginx.conf"
            path.touch(mode=0o600)
            options = ("--listen-port", "18084", "--entry-port", "18084")
            separate = self.cli("render-native", *options)
            self.assertEqual(separate.returncode, 0, separate.stderr)
            for bind in ("127.0.0.1", "0.0.0.0"):
                path.write_bytes(
                    separate.stdout.replace(
                        b"listen 192.0.2.10:18084",
                        f"listen {bind}:18084".encode(),
                    )
                )
                args = (*options, "--bind-address", bind)
                for action, extra in (
                    ("render-native", ()),
                    ("verify-native", ("--directory", directory)),
                ):
                    with self.subTest(bind=bind, action=action):
                        result = self.cli(action, *args, *extra)
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual(result.stdout, b"")
                        self.assertEqual(
                            result.stderr,
                            b"edge_tls_native_endpoint_conflict\n",
                        )


def seal_fixture_origin(state_root, materials, origin):
    write_fixture_materials(materials)
    generation = edge_tls.prepare(
        state_root,
        SimpleNamespace(edge_tls_subnet=str(SUBNET), public_origin=origin),
        materials,
        bind_address="192.0.2.10",
        port=9443,
        vm_address="192.0.2.20",
        fingerprints=["a" * 64],
    )
    return generation, record_fixture_origin(state_root, generation)


def record_fixture_origin(state_root, generation):
    state = state_root / edge_tls.STATE
    runner = OriginRunner(state / generation)
    with edge_tls._directory(state) as fd:
        private_io.write_json(
            fd,
            edge_tls.ACTIVE,
            {
                "generation": generation,
                "container": CPU_ID,
                "network": NETWORK,
                "image": runner.containers[CPU_ID]["Image"],
            },
            max_bytes=4096,
        )
    return runner


def export_revision(root, revision):
    checkout = root / revision
    checkout.mkdir()
    archive = checkout / "source.tar"
    subprocess.run(
        [
            "git",
            "archive",
            "-o",
            archive,
            revision,
            "search",
            "deploy",
            "tests",
            "scripts",
        ],
        check=True,
    )
    with tarfile.open(archive) as source:
        source.extractall(checkout, filter="data")
    archive.unlink()
    return checkout


class EdgeOriginTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        generation, self.runner = seal_fixture_origin(
            self.root, self.root / "materials", "https://office.example.test"
        )
        state = self.root / edge_tls.STATE
        self.generation_dir = state / generation
        self.active = state / edge_tls.ACTIVE

    def test_start_rejects_unbudgeted_origin_even_with_valid_seal(self):
        files = {
            name: (self.generation_dir / name).read_bytes()
            for name in edge.FILES
        }
        original = files["nginx.conf"]
        directive = b"limit_conn origin_total 48;"
        self.assertIn(directive, original)
        files["nginx.conf"] = original.replace(directive, b"")
        plan = json.loads((self.generation_dir / "plan.json").read_bytes())
        plan["files"]["nginx.conf"] = edge_tls._sha(files["nginx.conf"])
        generation = edge_tls._sha(canonical_json(plan))
        with edge_tls._locked(self.root) as fd:
            edge_tls._publish_plan(fd, generation, plan, files)

        with self.assertRaisesRegex(
            ValueError, "^edge_tls_connection_budget_invalid$"
        ):
            edge_tls.start(self.root, generation, self.runner.docker)
        self.assertEqual(self.runner.actions, [])

    def test_start_and_switch_reject_missing_origin_rotation(self):
        self.runner.named = CPU_ID
        for key in ("max-size", "max-file"):
            with self.subTest(option=key):
                options = self.runner.logging["Config"]
                value = options.pop(key)
                with self.assertRaisesRegex(
                    ValueError, "origin_logging_policy"
                ):
                    edge_tls.start(
                        self.root, self.generation_dir.name, self.runner.docker
                    )
                with self.assertRaisesRegex(
                    ValueError, "origin_logging_policy"
                ):
                    with edge_tls.switch_origin(
                        self.root, str(SUBNET), self.runner.docker
                    ):
                        self.fail("origin logging was not verified")
                options[key] = value
        self.assertEqual(self.runner.actions, [])

    def interrupt_create(self):
        self.active.unlink()
        write_json = private_io.write_json

        def fail_promotion(parent, name, record, **options):
            if "container" in record:
                raise OSError(errno.EIO, "injected seal publication failure")
            write_json(parent, name, record, **options)

        with (
            patch.object(private_io, "write_json", fail_promotion),
            self.assertRaisesRegex(OSError, "seal publication failure"),
        ):
            edge_tls.start(
                self.root, self.generation_dir.name, self.runner.docker
            )
        intent = json.loads(self.active.read_bytes())
        self.assertEqual(self.runner.actions, ["create"])
        self.assertEqual(
            self.runner.created["Labels"],
            {edge_tls.INTENT_LABEL: intent["intent"]},
        )

    def test_switch_proves_the_origin_and_excludes_rotation(self):
        self.runner.named = CPU_ID
        before = self.active.read_bytes()
        with edge_tls.switch_origin(
            self.root, str(SUBNET), self.runner.docker
        ):
            with self.assertRaises(BlockingIOError):
                with edge_tls._locked(self.root):
                    self.fail("rotation acquired the origin lock")
        self.assertEqual(before, self.active.read_bytes())
        self.assertEqual([], self.runner.actions)

    def test_switch_refuses_stopped_origin_or_another_subnet(self):
        before = self.active.read_bytes()
        with self.assertRaisesRegex(ValueError, "edge_tls_identity_invalid"):
            with edge_tls.switch_origin(
                self.root, str(SUBNET), self.runner.docker
            ):
                self.fail("the sealed origin is stopped")
        self.runner.named = CPU_ID
        with self.assertRaisesRegex(ValueError, "edge_tls_identity_invalid"):
            with edge_tls.switch_origin(
                self.root, "10.240.11.0/29", self.runner.docker
            ):
                self.fail("the origin is on another bridge")
        self.assertEqual(before, self.active.read_bytes())
        self.assertEqual([], self.runner.actions)

    def test_cross_state_origin_handoff_and_rollback(self):
        origin = "https://office.example.test"
        incoming = self.root / "incoming"
        incoming.mkdir(mode=0o700)
        entry = SimpleNamespace(edge_tls_subnet=str(SUBNET), origin=origin)
        current, target = (
            SimpleNamespace(state_root=root, native_public_entry=entry)
            for root in (self.root, incoming)
        )
        generation = self.generation_dir.name
        self.runner.named = CPU_ID
        with self.assertRaises(FileNotFoundError):
            edge_tls.cutover_generation(current, target, self.runner.docker)
        self.assertEqual([], self.runner.actions)
        _, alternate = seal_fixture_origin(
            incoming, incoming / "materials", origin
        )
        (incoming / edge_tls.STATE / edge_tls.ACTIVE).unlink()
        for source, destination, old, new, logging in (
            (
                current,
                target,
                self.runner,
                alternate,
                {
                    "Type": "json-file",
                    "Config": {"max-size": "5m", "max-file": "2"},
                },
            ),
            (
                target,
                current,
                alternate,
                self.runner,
                {"Type": "journald", "Config": {"tag": "{{.Name}}"}},
            ),
        ):
            local = old.logging
            old.logging = logging
            for drift in ({"PidsLimit": 33}, {"ReadonlyRootfs": False}):
                with (
                    patch.dict(old.settings["Host"], drift),
                    self.assertRaisesRegex(
                        ValueError, "edge_tls_identity_invalid"
                    ),
                ):
                    edge_tls.cutover_generation(
                        source, destination, old.docker
                    )
            self.assertEqual(
                generation,
                edge_tls.cutover_generation(source, destination, old.docker),
            )
            edge_tls.stop(source.state_root, old.docker)
            old.logging = local
            edge_tls.start(destination.state_root, generation, new.docker)
            self.assertEqual(("", CPU_ID), (old.named, new.named))

    def test_start_recovers_after_create_before_seal(self):
        self.interrupt_create()
        edge_tls.start(self.root, self.generation_dir.name, self.runner.docker)
        self.assertEqual(self.runner.actions, ["create", "start", "exec"])
        active = json.loads(self.active.read_bytes())
        self.assertEqual(active["container"], CPU_ID)
        self.assertEqual(self.gather()["status"], "ok")

    def test_stop_recovers_after_create_before_seal(self):
        self.interrupt_create()
        edge_tls.stop(self.root, self.runner.docker)
        self.assertEqual(self.runner.actions, ["create", "rm"])
        self.assertFalse(self.active.exists())
        self.assertEqual(self.runner.named, "")

    def test_interrupted_operations_refuse_an_unrelated_container(self):
        self.interrupt_create()
        self.runner.created["Labels"][edge_tls.INTENT_LABEL] = "f" * 64
        with self.assertRaisesRegex(ValueError, "identity_invalid"):
            edge_tls.start(
                self.root, self.generation_dir.name, self.runner.docker
            )
        with self.assertRaisesRegex(ValueError, "identity_invalid"):
            edge_tls.stop(self.root, self.runner.docker)
        self.assertEqual(self.runner.actions, ["create"])
        self.assertTrue(self.active.is_file())

    def gather(self):
        return collect.run_gpu_ownership(
            replace(CONFIG, state_root=self.root),
            runner=self.runner,
            clock=lambda: 0,
        )

    def test_exact_origin_passes_but_identical_unsealed_container_fails(self):
        self.assertEqual(self.gather()["status"], "ok")
        self.active.unlink()
        self.assertEqual(
            self.gather()["code"], "gpu_ownership_host_access_mount"
        )

    def test_mutated_origin_bundle_is_refused(self):
        self.assertEqual(self.gather()["status"], "ok")
        (self.generation_dir / "nginx.conf").write_text("modified\n")
        self.assertEqual(self.gather()["status"], "blocked")

    def test_extra_mount_or_privilege_is_refused_even_with_the_right_id(self):
        row = self.runner.containers[CPU_ID]
        self.assertEqual(self.gather()["status"], "ok")
        row["Mounts"].append(
            {
                **row["Mounts"][0],
                "Source": "/other",
                "Destination": "/data",
            }
        )
        self.assertEqual(
            self.gather()["code"], "gpu_ownership_preflight_failed"
        )
        row["Mounts"].pop()
        row["HostConfig"]["Privileged"] = True
        self.assertEqual(
            self.gather()["code"], "gpu_ownership_container_host_access"
        )

    def test_changed_origin_link_is_refused(self):
        self.assertEqual(self.gather()["status"], "ok")
        self.runner.settings["Networks"][edge.LINK]["NetworkID"] = "c" * 64
        self.assertEqual(self.gather()["status"], "blocked")

    def baseline_entry(self):
        from search.operations.deployment import tls

        state = self.root / "entry-state"
        state.mkdir(mode=0o700)
        ca, peers = state / "ca", state / "native"
        tls.create_ca(ca)
        tls.issue_generation(ca, peers, tls.NATIVE_PEERS)
        raw = {
            "schema_version": 1,
            "state_root": str(state),
            "public_origin": "https://office.example.test",
            "access_mode": "anonymous",
            "antibot_enabled": True,
            "trusted_proxy_cidrs": ["127.0.0.2/32"],
            "network_subnets": {
                "website": "10.240.0.0/28",
                "quota": "10.240.0.16/28",
                "outbound": "10.240.0.32/28",
                "antibot-gateway": "10.240.0.48/28",
            },
            "native_gateway_subnet": "10.240.1.0/29",
            "native_gateway_tls": str(peers),
        }
        for field in (
            "antibot_signing_key_file",
            "edge_secret_file",
            "guest_session_secret_file",
            "redis_password_file",
        ):
            path = self.root / field
            path.write_text("a" * 64 + "\n")
            path.chmod(0o600)
            raw[field] = str(path)
        return raw

    def test_baseline_rollback_after_disabling_edge_and_stopping_release(self):
        checkout = export_revision(self.root, BASELINE)
        shutil.copyfile(BASELINE_FIXTURE, checkout / BASELINE_FIXTURE.name)
        self.runner.named = CPU_ID
        baseline = self.baseline_entry()
        path = self.root / "entry.json"
        path.touch(mode=0o600)

        def preflight(config):
            path.write_text(json.dumps(config))
            rows = (
                [self.runner.containers[CPU_ID]] if self.runner.named else []
            )
            return subprocess.run(
                [sys.executable, "-S", "-B", BASELINE_FIXTURE.name, path],
                cwd=checkout,
                input=json.dumps(rows),
                capture_output=True,
                text=True,
                check=False,
            )

        rejected = preflight(
            {
                **baseline,
                "edge_tls_subnet": str(SUBNET),
                "trusted_proxy_cidrs": [],
            }
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("public_entry_fields", rejected.stderr)
        rejected = preflight(baseline)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("gpu_ownership_host_access_mount", rejected.stderr)
        edge_tls.stop(self.root, self.runner.docker)
        self.assertEqual(self.runner.actions, ["stop", "rm"])
        restored = preflight(baseline)
        self.assertEqual(restored.returncode, 0, restored.stderr)

        handbook = (
            Path(__file__).resolve().parents[3] / "docs/guide/operations.md"
        ).read_text()
        anchor = 'id="rollback-office-edge-tls"'
        self.assertIn(anchor, handbook)
        rollback = handbook.split(anchor, 1)[1]
        rollback = rollback.split("\n## ", 1)[0]
        self.assertNotIn("switch-gateway", rollback)
        stages = (
            "build-images",
            "preflight-update --target-source",
            "stop edge",
            "stop-origin",
            "stop-gateway --for-update",
            "rollback_cli start-inference",
        )
        offsets = [rollback.index(stage) for stage in stages]
        self.assertEqual(sorted(offsets), offsets)
        startup = re.findall(r"^ +rollback_cli ([a-z-]+)$", rollback, re.M)
        self.assertEqual(
            [
                "start-inference",
                "start-release",
                "prepare-gateway",
                "activate-gateway",
            ],
            startup,
        )
