"""The files for nginx, APISIX and Redis that a release makes for the entry."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from depositarai.operations.deployment import (
    entry_settings,
    session_redis_config,
    tls,
)
from tests.deployment.k3s.chart.drain import DRAIN_ALLOWANCE_SECONDS
from tests.deployment.k3s.chart.render import ORIGIN

ASSETS = {
    "dns_service_ip": "203.0.113.53",
    "internal_cidrs": ["203.0.113.0/25"],
    "front_machine_peer": "192.0.2.7",
    "client_fingerprints": ["a" * 64],
}


def rewrite_fixture(root, script):
    data = root / "data"
    data.mkdir()
    aof_dir = data / "appendonlydir"
    aof_dir.mkdir()
    manifest = aof_dir / "appendonly.aof.manifest"
    segment = aof_dir / "appendonly.aof.1.incr.aof"
    manifest.write_text(f"file {segment.name} seq 1 type i\n")
    segment.write_text("keep")
    active = data / "temp-rewriteaof-bg-99999998.aof"
    orphans = [
        data / "temp-rewriteaof-99999999.aof",
        data / f"temp-rewriteaof-bg-{os.getpid()}.aof",
    ]
    for path in (active, segment, *orphans):
        path.touch()
        os.utime(path, (1, 1))
    proc = root / "proc"
    reused = proc / str(os.getpid())
    reused.mkdir(parents=True)
    (reused / "status").write_text("Name:\tfixture\nPPid:\t1\n")
    (proc / "99999998").mkdir()
    migration_ttl = next(
        (
            line.split("=", 1)[1]
            for line in script.splitlines()
            if line.startswith("snapshot_ttl_ms=")
        ),
        "",
    )
    script = script[script.index("rm -f /tmp/aof-rewritten") :]
    script = script[: script.index("exec redis-server")]
    script = (
        script.replace("/tmp/", f"{root}/")
        .replace("/data ", f"{data} ")
        .replace("/proc/", f"{proc}/")
    )
    stubs = Path(__file__).with_name("fixtures") / "redis_aof_stubs.sh"
    calls = root / "calls"
    calls.touch()
    result = subprocess.run(
        [
            "bash",
            "-c",
            'stubs=$1; shift; source "$stubs"\n' + script + '\nwait "$!"\n',
            "aof-test",
            str(stubs),
            migration_ttl,
            str(calls),
            str(proc / "99999998/status"),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return result, calls, root / "aof-rewritten", manifest, active, orphans


def cluster_policy():
    return entry_settings.K3sEntryPolicy(ORIGIN, Path("/fixture/tls"))


class AssetsTests(unittest.TestCase):
    def test_country_destination_requires_service_and_raw_access_off(self):
        marker = "    access_log /dev/stdout abuse_sampled if=$abuse_keep;\n"
        destination = "fixture-obs-country.observability.svc"
        result = entry_settings.enable_country_observations(
            marker, destination
        )
        self.assertIn('1 "-";', result)
        self.assertIn("~^health: 0;", result)
        self.assertIn(
            "log_format country_observation '$country_address';", result
        )
        with self.assertRaisesRegex(ValueError, "raw_access_off"):
            entry_settings.enable_country_observations(
                "access_log /dev/stdout abuse_traffic;\n" + marker, destination
            )
        with self.assertRaisesRegex(ValueError, "service_invalid"):
            entry_settings.enable_country_observations(
                marker, destination + "; off"
            )

    def test_listener_terminates_mtls_and_uses_edge_service(self):
        # A reverse forward can reach the Pod from a translated peer.
        for peer, other in (
            ("192.0.2.7", "198.51.100.7"),
            ("198.51.100.7", "192.0.2.7"),
        ):
            with self.subTest(peer=peer):
                with patch.object(
                    tls, "certificate_serial", return_value="AA"
                ):
                    assets = entry_settings.render(
                        cluster_policy(),
                        dns_service_ip="203.0.113.53",
                        internal_cidrs=["203.0.113.0/25", "198.51.100.64/26"],
                        front_machine_peer=peer,
                        client_fingerprints=["a" * 64],
                        namespace="site",
                    )
                origin = assets["officeOriginSettings"]["nginx.conf"]
                edge = assets["entrySettings"]["antibot-nginx.conf"]
                self.assertIn(
                    "set $office_edge public-edge.site.svc.cluster.local:"
                    f"{entry_settings.ENTRY_HOP_PORT};",
                    origin,
                )
                self.assertIn("proxy_pass https://$office_edge;", origin)
                self.assertIn("proxy_ssl_verify on;", origin)
                self.assertIn("ssl_verify_client on;", origin)
                self.assertIn("real_ip_header X-Real-IP;", origin)
                self.assertIn(
                    "if ($approved_client = 0) { return 403; }", origin
                )
                for route in ("location /", "location = /catalog.sqlite.gz"):
                    block = origin.split(route + " {", 1)[1]
                    self.assertEqual(
                        block.strip().splitlines()[0],
                        "if ($approved_vm_source = 0) { return 403; }",
                    )
                self.assertIn(f"{peer}/32 1;", origin)
                self.assertNotIn(f"{other}/32 1;", origin)
                self.assertIn("listen 8080;", edge)
                plain, hop = edge.split("listen 9444 ssl;")
                self.assertNotIn("set_real_ip_from", plain)
                self.assertIn("ssl_verify_client on;", hop)
                self.assertIn("real_ip_header X-Real-IP;", edge)
                self.assertIn("203.0.113.0/25 1;", edge)
                self.assertIn("set_real_ip_from 203.0.113.0/25;", edge)
                self.assertIn("198.51.100.64/26 1;", edge)
                self.assertIn("set_real_ip_from 198.51.100.64/26;", edge)

    def test_rendered_redis_assets_schedule_rewrite_with_aof_enabled(self):
        with patch.object(tls, "certificate_serial", return_value="AA"):
            assets = entry_settings.render(
                cluster_policy(),
                **ASSETS,
            )
        for settings, start in (
            ("sessionsSettings", "start.sh"),
            ("entrySettings", "redis-start.sh"),
        ):
            with (
                self.subTest(settings=settings),
                tempfile.TemporaryDirectory() as tmp,
            ):
                result, calls, marker, manifest, active, orphans = (
                    rewrite_fixture(Path(tmp), assets[settings][start])
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                attempt = ["bgrewriteaof", "info persistence"]
                if settings == "sessionsSettings":
                    attempt.insert(
                        0, "pexpire depositar:session:snapshots 600000 NX"
                    )
                self.assertEqual(calls.read_text().splitlines(), attempt * 2)
                self.assertEqual(result.stdout.splitlines(), ["3600", "3600"])
                self.assertTrue(marker.is_file())
                segment = manifest.with_name("appendonly.aof.1.incr.aof")
                self.assertEqual(
                    manifest.read_text(), f"file {segment.name} seq 1 type i\n"
                )
                self.assertEqual(segment.read_text(), "keep")
                self.assertTrue(active.is_file())
                self.assertFalse(any(orphan.exists() for orphan in orphans))
                self.assertIn("appendonly yes", assets[settings]["redis.conf"])
                self.assertIn(
                    "appendfsync always", assets[settings]["redis.conf"]
                )
                self.assertIn('save ""', assets[settings]["redis.conf"])

    def test_native_assets_keep_tls_and_quota_policy(self):
        from tests.support.public_entry_compose import (
            example_config,
            render_public_entry,
        )

        config = example_config(
            native_gateway_subnet="198.51.100.0/29",
            native_gateway_tls=Path("/fixture/tls"),
            public_origin=ORIGIN,
        )
        with patch.object(tls, "certificate_serial", return_value="AA"):
            started = render_public_entry(config)["apisix_routes"]
            data = entry_settings.render(
                cluster_policy(),
                **ASSETS,
            )
        edge = data["entrySettings"]
        updated = json.loads(edge["apisix.yaml"].removesuffix("#END\n"))
        # The container tests start the fixture, so it needs the same rules.
        self.assertEqual(
            [r["id"] for r in started["routes"]],
            [r["id"] for r in updated["routes"]],
        )
        for before, after in zip(
            started["routes"], updated["routes"], strict=True
        ):
            self.assertEqual({"web-nginx:8081": 1}, after["upstream"]["nodes"])
            self.assertEqual("https", after["upstream"]["scheme"])
            self.assertEqual(
                {
                    k: v
                    for k, v in before["plugins"].items()
                    if k != "serverless-post-function"
                },
                {
                    k: v
                    for k, v in after["plugins"].items()
                    if k != "serverless-post-function"
                },
            )
        self.assertIn("203.0.113.0/25", edge["apisix.yaml"])
        self.assertIn("proxy_ssl_verify on;", edge["antibot-nginx.conf"])
        self.assertIn("ssl_verify_client on;", edge["config.yaml"])
        # The TLS server of the gateway hands each request to the gateway.
        [listener] = json.loads(edge["config.yaml"])["apisix"]["node_listen"]
        target = f"proxy_pass http://{listener['ip']}:{listener['port']};"
        self.assertIn(target, edge["config.yaml"])
        self.assertIn("listen 127.0.0.1:9443 ssl;", edge["config.yaml"])
        # The catalog file passes two servers here. Both wait for a slow
        # visitor.
        self.assertEqual(2, edge["config.yaml"].count("send_timeout 60s;"))
        gateway = data["gatewaySettings"]["active.conf"]
        bound = f"worker_shutdown_timeout {DRAIN_ALLOWANCE_SECONDS}s;\n"
        self.assertTrue(gateway.startswith(bound))
        self.assertIn("ssl_verify_client on;", gateway)
        self.assertIn("if ($ssl_client_serial != AA)", gateway)
        self.assertIn("server web:8000;", gateway)
        self.assertEqual(gateway.count("listen 127.0.0.1:8080;"), 1)
        self.assertIn("include /etc/nginx/website-private.conf;", gateway)
        self.assertEqual(
            session_redis_config.START, data["sessionsSettings"]["start.sh"]
        )

    def test_session_store_starts_only_on_an_empty_volume_or_with_its_log(
        self,
    ):
        check = session_redis_config.START.split("password=", 1)[0]
        with tempfile.TemporaryDirectory() as data:
            log = Path(data) / "appendonlydir"
            unnamed = Path(data) / "\n"
            for change, message, code in (
                (lambda: None, "session_redis_empty_volume", 0),
                (unnamed.touch, "session_redis_log_missing", 1),
                (log.mkdir, "session_redis_log_missing", 1),
                (
                    lambda: (log / "appendonly.aof.manifest").write_text(
                        "file appendonly.aof.1.incr.aof seq 1 type i\n"
                    ),
                    "",
                    0,
                ),
            ):
                change()
                result = subprocess.run(
                    ["/bin/sh", "-c", check.replace("/data", data)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                with self.subTest(message=message):
                    self.assertEqual(code, result.returncode)
                    self.assertEqual(
                        message, "".join(result.stderr.splitlines()[-1:])
                    )

    def test_country_observations_render_from_cluster_policy(self):
        with patch.object(tls, "certificate_serial", return_value="AA"):
            result = entry_settings.render(
                cluster_policy(),
                **ASSETS,
                country_collector="fixture.metrics.svc",
            )
        self.assertIn(
            "fixture.metrics.svc",
            result["entrySettings"]["antibot-nginx.conf"],
        )
