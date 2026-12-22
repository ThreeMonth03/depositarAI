"""Offline Helm render and strict Kubernetes validation."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import yaml

from search.api.retrieval.index import load_binding
from search.catalog.index_name import catalog_index
from search.model_policy import SCOPE_MODEL, SCOPE_MODEL_DIGEST
from search.operations.deployment import (
    k3s_assets,
    k3s_release,
    redis_session_assets,
    tls,
)
from search.operations.deployment.public_entry.antibot import (
    challenge_store_secret,
)
from search.operations.shared.paths import repository_root
from search.planning import index_filters
from search.secrets import read_secret
from search.transport.concurrency import AIConcurrency
from search.transport.version import CONVERSATION_CONTRACT_VERSION
from search.web import site_notice
from search.web.origin import validate_origin

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.integration, pytest.mark.dedicated]

ROOT = repository_root()
DEPLOY = ROOT / "deploy"
WEBSITE_FIXTURE = ROOT / "tests/fixtures/website/compose.yaml"
CHART = DEPLOY / "k3s/chart"
SCHEMAS = DEPLOY / "k3s/schemas"
FIXTURE = Path(__file__).with_name("values.yaml")
CPU_VALUES = DEPLOY / "k3s/values-shadow-cpu.yaml"
STAGING_VALUES = Path(__file__).with_name("values-staging.yaml")
NAMESPACE = "depositarai-shadow"
KUBERNETES_VERSION = "1.36.0"
DRAIN_ALLOWANCE_SECONDS = 130
SERVING = {
    "conversation-api",
    "web",
    "web-nginx",
}
GPU_MODELS = {"answer-model", "reranker", "scope-model"}


def prestop_sleep(container):
    hook = container.get("lifecycle", {}).get("preStop", {})
    return hook.get("sleep", {}).get("seconds", 0)


def assert_pod_drains(test, pod):
    grace = pod.get("terminationGracePeriodSeconds", 0)
    for container in pod["containers"]:
        with test.subTest(container=container["name"]):
            delay = prestop_sleep(container)
            test.assertGreater(delay, 0, "native preStop sleep is required")
            test.assertGreater(grace, delay + DRAIN_ALLOWANCE_SECONDS)


def assert_rolling_deployment(test, spec):
    test.assertEqual(
        {
            "type": "RollingUpdate",
            "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
        },
        spec["strategy"],
    )
    pod = spec["template"]["spec"]
    assert_pod_drains(test, pod)
    for container in pod["containers"]:
        test.assertIn("readinessProbe", container)
    if pod["containers"][0]["name"] in {"web", "public-edge"}:
        delay = prestop_sleep(pod["containers"][0])
        test.assertGreaterEqual(spec.get("minReadySeconds", 0), delay)


def assert_no_host_port(test, pod):
    test.assertFalse(
        any(
            "hostPort" in port
            for container in pod["containers"] + pod.get("initContainers", [])
            for port in container.get("ports", [])
        )
    )


def drained_deployments(test, objects, *, cpu=False, office=False):
    """Check strategy, drain, readiness and exclusive port ownership."""
    rolling, recreated = set(), set()
    recreate_names = GPU_MODELS | {"office-origin"}
    if not office:
        recreate_names.add("public-edge")
    if cpu:
        recreate_names.update(SERVING)
    for row in objects:
        if row["kind"] != "Deployment":
            continue
        name, pod = row["metadata"]["name"], row["spec"]["template"]["spec"]
        strategy = row["spec"].get("strategy")
        with test.subTest(deployment=name):
            if name != "office-origin":
                assert_no_host_port(test, pod)
            if name in recreate_names:
                test.assertEqual({"type": "Recreate"}, strategy)
                test.assertNotIn("minReadySeconds", row["spec"])
                test.assertNotIn("terminationGracePeriodSeconds", pod)
                test.assertFalse(any(map(prestop_sleep, pod["containers"])))
                recreated.add(name)
            elif name in SERVING | {"public-edge"}:
                assert_rolling_deployment(test, row["spec"])
                rolling.add(name)
            else:
                test.assertIsNone(strategy)
                test.assertNotIn("terminationGracePeriodSeconds", pod)
                test.assertFalse(any(map(prestop_sleep, pod["containers"])))
    return rolling, recreated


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


def cpu_millicores(quantity):
    return (
        int(quantity[:-1]) if quantity.endswith("m") else 1000 * int(quantity)
    )


def helm(
    *args, namespace=NAMESPACE, fixture=True, kube_version=KUBERNETES_VERSION
):
    values = ["--values", str(FIXTURE)] if fixture else []
    return subprocess.run(
        [
            "helm",
            "template",
            "shadow",
            str(CHART),
            "--namespace",
            namespace,
            "--kube-version",
            kube_version,
            *values,
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def validate(manifests, extra_schemas=None):
    extra = (
        []
        if extra_schemas is None
        else [
            "-schema-location",
            str(Path(extra_schemas) / "{{.ResourceKind}}{{.KindSuffix}}.json"),
        ]
    )
    return subprocess.run(
        [
            "kubeconform",
            "-strict",
            "-summary",
            "-kubernetes-version",
            KUBERNETES_VERSION,
            "-schema-location",
            str(SCHEMAS / "{{.ResourceKind}}{{.KindSuffix}}.json"),
            *extra,
        ],
        input=manifests,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def private_plans(test):
    from search.operations.deployment.public_entry import profile

    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    tls_root = root / "tls"
    tls_root.mkdir(mode=0o700)
    for key in tls.generation_files(*tls.NATIVE_PEERS):
        path = tls_root / key
        path.write_text("fixture")
        path.chmod(0o600)
    raw = {
        "schema_version": 1,
        "state_root": str(root),
        "public_origin": k3s_assets.ORIGIN,
        "antibot_enabled": True,
        "trusted_proxy_cidrs": ["10.253.249.5/32"],
        "network_subnets": {
            "website": "10.253.250.0/28",
            "quota": "10.253.250.16/28",
            "outbound": "10.253.250.32/28",
            "antibot-gateway": "10.253.250.48/28",
        },
        "native_gateway_subnet": "10.253.250.80/29",
        "native_gateway_tls": str(tls_root),
    }
    for n, key in enumerate(
        (
            "guest_session_secret_file",
            "antibot_signing_key_file",
            "edge_secret_file",
            "redis_password_file",
        ),
        1,
    ):
        path = root / key
        path.write_text(f"{n:064x}\n")
        path.chmod(0o600)
        raw[key] = str(path)
    config = profile.validate_public_entry_config(raw)
    return config


def cluster_policy():
    return k3s_assets.K3sEntryPolicy(
        k3s_assets.ORIGIN,
        Path("/fixture/tls"),
        ("fd00::5/128",),
    )


def assert_restricted(case, pod):
    """Refuse root and extra privileges in every container of the Pod."""
    case.assertTrue(pod["securityContext"]["runAsNonRoot"])
    case.assertGreater(pod["securityContext"]["runAsUser"], 0)
    for container in pod.get("initContainers", []) + pod["containers"]:
        case.assertEqual(
            {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
            container["securityContext"],
            container["name"],
        )


class AssetsTests(unittest.TestCase):
    def test_country_destination_requires_service_and_raw_access_off(self):
        marker = "    access_log /dev/stdout abuse_sampled if=$abuse_keep;\n"
        destination = "fixture-obs-country.observability.svc"
        result = k3s_assets.enable_country_observations(marker, destination)
        self.assertIn('1 "-";', result)
        self.assertIn("~^health: 0;", result)
        self.assertIn(
            "log_format country_observation '$country_address';", result
        )
        with self.assertRaisesRegex(ValueError, "raw_access_off"):
            k3s_assets.enable_country_observations(
                "access_log /dev/stdout abuse_traffic;\n" + marker, destination
            )
        with self.assertRaisesRegex(ValueError, "service_invalid"):
            k3s_assets.enable_country_observations(
                marker, destination + "; off"
            )

    def test_office_origin_terminates_mtls_and_uses_edge_service(self):
        config = replace(
            cluster_policy(), public_origin="https://office.example.test"
        )
        # A reverse forward can reach the Pod from a translated peer.
        for peer, other in (
            ("192.0.2.7", "198.51.100.7"),
            ("198.51.100.7", "192.0.2.7"),
        ):
            with self.subTest(peer=peer):
                with patch.object(
                    tls, "certificate_serial", return_value="AA"
                ):
                    assets = k3s_assets.render(
                        config,
                        dns_service_ip="203.0.113.53",
                        internal_cidrs=["203.0.113.0/25", "198.51.100.64/26"],
                        office_peer=peer,
                        client_fingerprints=["a" * 64],
                    )
                origin = assets["officeOriginSettings"]["nginx.conf"]
                edge = assets["entrySettings"]["antibot-nginx.conf"]
                self.assertIn(
                    "set $office_edge "
                    f"{k3s_assets.OFFICE_EDGE_SERVICE}:{k3s_assets.OFFICE_EDGE_PORT};",
                    origin,
                )
                self.assertIn("proxy_pass https://$office_edge;", origin)
                self.assertIn("proxy_ssl_verify on;", origin)
                self.assertIn("ssl_verify_client on;", origin)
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
                (old_peer,) = config.trusted_proxy_cidrs
                self.assertNotIn(f"set_real_ip_from {old_peer};", edge)

    def test_rendered_redis_assets_schedule_rewrite_with_aof_enabled(self):
        with patch.object(tls, "certificate_serial", return_value="AA"):
            assets = k3s_assets.render(
                cluster_policy(),
                dns_service_ip="203.0.113.53",
                internal_cidrs=["203.0.113.0/25"],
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
        from tests.support.public_entry_compose import render_public_entry

        config = private_plans(self)
        with patch.object(tls, "certificate_serial", return_value="AA"):
            compose = render_public_entry(config)
            data = k3s_assets.render(
                cluster_policy(),
                dns_service_ip="203.0.113.53",
                internal_cidrs=["203.0.113.0/25"],
            )
        edge = data["entrySettings"]
        updated = json.loads(edge["apisix.yaml"].removesuffix("#END\n"))
        self.assertEqual(
            [r["id"] for r in compose["apisix_routes"]["routes"]],
            [r["id"] for r in updated["routes"]],
        )
        for before, after in zip(
            compose["apisix_routes"]["routes"], updated["routes"], strict=True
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
        self.assertNotIn("10.253.250.", edge["apisix.yaml"])
        self.assertIn("proxy_ssl_verify on;", edge["antibot-nginx.conf"])
        self.assertIn("ssl_verify_client on;", edge["config.yaml"])
        self.assertIn("listen 127.0.0.1:9443 ssl;", edge["config.yaml"])
        gateway = data["gatewaySettings"]["active.conf"]
        bound = f"worker_shutdown_timeout {DRAIN_ALLOWANCE_SECONDS}s;\n"
        self.assertTrue(gateway.startswith(bound))
        self.assertIn("ssl_verify_client on;", gateway)
        self.assertIn("if ($ssl_client_serial != AA)", gateway)
        self.assertIn("server web:8000;", gateway)
        self.assertIn("listen 127.0.0.1:8080;", gateway)
        self.assertIn("location = /healthz { return 200; }", gateway)
        self.assertEqual(
            redis_session_assets.START, data["sessionsSettings"]["start.sh"]
        )

    def test_cpu_assets_use_the_nodeport_authority(self):
        config = replace(cluster_policy(), public_origin=k3s_assets.CPU_ORIGIN)
        with patch.object(tls, "certificate_serial", return_value="AA"):
            data = k3s_assets.render(
                config,
                dns_service_ip="203.0.113.53",
                internal_cidrs=["203.0.113.0/25"],
            )
        gateway = data["gatewaySettings"]["active.conf"]
        self.assertIn("listen 127.0.0.1:8080;", gateway)
        self.assertIn("include /etc/nginx/website-private.conf;", gateway)
        edge = data["entrySettings"]
        self.assertIn("'depositarai.test:30443'", edge["antibot-nginx.conf"])
        self.assertIn(
            "127.0.0.1:9443 $http_authorization;", edge["antibot-nginx.conf"]
        )
        self.assertIn("depositarai.test:30443", edge["apisix.yaml"])
        start = data["sessionsSettings"]["start.sh"]
        self.assertTrue(
            start.endswith(redis_session_assets.START.split("umask 077\n")[1])
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "data"
            store.mkdir()
            check = start.split("increment=", 1)[0].replace(
                "/data", str(store)
            )
            command = ["/bin/sh", "-ec", check]
            self.assertEqual(
                0, subprocess.run(command, check=False).returncode
            )
            aof = store / redis_session_assets.AOF_DIR
            manifest = aof / redis_session_assets.AOF_MANIFEST
            self.assertEqual(
                f"file {redis_session_assets.AOF_INITIAL_LOG} seq 1 type i\n",
                manifest.read_text(),
            )
            increment = aof / redis_session_assets.AOF_INITIAL_LOG
            self.assertEqual(b"", increment.read_bytes())
            increment.write_bytes(b"retained")
            self.assertEqual(
                0, subprocess.run(command, check=False).returncode
            )
            self.assertEqual(b"retained", increment.read_bytes())
            manifest.unlink()
            self.assertNotEqual(
                0, subprocess.run(command, check=False).returncode
            )
            self.assertFalse(manifest.exists())

    def test_native_assets_require_private_route_inputs(self):
        for networks, code in (
            ((), "k3s_native_shadow_profile"),
            (("0.0.0.0/0",), "trusted_proxy_invalid"),
        ):
            with (
                self.subTest(networks=networks),
                self.assertRaisesRegex(ValueError, code),
            ):
                k3s_assets.render(
                    replace(cluster_policy(), trusted_proxy_cidrs=networks),
                    dns_service_ip="203.0.113.53",
                    internal_cidrs=["203.0.113.0/25"],
                )

    def test_country_observations_render_from_cluster_policy(self):
        with patch.object(tls, "certificate_serial", return_value="AA"):
            result = k3s_assets.render(
                cluster_policy(),
                dns_service_ip="203.0.113.53",
                internal_cidrs=["203.0.113.0/25"],
                country_collector="fixture.metrics.svc",
            )
        self.assertIn(
            "fixture.metrics.svc",
            result["entrySettings"]["antibot-nginx.conf"],
        )


# These containers run another container's image.
SHARED_IMAGES = {
    "answer-model": "scope-model",
    "ollama-embedding": "filtered-embedding",
    "quota-redis": "session-redis",
}
CONTAINER_GPUS = {"scope-model": 1, "answer-model": 2, "reranker": 1}


def files(directory, *names):
    """Mount each named entry of one volume under the same file name."""
    return {f"{directory}/{name}": name for name in names}


# Each table maps what a mount reads from to its paths and their subPath.
# Every other container can write only to /tmp.
WRITABLE_MOUNTS = {
    "public-entry": {
        "memory apisix-conf": {"/usr/local/apisix/conf": None},
        "memory apisix-logs": {"/usr/local/apisix/logs": None},
    },
    "opensearch-search": {
        "memory opensearch-native": {"/run/opensearch-native": None},
        "memory opensearch-logs": {"/usr/share/opensearch/logs": None},
        "template data-index": {"/usr/share/opensearch/data": None},
    },
    "session-redis": {"template data-sessions": {"/data": None}},
    "quota-redis": {"template data-quota": {"/data": None}},
}
CONTAINER_MOUNTS = {
    "web": {
        "memory private-files": files(
            "/run/secrets",
            "api_key",
            "public_edge_key",
            "session_redis_password",
        ),
        "config test-notice": {"/run/site-notice": None},
    },
    "conversation-api": {
        "claim test-catalog-bundle": {"/catalog/sha256-" + "b" * 64: None},
        "config test-eligibility": {"/run/eligibility": None},
        "memory private-files": {
            **files("/run/index", "binding.json"),
            **files("/run/secrets", "api_key", "index_query_password"),
        },
        "secret test-catalog-tls": files("/run/index", "root-ca.pem"),
    },
    "scope-model": {"claim test-model-cache": {"/models": "api"}},
    "answer-model": {"claim test-model-cache": {"/models": "api"}},
    "reranker": {"claim test-model-cache": {"/model": "reranker"}},
    "filtered-embedding": {"claim test-model-cache": {"/models": "embedding"}},
    "ollama-embedding": {"claim test-model-cache": {"/models": "embedding"}},
    "opensearch-search": {
        "claim test-catalog-dictionary": {
            "/usr/share/opensearch/config/dictionary": None
        },
        "config test-catalog-settings": {
            **files("/usr/share/opensearch/config", "opensearch.yml"),
            **files(
                "/usr/share/opensearch/config/opensearch-security",
                "roles.yml",
                "roles_mapping.yml",
            ),
        },
        "secret test-catalog-tls": {
            **files(
                "/usr/share/opensearch/config",
                "node-key.pem",
                "node.pem",
                "root-ca.pem",
            ),
            **files(
                "/usr/share/opensearch/config/opensearch-security",
                "internal_users.yml",
            ),
        },
    },
    "web-nginx": {
        "config test-gateway-settings": {"/etc/nginx/k3s": None},
        "secret test-gateway-tls": {"/run/secrets/local-tls": None},
    },
    "session-redis": {
        "config test-sessions-settings": {"/run/session-store": None},
        "secret test-sessions-credentials": files(
            "/run/secrets", "session_redis_password"
        ),
    },
    "quota-redis": {
        "config test-entry-settings": {
            **files("/etc/depositar", "redis-start.sh"),
            **files("/etc/redis", "redis.conf"),
        },
        "secret test-entry-credentials": files(
            "/run/secrets", "redis-password"
        ),
    },
    "public-edge": {
        "config test-entry-mode": {
            "/etc/depositar-public-entry-mode/current": None
        },
        "config test-entry-settings": {
            **files(
                "/etc/nginx",
                "abuse.js",
                "antibot-errors.conf",
                "antibot-request.js",
            ),
            "/etc/nginx/nginx.conf": "antibot-nginx.conf",
        },
        "secret test-entry-tls": files(
            "/run/secrets/local-tls",
            "ca.pem",
            "public-edge.key",
            "public-edge.pem",
        ),
    },
    "public-entry": {
        "config test-entry-mode": {
            "/etc/depositar-public-entry-mode/current": None
        },
        "config test-entry-settings": {
            **files("/etc/depositar", "apisix-start.sh"),
            **files("/usr/local/apisix/conf", "apisix.yaml", "config.yaml"),
            **files(
                "/usr/local/apisix/apisix/plugins",
                "depositar-abuse.lua",
                "depositar-quota-refund.lua",
                "depositar-quota-response.lua",
            ),
            **files(
                "/usr/local/apisix/deps/share/lua/5.1",
                "depositar_identity.lua",
            ),
        },
        "secret test-entry-credentials": files(
            "/run/secrets",
            "edge-key",
            "guest-session-secret",
            "redis-password",
        ),
        "secret test-entry-tls": files(
            "/run/secrets/local-tls",
            "ca.pem",
            "public-entry.key",
            "public-entry.pem",
        ),
    },
    "antibot": {
        "config test-entry-settings": {
            "/etc/anubis/policy.yaml": "antibot-policy.yaml"
        },
        "secret test-entry-credentials": files(
            "/run/secrets", "antibot-signing-key"
        ),
    },
}
# An init container copies these into the private-files volume.
PRIVATE_FILES = {
    "web": {
        "secret test-query-credentials": files("/projected", "api_key"),
        "secret test-sessions-credentials": files(
            "/projected", "session_redis_password"
        ),
        "secret test-entry-credentials": {
            "/projected/public_edge_key": "edge-key"
        },
    },
    "conversation-api": {
        "config test-query-binding": files("/projected", "binding.json"),
        "secret test-query-credentials": files(
            "/projected", "api_key", "index_query_password"
        ),
    },
}


def volume_source(pod, name):
    """Describe the object that one of the Pod's volumes reads from."""
    volume = next((v for v in pod["volumes"] if v["name"] == name), None)
    if volume is None:
        return "template " + name
    if "persistentVolumeClaim" in volume:
        return "claim " + volume["persistentVolumeClaim"]["claimName"]
    if "configMap" in volume:
        return "config " + volume["configMap"]["name"]
    if "secret" in volume:
        return "secret " + volume["secret"]["secretName"]
    return volume["emptyDir"]["medium"].lower() + " " + name


def mounts_by_source(pod, container):
    """Return the container's read-only and writable mounts."""
    read_only, writable = {}, {}
    for mount in container["volumeMounts"]:
        mounts = read_only if mount.get("readOnly") else writable
        paths = mounts.setdefault(volume_source(pod, mount["name"]), {})
        paths[mount["mountPath"]] = mount.get("subPath")
    return read_only, writable


class HelmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        render = helm()
        if render.returncode:
            raise AssertionError(render.stderr)
        cls.render = render.stdout
        cls.objects = list(yaml.safe_load_all(render.stdout))
        cls.pods = {
            obj["metadata"]["name"]: obj["spec"]["template"]["spec"]
            for obj in cls.objects
            if obj["kind"] in {"Deployment", "StatefulSet"}
        }
        cls.containers = {
            c["name"]: (pod, c)
            for pod in cls.pods.values()
            for c in pod["containers"]
        }

    def test_only_rolling_serving_deployments_drain(self):
        rolling, recreated = drained_deployments(self, self.objects)
        self.assertEqual(SERVING, rolling)
        self.assertEqual(GPU_MODELS | {"public-edge"}, recreated)

    def test_conversation_images_and_pods_declare_the_same_contract(self):
        key = "io.depositar.ai.conversation.version"
        version = str(CONVERSATION_CONTRACT_VERSION)
        deployments = {
            obj["metadata"]["name"]: obj["spec"]["template"]["metadata"]
            for obj in self.objects
            if obj["kind"] == "Deployment"
        }
        for role, workload in (("api", "conversation-api"), ("web", "web")):
            with self.subTest(workload=workload):
                dockerfile = DEPLOY / "docker" / role / "Dockerfile"
                self.assertIn(
                    f'LABEL {key}="{version}"', dockerfile.read_text()
                )
                self.assertEqual(
                    version, deployments[workload]["annotations"][key]
                )

    def test_helm_restart_nonce_changes_only_the_target_pod_template(self):
        for nonce in ("001", "002"):
            with self.subTest(nonce=nonce):
                render = helm("--set-string", f"restartNonce.web={nonce}")
                self.assertEqual(0, render.returncode, render.stderr)
                validated = validate(render.stdout)
                self.assertEqual(0, validated.returncode, validated.stderr)
                objects = list(yaml.safe_load_all(render.stdout))
                [web] = [
                    obj
                    for obj in objects
                    if obj["kind"] == "Deployment"
                    and obj["metadata"]["name"] == "web"
                ]
                annotations = web["spec"]["template"]["metadata"][
                    "annotations"
                ]
                self.assertEqual(
                    nonce, annotations.pop("io.depositar.ai/restart-nonce")
                )
                self.assertEqual(self.objects, objects)

    def test_restart_nonce_rejects_non_deployments(self):
        for name in ("opensearch-search", "missing-deployment"):
            with self.subTest(name=name):
                result = helm("--set-string", f"restartNonce.{name}=fixture")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"restartNonce target {name}", result.stderr)

    def test_gpu_shadow_suppresses_anubis_request_metadata(self):
        _, antibot = self.containers["antibot"]
        self.assertIn(
            {"name": "SLOG_LEVEL", "value": "ERROR+1"}, antibot["env"]
        )

    def test_eligibility_writer_and_scraper_are_narrow_and_opt_in(self):
        self.assertNotIn("name: eligibility-writer", self.render)
        self.assertNotIn("name: conversation-api-metrics", self.render)
        result = helm(
            "--set",
            "eligibility.writer=fixture-writer,"
            "eligibility.metricsNamespace=fixture-observability,"
            "eligibility.metricsRelease=fixture",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = {
            (item["kind"], item["metadata"]["name"]): item
            for item in yaml.safe_load_all(result.stdout)
        }
        role = rendered["Role", "eligibility-writer"]
        self.assertEqual(
            [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["test-eligibility"],
                    "verbs": ["get", "patch"],
                }
            ],
            role["rules"],
        )
        binding = rendered["RoleBinding", "eligibility-writer"]
        self.assertEqual("fixture-writer", binding["subjects"][0]["name"])
        policy = rendered["NetworkPolicy", "conversation-api-metrics"]["spec"]
        (rule,) = policy["ingress"]
        (peer,) = rule["from"]
        self.assertEqual(
            {"kubernetes.io/metadata.name": "fixture-observability"},
            peer["namespaceSelector"]["matchLabels"],
        )
        self.assertEqual(
            "metrics",
            peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"],
        )

    def test_empty_capacity_reader_keeps_the_default_render(self):
        explicit = helm("--set-string", "refresh.capacityReader=")
        self.assertEqual(0, explicit.returncode, explicit.stderr)
        self.assertEqual(self.render, explicit.stdout)
        self.assertNotIn("-refresh-capacity-reader", explicit.stdout)

    def test_capacity_reader_grants_only_the_scheduler_reads(self):
        result = helm("--set-string", "refresh.capacityReader=fixture-reader")
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(yaml.safe_load_all(result.stdout))
        name = "shadow-refresh-capacity-reader"
        added = [item for item in objects if item["metadata"]["name"] == name]
        self.assertEqual(
            self.objects,
            [item for item in objects if item["metadata"]["name"] != name],
        )
        role, binding = added
        api_group = "rbac.authorization.k8s.io"
        self.assertEqual(
            {
                "apiVersion": f"{api_group}/v1",
                "kind": "ClusterRole",
                "metadata": {"name": name},
                "rules": [
                    {
                        "apiGroups": [""],
                        "resources": ["nodes"],
                        "verbs": ["get", "list"],
                    },
                    {
                        "apiGroups": [""],
                        "resources": ["pods"],
                        "verbs": ["list"],
                    },
                ],
            },
            role,
        )
        self.assertEqual(
            {
                "apiVersion": f"{api_group}/v1",
                "kind": "ClusterRoleBinding",
                "metadata": {"name": name},
                "roleRef": {
                    "apiGroup": api_group,
                    "kind": "ClusterRole",
                    "name": name,
                },
                "subjects": [
                    {
                        "apiGroup": api_group,
                        "kind": "User",
                        "name": "fixture-reader",
                    },
                ],
            },
            binding,
        )

    def test_offline_validation_uses_pinned_schemas(self):
        schema_dir = DEPLOY / "k3s/schemas"
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            result = validate(self.render)
        run.assert_called_once()
        self.assertEqual(
            [
                "kubeconform",
                "-strict",
                "-summary",
                "-kubernetes-version",
                "1.36.0",
                "-schema-location",
                str(schema_dir / "{{.ResourceKind}}{{.KindSuffix}}.json"),
            ],
            run.call_args.args[0],
        )
        schemas = sorted(schema_dir.glob("*.json"))
        bundle = sha256(b"".join(path.read_bytes() for path in schemas))
        self.assertEqual(
            "35293b792acee18cc86f043c2cd33f1ec48dd0b5ffd34ec8254e96e2b62418f6",
            bundle.hexdigest(),
            "Kubernetes 1.36.0 schema bundle changed",
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_offline_validation_rejects_unknown_fields_for_every_kind(self):
        examples = {obj["kind"]: obj for obj in self.objects}
        for kind, obj in examples.items():
            with self.subTest(kind=kind):
                invalid = {
                    **obj,
                    "spec": {**obj["spec"], "unexpectedField": True},
                }
                result = validate(yaml.safe_dump(invalid))
                output = result.stdout + result.stderr
                self.assertNotEqual(0, result.returncode, output)
                self.assertIn(
                    "at '/spec': additional properties "
                    "'unexpectedField' not allowed",
                    output,
                )

    def test_cpu_rehearsal_does_not_emit_raw_question_events(self):
        result = helm(
            "-f",
            str(CPU_VALUES),
            "--set",
            "rawQuestionEvents=true,sourceLogExpiryReady=true",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("DEPOSITAR_APP_EVENTS_RAW_TEXT", result.stdout)

    def test_only_the_conversation_api_can_reach_the_index(self):
        policies = {
            item["metadata"]["name"]: item["spec"]
            for item in self.objects
            if item["kind"] == "NetworkPolicy"
        }
        self.assertEqual(
            {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
            policies["shadow-default-deny"],
        )
        (index,) = (
            item["spec"]["template"]["metadata"]["labels"]
            for item in self.objects
            if item["kind"] == "StatefulSet"
            and item["metadata"]["name"] == "opensearch-search"
        )
        # Match labels only, so a policy that also uses matchExpressions
        # counts as reaching the index and fails this check.
        allowed = [
            rule
            for policy in policies.values()
            if policy["podSelector"].get("matchLabels", {}).items()
            <= index.items()
            for rule in policy.get("ingress", [])
        ]
        client = {**index, "app.kubernetes.io/component": "conversation-api"}
        self.assertEqual(
            [
                {
                    "from": [{"podSelector": {"matchLabels": client}}],
                    "ports": [{"port": 9200}],
                }
            ],
            allowed,
        )

    def test_chart_accepts_k3s_1_36(self):
        result = helm(kube_version="v1.36.7+k3s1")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(result.stdout.strip())

    def test_chart_rejects_adjacent_kubernetes_minors(self):
        for version in ("1.35.0", "1.37.0"):
            with self.subTest(version=version):
                result = helm(kube_version=version)
                self.assertNotEqual(0, result.returncode)
                self.assertIn("chart requires kubeVersion", result.stderr)
                self.assertIn(
                    f"incompatible with Kubernetes v{version}", result.stderr
                )

    def test_services_use_the_expected_images_devices_and_mounts(self):
        from search.operations.deployment.public_entry.profile import (
            APISIX_IMAGE,
        )
        from search.operations.image_recipes import ANUBIS_IMAGE

        images = {
            **yaml.safe_load(FIXTURE.read_text())["images"],
            "public-entry": APISIX_IMAGE,
            "antibot": ANUBIS_IMAGE,
        }
        self.assertEqual(set(CONTAINER_MOUNTS), set(self.containers))
        for role, (pod, container) in self.containers.items():
            with self.subTest(role=role):
                image = images[SHARED_IMAGES.get(role, role)]
                self.assertEqual(image, container["image"])
                self.assertEqual("IfNotPresent", container["imagePullPolicy"])
                count = CONTAINER_GPUS.get(role, 0)
                for key in ("requests", "limits"):
                    resources = container["resources"][key]
                    self.assertEqual(count, resources.get("nvidia.com/gpu", 0))
                self.assertEqual(bool(count), "runtimeClassName" in pod)
                self.assertFalse(pod["automountServiceAccountToken"])
                self.assertIn("readinessProbe", container)
                self._assert_mounts(role, pod, container)

    def test_pods_run_without_root_or_extra_privileges(self):
        office = yaml.safe_load_all(CutoverChartTests().render_office())
        for obj in (*self.objects, *office):
            if obj["kind"] in {"Deployment", "StatefulSet"}:
                with self.subTest(name=obj["metadata"]["name"]):
                    assert_restricted(self, obj["spec"]["template"]["spec"])

    def _assert_mounts(self, role, pod, container):
        read_only, writable = mounts_by_source(pod, container)
        self.assertEqual(CONTAINER_MOUNTS[role], read_only)
        self.assertEqual(
            {
                f"memory tmp-{role}": {"/tmp": None},
                **WRITABLE_MOUNTS.get(role, {}),
            },
            writable,
        )

    def test_private_files_come_from_the_expected_objects(self):
        self.assertEqual(
            {
                name: (
                    mounts,
                    {"memory private-files": {"/private-files": None}},
                )
                for name, mounts in PRIVATE_FILES.items()
            },
            {
                name: mounts_by_source(pod, container)
                for name, pod in self.pods.items()
                for container in pod.get("initContainers", [])
            },
        )

    def test_inference_model_store_bootstrap(self):
        """Ollama keeps its writable store beside the read-only models."""
        for role in ("scope-model", "answer-model"):
            with self.subTest(role=role):
                _, container = self.containers[role]
                self.assertEqual(["/bin/sh", "-ec"], container["command"])
                self.assertEqual(
                    [
                        "mkdir -p /tmp/ollama-models && "
                        "ln -snf /models/blobs /models/manifests "
                        "/tmp/ollama-models && exec ollama serve"
                    ],
                    container["args"],
                )
                env = {
                    item["name"]: item["value"] for item in container["env"]
                }
                self.assertEqual("/tmp/ollama-models", env["OLLAMA_MODELS"])
                self.assertEqual("1", env["OLLAMA_NOPRUNE"])

    def test_only_the_api_and_website_report_the_release_commit(self):
        result = helm("--set-string", "sourceRevision=" + "e" * 40)
        self.assertEqual(0, result.returncode, result.stderr)
        entry = {"name": "SOURCE_REVISION", "value": "e" * 40}
        reporting = {
            container["name"]
            for item in yaml.safe_load_all(result.stdout)
            if item["kind"] in {"Deployment", "StatefulSet"}
            for container in item["spec"]["template"]["spec"]["containers"]
            if entry in container["env"]
        }
        self.assertEqual({"web", "conversation-api"}, reporting)
        self.assertNotEqual(
            0, helm("--set-string", "sourceRevision=main").returncode
        )

    def test_release_bindings_match_product_settings(self):
        pod, web = self.containers["web"]
        env = {item["name"]: item["value"] for item in web["env"]}
        origin = validate_origin(env["WEB_ORIGIN"])
        self.assertEqual("127.0.0.1", origin.hostname)
        self.assertEqual(k3s_assets.ORIGIN, env["WEB_NATIVE_PUBLIC_ORIGIN"])
        self.assertEqual("session-redis", env["WEB_SESSION_REDIS_HOST"])
        self.assertNotIn("hostNetwork", pod)
        volume = next(
            v for v in pod["volumes"] if v["name"] == "entry-credentials"
        )
        self.assertEqual(
            "test-entry-credentials", volume["secret"]["secretName"]
        )
        for role in (
            "scope-model",
            "answer-model",
            "reranker",
            "ollama-embedding",
            "filtered-embedding",
        ):
            with self.subTest(role=role):
                pod, container = self.containers[role]
                mount = next(
                    m
                    for m in container["volumeMounts"]
                    if m["name"] == "model-cache"
                )
                self.assertTrue(mount["readOnly"])
                volume = next(
                    v for v in pod["volumes"] if v["name"] == "model-cache"
                )
                self.assertTrue(volume["persistentVolumeClaim"]["readOnly"])

    def test_route_is_opt_in_and_can_only_reach_admission(self):
        routes = [obj for obj in self.objects if obj["kind"] == "Ingress"]
        self.assertEqual(1, len(routes))
        route = routes[0]
        self.assertEqual(
            "migration",
            route["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.entrypoints"
            ],
        )
        (rule,) = route["spec"]["rules"]
        self.assertEqual("depositarai.test", rule["host"])
        (path,) = rule["http"]["paths"]
        self.assertEqual("public-edge", path["backend"]["service"]["name"])
        self.assertEqual("test-https", route["spec"]["tls"][0]["secretName"])
        for obj in self.objects:
            if obj["kind"] == "Service":
                self.assertEqual(
                    "ClusterIP", obj["spec"].get("type", "ClusterIP")
                )
        result = helm("--set", "route.enabled=false")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("kind: Ingress", result.stdout)

    def test_chart_refuses_unsafe_or_unprepared_inputs(self):
        self.assertNotEqual(0, helm(fixture=False).returncode)
        self.assertNotEqual(0, helm(namespace="default").returncode)
        for option in ("prepared=false", "route.enabled=false"):
            self.assertNotEqual(0, helm("--set-string", option).returncode)
        for option in (
            "images.web=web:mutable",
            "inputs.entryCredentials=",
            "route.tlsSecret=",
            "placement.gpuNodeLabel=",
        ):
            with self.subTest(option=option):
                self.assertNotEqual(0, helm("--set", option).returncode)

    def test_external_office_boundary_and_legacy_website_coverage(self):
        standalone = yaml.safe_load(WEBSITE_FIXTURE.read_text())["services"]
        self.assertLessEqual(set(standalone), set(self.containers))
        external = DEPLOY / "edge-tls"
        for name in (
            "vm.compose.json",
            "vm.ssh-reverse.compose.yaml",
        ):
            # Compose-specific tags are irrelevant to the service inventory.
            document = yaml.compose((external / name).read_text())
            fields = {key.value: value for key, value in document.value}
            self.assertEqual(
                {"edge"}, {key.value for key, _ in fields["services"].value}
            )
            self.assertNotIn("edge", self.containers)

    def test_container_logs_have_size_and_file_limits(self):
        host = yaml.safe_load((DEPLOY / "k3s/host/phase2.yaml").read_text())
        self.assertLessEqual(
            {"container-log-max-size=10Mi", "container-log-max-files=3"},
            set(host["kubelet-arg"]),
        )
        expected = {
            "driver": "local",
            "options": {"max-size": "10m", "max-file": "3"},
        }
        for compose in (WEBSITE_FIXTURE, DEPLOY / "edge-tls/vm.compose.json"):
            with self.subTest(compose=compose):
                for service in yaml.safe_load(compose.read_text())[
                    "services"
                ].values():
                    self.assertEqual(service["logging"], expected)

    def test_idle_expiry_is_scheduled_independently_of_writers(self):
        units = DEPLOY / "systemd"
        for name, schedule in (
            ("k3s", "daily"),
            ("trace", "hourly"),
        ):
            with self.subTest(timer=name):
                timer = (
                    units / f"depositarai-{name}-expiry.timer"
                ).read_text()
                self.assertIn(f"OnCalendar={schedule}\n", timer)
                self.assertIn("Persistent=true\n", timer)
                self._enable_timer(name)
        self.assertNotIn(
            "\nUser=",
            (units / "depositarai-trace-expiry.service.example").read_text(),
        )
        self.assertIn(
            "scripts/search_traces.py prune --root ",
            (units / "depositarai-trace-expiry.service.example").read_text(),
        )

    def _enable_timer(self, name):
        unit = f"depositarai-{name}-expiry.timer"
        with tempfile.TemporaryDirectory() as tmp:
            scope = ["--global"] if name == "trace" else []
            units = Path(tmp) / "etc/systemd" / ("user" if scope else "system")
            units.mkdir(parents=True)
            (units / "timers.target").touch()
            shutil.copyfile(DEPLOY / "systemd" / unit, units / unit)
            result = subprocess.run(
                ["systemctl", *scope, "--root", tmp, "enable", unit],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(
                (units / "timers.target.wants" / unit).is_symlink()
            )

    def test_archive_command_expires_only_aged_archives_in_managed_namespaces(
        self,
    ):
        service = (
            DEPLOY / "systemd/depositarai-k3s-expiry.service"
        ).read_text()
        (command,) = [
            line.removeprefix("ExecStart=")
            for line in service.splitlines()
            if line.startswith("ExecStart=")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for pod, remove in (
                ("depositarai-shadow_api", True),
                ("depositarai-metrics_prometheus", True),
                ("depositarai-observability_alloy", True),
                ("kube-system_traefik-test", True),
                ("default_foreign", False),
            ):
                container = Path(tmp) / pod / "app"
                container.mkdir(parents=True)
                for name, old in (
                    ("0.log.20261212.gz", True),
                    ("0.log", True),
                    ("0.log.20261215", False),
                ):
                    path = container / name
                    path.touch()
                    if old:
                        age = time.time() - 25 * 3600
                        os.utime(path, (age, age))
                    paths[path] = not (remove and name.endswith(".gz"))
            result = subprocess.run(
                [
                    arg.replace("/var/log/pods", tmp)
                    for arg in shlex.split(command)
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({path: path.exists() for path in paths}, paths)

    def test_raw_questions_require_node_expiry(self):
        rejected = helm("--set", "rawQuestionEvents=true")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(
            "requires verified node source log expiry", rejected.stderr
        )
        enabled = helm(
            "--set", "rawQuestionEvents=true,sourceLogExpiryReady=true"
        )
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        raw = {
            container["name"]: container["env"]
            for obj in yaml.safe_load_all(enabled.stdout)
            if obj["kind"] == "Deployment"
            for container in obj["spec"]["template"]["spec"]["containers"]
            if container["name"] in {"web", "conversation-api"}
        }
        for name in ("web", "conversation-api"):
            _, container = self.containers[name]
            self.assertIn(
                {"name": "DEPOSITAR_APP_EVENTS_RAW_TEXT", "value": "0"},
                container["env"],
            )
            self.assertIn(
                {"name": "DEPOSITAR_APP_EVENTS_RAW_TEXT", "value": "1"},
                raw[name],
            )

    def test_both_redis_statefulsets_use_patched_pinned_image(self):
        image = yaml.safe_load(FIXTURE.read_text())["images"]["session-redis"]
        for role in ("session-redis", "quota-redis"):
            with self.subTest(role=role):
                (obj,) = (
                    obj
                    for obj in self.objects
                    if obj["kind"] == "StatefulSet"
                    and obj["metadata"]["name"] == role
                )
                (container,) = obj["spec"]["template"]["spec"]["containers"]
                self.assertEqual(image, container["image"])
                self.assertEqual("IfNotPresent", container["imagePullPolicy"])

    def test_redis_rollout_checks_recent_rewrite(self):
        for role in ("session-redis", "quota-redis"):
            _, container = self.containers[role]
            self.assertIn(
                "/tmp/aof-rewritten -maxdepth 0 -type f -mmin -120",
                container["readinessProbe"]["exec"]["command"][-1],
            )

    def test_stateful_claims_are_retained_and_peers_are_sidecars(self):
        for obj in self.objects:
            if obj["kind"] != "StatefulSet":
                continue
            spec = obj["spec"]
            self.assertEqual(
                {"whenDeleted": "Retain", "whenScaled": "Retain"},
                spec["persistentVolumeClaimRetentionPolicy"],
            )
            (claim,) = spec["volumeClaimTemplates"]
            self.assertEqual("local-path", claim["spec"]["storageClassName"])
        self.assertEqual(
            {"public-edge", "public-entry", "antibot"},
            {c["name"] for c in self.pods["public-edge"]["containers"]},
        )
        self.assertEqual(
            {"opensearch-search", "ollama-embedding"},
            {c["name"] for c in self.pods["opensearch-search"]["containers"]},
        )


class CatalogStagingChartTests(unittest.TestCase):
    def render(self, *options, namespace=NAMESPACE):
        return helm(
            "-f",
            str(CPU_VALUES),
            "-f",
            str(STAGING_VALUES),
            *options,
            namespace=namespace,
        )

    def test_ollama_model_roots_use_writable_scratch(self):
        seen = set()
        for rendered in (helm(), self.render()):
            self.assertEqual(0, rendered.returncode, rendered.stderr)
            for workload in yaml.safe_load_all(rendered.stdout):
                if workload["kind"] not in {
                    "Deployment",
                    "StatefulSet",
                    "Job",
                }:
                    continue
                pod = workload["spec"]["template"]["spec"]
                volumes = {volume["name"]: volume for volume in pod["volumes"]}
                for container in (
                    pod.get("initContainers", []) + pod["containers"]
                ):
                    env = {
                        item["name"]: item["value"]
                        for item in container.get("env", [])
                    }
                    if "OLLAMA_MODELS" not in env:
                        continue
                    name = container["name"]
                    seen.add(name)
                    with self.subTest(container=name):
                        mounts = container["volumeMounts"]
                        model_root = Path(env["OLLAMA_MODELS"])
                        covering = [
                            mount
                            for mount in mounts
                            if model_root.is_relative_to(mount["mountPath"])
                        ]
                        self.assertTrue(covering)
                        scratch = max(
                            covering, key=lambda mount: len(mount["mountPath"])
                        )
                        self.assertFalse(scratch.get("readOnly", False))
                        self.assertIn("emptyDir", volumes[scratch["name"]])
                        (cache,) = [
                            mount
                            for mount in mounts
                            if mount["mountPath"] == "/models"
                        ]
                        self.assertTrue(cache["readOnly"])
        self.assertEqual(
            {
                "scope-model",
                "answer-model",
                "filtered-embedding",
                "ollama-embedding",
            },
            seen,
        )

    def test_embedding_starts_with_a_legacy_read_only_model_store(self):
        rendered = self.render()
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        (job,) = [
            doc
            for doc in yaml.safe_load_all(rendered.stdout)
            if doc["kind"] == "Job"
        ]
        (embed,) = job["spec"]["template"]["spec"]["initContainers"]
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cache = root / "cache"
        (cache / "blobs").mkdir(parents=True)
        (cache / "manifests").mkdir()
        (cache / "manifests/fixture").write_text("legacy\n")
        for path in (cache, cache / "blobs", cache / "manifests"):
            path.chmod(0o555)
            self.addCleanup(path.chmod, 0o755)

        scratch = root / "scratch"
        (root / "ollama").write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            '[ "$1" = serve ]\n'
            'mkdir "$OLLAMA_MODELS/manifests-v2"\n'
            'cat "$OLLAMA_MODELS/manifests/fixture"\n'
        )
        (root / "ollama").chmod(0o700)
        env = {item["name"]: item["value"] for item in embed["env"]}
        script = embed["args"][0].replace(env["OLLAMA_MODELS"], str(scratch))
        script = script.replace("/models/blobs", str(cache / "blobs"))
        script = script.replace("/models/manifests", str(cache / "manifests"))
        result = subprocess.run(
            [*embed["command"], script],
            env={
                **os.environ,
                "PATH": f"{root}:{os.environ['PATH']}",
                "OLLAMA_MODELS": str(scratch),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("legacy\n", result.stdout)
        self.assertTrue((scratch / "manifests-v2").is_dir())
        self.assertFalse((cache / "manifests-v2").exists())
        self.assertEqual(cache / "blobs", (scratch / "blobs").resolve())
        self.assertEqual(
            cache / "manifests", (scratch / "manifests").resolve()
        )

    def test_bootstrap_uses_the_same_job_without_donor_mounts(self):
        rendered = self.render(
            "--set",
            "catalogStaging.bootstrap=true,catalogStaging.donorSlot=,"
            "catalogStaging.donorManifest=,catalogStaging.evidenceClaim=,"
            "catalogStaging.vectorCacheClaim=",
        )
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        docs = list(yaml.safe_load_all(rendered.stdout))
        (job,) = [doc for doc in docs if doc["kind"] == "Job"]
        (settings,) = [doc for doc in docs if doc["kind"] == "ConfigMap"]
        inputs = json.loads(settings["data"]["inputs.json"])
        pod = job["spec"]["template"]["spec"]
        self.assertTrue(inputs["bootstrap"])
        self.assertFalse(inputs["allow_routed_bootstrap"])
        self.assertFalse(any(key.startswith("donor_") for key in inputs))
        self.assertEqual("stage-catalog", pod["containers"][0]["args"][0])
        self.assertEqual("ollama-embedding", pod["initContainers"][0]["name"])
        for name in ("evidence", "vector-cache"):
            self.assertNotIn(name, {v["name"] for v in pod["volumes"]})
        self.assert_network(docs, job["spec"])

    def test_live_embedding_is_only_available_in_an_isolated_bootstrap(self):
        flags = (
            "catalogStaging.bootstrap=true,"
            "catalogStaging.allowRoutedBootstrap=true,"
            "catalogStaging.useLiveEmbedding=true"
        )
        self.assertNotEqual(0, self.render("--set", flags).returncode)
        rendered = self.render(
            "--set", flags, namespace="depositarai-bootstrap-drill"
        )
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        docs = list(yaml.safe_load_all(rendered.stdout))
        (job,) = [doc for doc in docs if doc["kind"] == "Job"]
        pod = job["spec"]["template"]["spec"]
        self.assertNotIn("initContainers", pod)
        self.assertNotIn("model-cache", {v["name"] for v in pod["volumes"]})
        policies = {doc["metadata"]["name"]: doc for doc in docs}
        egress = policies["catalog-staging-egress"]["spec"]["egress"]
        component = "app.kubernetes.io/component"
        self.assertEqual([{"port": 11434}], egress[1]["ports"])
        self.assertEqual(
            [
                {
                    "namespaceSelector": {
                        "matchLabels": {
                            "kubernetes.io/metadata.name": "depositarai-shadow"
                        }
                    },
                    "podSelector": {
                        "matchLabels": {
                            "app.kubernetes.io/name": "depositarai-shadow",
                            component: "filtered-embedding",
                        }
                    },
                }
            ],
            egress[1]["to"],
        )

    def test_enabled_job_uses_existing_cli_and_has_one_isolated_write_target(
        self,
    ):
        rendered = self.render()
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        objects = list(yaml.safe_load_all(rendered.stdout))
        extra = os.environ.get("K3S_STAGING_SCHEMAS")
        if extra:
            validated = validate(rendered.stdout, extra)
            self.assertEqual(0, validated.returncode, validated.stdout)
        (job,) = [doc for doc in objects if doc["kind"] == "Job"]
        spec = job["spec"]
        self.assertEqual(
            {
                "suspend": True,
                "parallelism": 1,
                "completions": 1,
                "backoffLimit": 0,
                "activeDeadlineSeconds": 7290,
            },
            {key: value for key, value in spec.items() if key != "template"},
        )
        pod = spec["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertNotIn("runtimeClassName", pod)
        self.assertNotIn("fsGroup", pod["securityContext"])
        self.assertEqual({"depositarai-data": "fixture"}, pod["nodeSelector"])
        (cli,) = pod["containers"]
        (embed,) = pod["initContainers"]
        self.assertEqual("Always", embed["restartPolicy"])
        self.assertEqual(
            ["python", "-B", "scripts/depositarai.py"], cli["command"]
        )
        self.assertEqual(
            [
                "stage-catalog",
                "--existing-service",
                "/run/catalog-stage/inputs.json",
                "--wall-seconds",
                "7200",
            ],
            cli["args"],
        )
        self.assertEqual("/catalog/source", cli["workingDir"])
        for container in (cli, embed):
            self.assertEqual("IfNotPresent", container["imagePullPolicy"])
            self.assertEqual(
                container["resources"]["requests"],
                container["resources"]["limits"],
            )
            self.assertNotIn(
                "nvidia.com/gpu", container["resources"]["limits"]
            )
        assert_restricted(self, pod)
        self.assert_mounts(pod, cli)
        self.assert_network(objects, spec)
        self.assert_inputs(objects, pod, embed, embedding_cpu=3)

    def assert_mounts(self, pod, cli):
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        mounts = {mount["name"]: mount for mount in cli["volumeMounts"]}
        for name in ("source", "evidence", "catalog-bundle", "vector-cache"):
            self.assertTrue(volumes[name]["persistentVolumeClaim"]["readOnly"])
            self.assertTrue(mounts[name]["readOnly"])
        self.assertFalse(volumes["work"]["persistentVolumeClaim"]["readOnly"])
        self.assertEqual(
            [{"key": "root-ca.pem", "path": "root-ca.pem"}],
            volumes["catalog-tls"]["secret"]["items"],
        )
        self.assertTrue(
            all("hostPath" not in volume for volume in volumes.values())
        )

    def assert_network(self, objects, job):
        by_name = {doc["metadata"]["name"]: doc for doc in objects}
        labels = job["template"]["metadata"]["labels"]
        search = by_name["opensearch-search"]
        self.assertEqual("StatefulSet", search["kind"])
        pod = search["spec"]["template"]
        (container,) = pod["spec"]["containers"]
        self.assertEqual("opensearch-search", container["name"])
        self.assertTrue(
            any(
                mount["name"] == "catalog-dictionary"
                for mount in container["volumeMounts"]
            )
        )
        outbound = by_name["catalog-staging-egress"]["spec"]
        self.assertEqual(labels, outbound["podSelector"]["matchLabels"])
        self.assertEqual(
            [
                {
                    "to": [
                        {
                            "podSelector": {
                                "matchLabels": pod["metadata"]["labels"]
                            }
                        }
                    ],
                    "ports": [{"port": 9200}],
                }
            ],
            outbound["egress"],
        )
        inbound = by_name["catalog-staging-to-opensearch-search"]["spec"]
        self.assertEqual(
            [
                {
                    "from": [{"podSelector": {"matchLabels": labels}}],
                    "ports": [{"port": 9200}],
                }
            ],
            inbound["ingress"],
        )
        self.assertNotIn("public-edge", by_name)

    def assert_inputs(self, objects, pod, embed, *, embedding_cpu):
        (settings,) = [doc for doc in objects if doc["kind"] == "ConfigMap"]
        self.assertTrue(settings["immutable"])
        inputs = json.loads(settings["data"]["inputs.json"])
        self.assertEqual(embedding_cpu, inputs["embedding_cpu"])
        for resource in ("requests", "limits"):
            self.assertEqual(
                str(embedding_cpu), embed["resources"][resource]["cpu"]
            )
            self.assertEqual(
                "500m", pod["containers"][0]["resources"][resource]["cpu"]
            )
        embedding = inputs["embedding"]["services"]["ollama-embedding"]
        self.assertEqual(embed["image"], embedding["image"])
        self.assertEqual(
            {item["name"]: item["value"] for item in embed["env"]},
            embedding["environment"],
        )
        self.assertIn(
            inputs["bundle"],
            {
                mount["mountPath"]
                for mount in pod["containers"][0]["volumeMounts"]
            },
        )

    def test_embedding_cpu_override_updates_quota_and_writer_threads(self):
        result = self.render("--set", "catalogStaging.embeddingCPU=2")
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(yaml.safe_load_all(result.stdout))
        (job,) = [doc for doc in objects if doc["kind"] == "Job"]
        pod = job["spec"]["template"]["spec"]
        (embed,) = pod["initContainers"]
        self.assert_inputs(objects, pod, embed, embedding_cpu=2)

    def test_rejects_invalid_embedding_cpu(self):
        for option, value in (
            ("--set", "0"),
            ("--set", "4"),
            ("--set", "1.5"),
            ("--set-string", "2"),
        ):
            with self.subTest(option=option, value=value):
                result = self.render(
                    option, f"catalogStaging.embeddingCPU={value}"
                )
                self.assertNotEqual(0, result.returncode, result.stdout)
                self.assertIn("catalogStaging.embeddingCPU", result.stderr)

    def test_requires_index_only_and_distinct_prebound_claims(self):
        for flag in (
            "indexOnly=false",
            "route.enabled=true",
            "catalogStaging.vectorCacheClaim=test-catalog-work",
            "catalogStaging.donorManifest=invalid",
        ):
            with self.subTest(flag=flag):
                result = self.render("--set", flag)
                self.assertNotEqual(0, result.returncode, result.stdout)

    def test_resume_requires_explicit_unsuspend(self):
        result = self.render("--set", "catalogStaging.suspend=false")
        self.assertEqual(0, result.returncode, result.stderr)
        (job,) = [
            doc
            for doc in yaml.safe_load_all(result.stdout)
            if doc["kind"] == "Job"
        ]
        self.assertFalse(job["spec"]["suspend"])
        default = helm("-f", str(CPU_VALUES), "--set", "indexOnly=true")
        self.assertEqual(0, default.returncode, default.stderr)
        self.assertNotIn("kind: Job", default.stdout)


class CPUShadowTests(unittest.TestCase):
    def test_cpu_rehearsal_recreates_without_drain(self):
        result = helm("-f", str(CPU_VALUES))
        self.assertEqual(0, result.returncode, result.stderr)
        rolling, recreated = drained_deployments(
            self, yaml.safe_load_all(result.stdout), cpu=True
        )
        self.assertEqual(set(), rolling)
        self.assertEqual({"web", "web-nginx", "public-edge"}, recreated)

    def test_cpu_rehearsal_uses_the_prepared_public_refs(self):
        images = {
            name: f"example.test/{name}@sha256:{i:064x}"
            for i, name in enumerate(
                (
                    "public-edge",
                    "public-entry",
                    "antibot",
                    "session-redis",
                    "quota-redis",
                ),
                1,
            )
        }
        refs = [
            item
            for name, ref in images.items()
            for item in ("--set-string", f"images.{name}={ref}")
        ]
        shadow = helm("-f", str(CPU_VALUES), *refs)
        self.assertEqual(0, shadow.returncode, shadow.stderr)
        containers = {
            c["name"]: c["image"]
            for obj in yaml.safe_load_all(shadow.stdout)
            if obj["kind"] in {"Deployment", "StatefulSet"}
            for c in obj["spec"]["template"]["spec"]["containers"]
        }
        self.assertEqual(images, {name: containers[name] for name in images})
        ordinary = helm(*refs)
        self.assertEqual(0, ordinary.returncode, ordinary.stderr)
        containers = {
            c["name"]: c["image"]
            for obj in yaml.safe_load_all(ordinary.stdout)
            if obj["kind"] in {"Deployment", "StatefulSet"}
            for c in obj["spec"]["template"]["spec"]["containers"]
        }
        self.assertEqual(images["session-redis"], containers["session-redis"])
        self.assertEqual(images["session-redis"], containers["quota-redis"])
        self.assertEqual(images["public-edge"], containers["public-edge"])
        for role in ("antibot", "public-entry"):
            self.assertNotEqual(images[role], containers[role])

    def test_cpu_rehearsal_renders_without_an_embedding_manifest(self):
        values = yaml.safe_load(FIXTURE.read_text())
        del values["identity"]["embeddingManifest"]
        with tempfile.TemporaryDirectory() as tmp:
            rehearsal = Path(tmp) / "values.yaml"
            rehearsal.write_text(yaml.safe_dump(values))
            for options in ((), ("--set", "indexOnly=true")):
                with self.subTest(options=options):
                    result = helm(
                        "-f",
                        str(rehearsal),
                        "-f",
                        str(CPU_VALUES),
                        *options,
                        fixture=False,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual(0, validate(result.stdout).returncode)
            full = helm("-f", str(rehearsal), fixture=False)
            self.assertNotEqual(0, full.returncode)
            self.assertIn("identity.embeddingManifest", full.stderr)

    def test_cpu_rehearsal_has_no_model_clients_and_keeps_index_isolated(self):
        result = helm("-f", str(CPU_VALUES))
        self.assertEqual(result.returncode, 0, result.stderr)
        validated = validate(result.stdout)
        self.assertEqual(validated.returncode, 0, validated.stdout)
        objects = list(yaml.safe_load_all(result.stdout))
        self.assertEqual(
            {item["kind"] for item in objects},
            {"StatefulSet", "Deployment", "Service", "NetworkPolicy"},
        )
        pods = {
            item["metadata"]["name"]: item["spec"]["template"]["spec"]
            for item in objects
            if item["kind"] in {"StatefulSet", "Deployment"}
        }
        containers = {}
        for pod in pods.values():
            self.assertNotIn("runtimeClassName", pod)
            for container in pod["containers"]:
                containers[container["name"]] = container
                self.assertNotIn(
                    "nvidia.com/gpu", container["resources"]["limits"]
                )
                self.assertIn(
                    {"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"},
                    container["env"],
                )
        self.assertEqual(
            {
                "web",
                "web-nginx",
                "session-redis",
                "quota-redis",
                "public-edge",
                "public-entry",
                "antibot",
                "opensearch-search",
                "fixture-search",
            },
            containers.keys(),
        )
        self.assertEqual(
            1950,
            sum(
                cpu_millicores(c["resources"]["limits"]["cpu"])
                for c in containers.values()
            ),
        )
        self.assertTrue(
            all(
                c["resources"]["limits"]["cpu"]
                == c["resources"]["requests"]["cpu"]
                for c in containers.values()
            )
        )
        self.assertNotIn("model-cache", result.stdout)
        self.assertNotIn(
            "app.kubernetes.io/component: conversation-api", result.stdout
        )
        by_name = {item["metadata"]["name"]: item for item in objects}
        self.assertEqual(
            "opensearch-search",
            by_name["conversation-api"]["spec"]["selector"][
                "app.kubernetes.io/component"
            ],
        )
        self.assertEqual(
            containers["web"]["image"], containers["fixture-search"]["image"]
        )
        self.assertIn(
            {"name": "DEPOSITAR_APP_EVENTS", "value": "0"},
            containers["web"]["env"],
        )
        self.assertIn(
            {"name": "SLOG_LEVEL", "value": "ERROR+1"},
            containers["antibot"]["env"],
        )
        self.assertEqual(
            ["/ko-app/anubis", "-healthcheck", "-metrics-bind", ":9090"],
            containers["antibot"]["readinessProbe"]["exec"]["command"],
        )
        self.assertIn(
            {
                "name": "WEB_NATIVE_PUBLIC_ORIGIN",
                "value": k3s_assets.CPU_ORIGIN,
            },
            containers["web"]["env"],
        )
        self.assertEqual(
            [{"name": "Host", "value": "depositarai.test:30443"}],
            containers["public-edge"]["readinessProbe"]["httpGet"][
                "httpHeaders"
            ],
        )
        self.assertIn(
            {"name": "SHADOW_AUTHORITY", "value": "depositarai.test:30443"},
            containers["public-entry"]["env"],
        )
        self.assertIn(
            {"name": "action.auto_create_index", "value": "false"},
            containers["opensearch-search"]["env"],
        )

    def test_index_only_stage_keeps_clients_and_routes_offline(self):
        result = helm("-f", str(CPU_VALUES), "--set", "indexOnly=true")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(0, validate(result.stdout).returncode)
        objects = list(yaml.safe_load_all(result.stdout))
        self.assertEqual(
            {item["metadata"]["name"] for item in objects},
            {
                "opensearch-search",
                "opensearch-search-peer",
                "shadow-default-deny",
                "shadow-dns",
            },
        )
        (statefulset,) = (
            item for item in objects if item["kind"] == "StatefulSet"
        )
        pod = statefulset["spec"]["template"]["spec"]
        self.assertEqual(
            {"opensearch-search", "fixture-search"},
            {container["name"] for container in pod["containers"]},
        )
        self.assertIn(
            {
                "name": "fixture-catalog",
                "configMap": {"name": "shadow-fixture-catalog"},
            },
            pod["volumes"],
        )
        (claim,) = statefulset["spec"]["volumeClaimTemplates"]
        self.assertEqual("", claim["spec"]["storageClassName"])
        self.assertEqual(
            {"whenDeleted": "Retain", "whenScaled": "Retain"},
            statefulset["spec"]["persistentVolumeClaimRetentionPolicy"],
        )
        for options in (
            (),
            ("-f", str(CPU_VALUES), "--set", "route.enabled=true"),
        ):
            invalid = helm(*options, "--set", "indexOnly=true")
            self.assertNotEqual(0, invalid.returncode)
            self.assertIn("indexOnly requires", invalid.stderr)

    def test_cpu_shadow_uses_only_the_existing_tls_nodeport(self):
        result = helm("-f", str(CPU_VALUES), "--set", "route.enabled=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = list(yaml.safe_load_all(result.stdout))
        (ingress,) = (item for item in objects if item["kind"] == "Ingress")
        self.assertEqual(
            ingress["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.entrypoints"
            ],
            "websecure",
        )
        self.assertTrue(ingress["spec"]["tls"])
        (edge,) = (
            item
            for item in objects
            if item["kind"] == "Deployment"
            and item["metadata"]["name"] == "public-edge"
        )
        (antibot,) = (
            container
            for container in edge["spec"]["template"]["spec"]["containers"]
            if container["name"] == "antibot"
        )
        self.assertIn(
            {"name": "REDIRECT_DOMAINS", "value": "depositarai.test:30443"},
            antibot["env"],
        )
        self.assertTrue(
            all(
                item["spec"].get("type", "ClusterIP") == "ClusterIP"
                for item in objects
                if item["kind"] == "Service"
            )
        )
        other_namespace = helm("-f", str(CPU_VALUES), namespace="default")
        self.assertNotEqual(0, other_namespace.returncode)


class CutoverChartTests(unittest.TestCase):
    def render(self, *settings):
        return helm(
            "--set-string",
            "storage.className=",
            "--set",
            "route.enabled=false,cutover.enabled=true,cutover.nodeName=fixture",
            "--set-string",
            "cutover.publicOrigin=https://office.example.test,placement.gpuNodeLabel=",
            *settings,
        )

    def render_office(self, *settings):
        result = self.render(
            "--set",
            "cutover.gpuEnabled=true,cutover.redisEnabled=true,cutover.office.enabled=true",
            "--set",
            "cutover.office.settings=office,cutover.office.tls=office-tls",
            "--set-string",
            "cutover.office.bindAddress=192.0.2.7,cutover.office.bindPort=9443,cutover.office.vmCIDR=192.0.2.8/32",
            *settings,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        return result.stdout

    def test_serving_deployments_and_refresh_slots_have_time_to_drain(self):
        from search.operations.deployment import k3s_refresh

        result = self.render(
            "--set-string", "cutover.refreshSlot=0123456789abcdef"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(yaml.safe_load_all(result.stdout))
        rolling, recreated = drained_deployments(self, objects)
        self.assertEqual(SERVING, rolling)
        self.assertEqual(GPU_MODELS | {"public-edge"}, recreated)
        seed = next(
            obj
            for obj in objects
            if obj["kind"] == "Deployment"
            and obj["metadata"]["name"] == "conversation-api"
        )
        cluster = Mock(key="fixture")
        cluster.get.return_value = seed
        active = {"slot": "seed"}
        for slot in ("0123456789abcdef", "fedcba9876543210"):
            k3s_refresh.deploy(
                cluster,
                "catalog",
                active,
                {"slot": slot, "bundle_id": "a" * 64, "manifest": "b" * 64},
                {},
                "fixture",
            )
            args, fields = cluster.create.call_args
            self.assertEqual(("Deployment", f"conversation-api-{slot}"), args)
            deployment = fields["spec"]
            assert_pod_drains(self, deployment["template"]["spec"])
            cluster.get.return_value = {"spec": deployment}
            active = {"slot": slot}

    def test_trace_is_off_by_default(self):
        result = self.render("--set", "cutover.redisEnabled=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        for value in ("WEB_TRACE_ROOT", "search-traces", "trace-notice"):
            self.assertNotIn(value, result.stdout)

    def test_web_mounts_live_notice_without_trace_storage(self):
        result = self.render("--set", "notice.writer=fixture-refresh")
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = {
            (item["kind"], item["metadata"]["name"]): item
            for item in yaml.safe_load_all(result.stdout)
        }
        pod = objects["Deployment", "web"]["spec"]["template"]["spec"]
        (init,) = pod["initContainers"]
        (web,) = pod["containers"]
        root = str(site_notice.PROJECTED_MOUNT)
        self.assertEqual(
            [{"name": "notice", "mountPath": root, "readOnly": True}],
            [m for m in web["volumeMounts"] if m["name"] == "notice"],
        )
        self.assertIn(
            {"name": "WEB_PROJECTED_NOTICE_ROOT", "value": root},
            web["env"],
        )
        self.assertEqual(
            [{"name": "notice", "configMap": {"name": "test-notice"}}],
            [v for v in pod["volumes"] if v["name"] == "notice"],
        )
        self.assertNotIn("notice", {m["name"] for m in init["volumeMounts"]})
        self.assertNotIn(site_notice.FILENAME, init["args"][0])
        self.assertNotIn(
            str(site_notice.MOUNT),
            {m["mountPath"] for m in web["volumeMounts"]},
        )
        role = objects["Role", "notice-writer"]
        self.assertEqual(
            [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["test-notice"],
                    "verbs": ["get", "patch"],
                }
            ],
            role["rules"],
        )
        binding = objects["RoleBinding", "notice-writer"]
        self.assertEqual(
            {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "notice-writer",
            },
            binding["roleRef"],
        )
        self.assertEqual(
            [
                {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "User",
                    "name": "fixture-refresh",
                }
            ],
            binding["subjects"],
        )

    def test_notice_writer_is_opt_in(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("name: notice-writer", result.stdout)

    def test_trace_requires_retention_and_redis(self):
        for settings in (
            "trace.enabled=true,cutover.redisEnabled=true",
            "trace.enabled=true,trace.expiryReady=true",
        ):
            with self.subTest(settings=settings):
                result = self.render("--set", settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("persistent session Redis", result.stderr)

    def test_trace_storage_and_secrets_are_private_to_web(self):
        result = self.render(
            "--set",
            "cutover.redisEnabled=true,trace.enabled=true,trace.expiryReady=true",
            "--set-string",
            "trace.hostPath=/example/trace,trace.directory=/recordings,trace.nodeHostname=storage-node",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = {
            (item["kind"], item["metadata"]["name"]): item
            for item in yaml.safe_load_all(result.stdout)
        }
        volume_name = f"{NAMESPACE}-search-traces"
        volume = objects["PersistentVolume", volume_name]["spec"]
        claim = objects["PersistentVolumeClaim", "search-traces"]["spec"]
        self.assertEqual(volume["persistentVolumeReclaimPolicy"], "Retain")
        self.assertEqual(
            volume["claimRef"],
            {"namespace": NAMESPACE, "name": "search-traces"},
        )
        self.assertEqual(volume["local"]["path"], "/example/trace")
        (term,) = volume["nodeAffinity"]["required"]["nodeSelectorTerms"]
        self.assertEqual(
            term["matchExpressions"],
            [
                {
                    "key": "kubernetes.io/hostname",
                    "operator": "In",
                    "values": ["storage-node"],
                }
            ],
        )
        self.assertEqual(claim["volumeName"], volume_name)
        self.assertEqual(claim["storageClassName"], "")
        pod = objects["Deployment", "web"]["spec"]["template"]["spec"]
        volumes = {item["name"]: item for item in pod["volumes"]}
        self.assertEqual(
            volumes["search-traces"]["persistentVolumeClaim"]["claimName"],
            "search-traces",
        )
        secret = volumes["trace-notice"]["secret"]
        self.assertEqual(secret["secretName"], "site-notice")
        self.assertEqual(secret["defaultMode"], 0o600)
        self.assertEqual(
            secret["items"],
            [
                {"key": name, "path": name}
                for name in ("trace-allowance-key", "trace-deletion-contact")
            ],
        )
        self.assertEqual(
            pod["securityContext"]["fsGroupChangePolicy"], "OnRootMismatch"
        )
        (init,) = pod["initContainers"]
        (web,) = pod["containers"]
        mounts = {item["mountPath"]: item for item in web["volumeMounts"]}
        self.assertEqual(
            mounts["/recordings"],
            {
                "name": "search-traces",
                "mountPath": "/recordings",
                "subPath": "records",
            },
        )
        self.assertTrue(mounts["/site-notice"]["readOnly"])
        self.assertEqual(mounts["/site-notice"]["subPath"], "site-notice")
        self.assertIn(
            {"name": "WEB_TRACE_ROOT", "value": "/recordings"}, web["env"]
        )
        self.assertIn(
            {"name": "WEB_SESSION_REDIS_HOST", "value": "session-redis"},
            web["env"],
        )
        self.assertIn(
            {
                "name": "trace-notice",
                "mountPath": "/trace-notice",
                "readOnly": True,
            },
            init["volumeMounts"],
        )
        self.assertNotIn(
            "search-traces", {item["name"] for item in init["volumeMounts"]}
        )
        self.assertIn(
            "chmod 00700 /private-files/site-notice", init["args"][0]
        )
        self.assertIn("install -m 0600 -- /trace-notice/*", init["args"][0])
        for key, item in objects.items():
            if key == ("Deployment", "web") or key[0] not in {
                "Deployment",
                "StatefulSet",
            }:
                continue
            with self.subTest(workload=key):
                template = json.dumps(item["spec"]["template"])
                for value in (
                    "search-traces",
                    "trace-notice",
                    "WEB_TRACE_ROOT",
                ):
                    self.assertNotIn(value, template)

    def test_country_egress_only_allows_the_named_collector(self):
        result = self.render(
            "--set",
            "countryCollector.namespace=obs,countryCollector.release=test,"
            "countryCollector.entrySettings=country-entry",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = {
            item["metadata"]["name"]: item
            for item in yaml.safe_load_all(result.stdout)
            if item["kind"] in {"Deployment", "StatefulSet", "NetworkPolicy"}
        }
        for workload, expected in (
            ("public-edge", "country-entry"),
            ("quota-redis", "test-entry-settings"),
        ):
            volumes = objects[workload]["spec"]["template"]["spec"]["volumes"]
            (entry,) = [
                volume
                for volume in volumes
                if volume["name"] == "entry-settings"
            ]
            self.assertEqual(entry["configMap"]["name"], expected)
        policy = objects["public-edge-to-country"]["spec"]
        self.assertEqual(
            policy["podSelector"]["matchLabels"][
                "app.kubernetes.io/component"
            ],
            "public-edge",
        )
        (egress,) = policy["egress"]
        self.assertEqual(egress["ports"], [{"port": 1514, "protocol": "UDP"}])
        (peer,) = egress["to"]
        self.assertEqual(
            peer["namespaceSelector"]["matchLabels"],
            {"kubernetes.io/metadata.name": "obs"},
        )
        self.assertEqual(
            peer["podSelector"]["matchLabels"],
            {
                "app.kubernetes.io/name": "depositarai-observability",
                "app.kubernetes.io/instance": "test",
                "app.kubernetes.io/component": "alloy",
            },
        )
        self.assertNotEqual(
            self.render("--set", "countryCollector.namespace=obs").returncode,
            0,
        )

    def test_ai_concurrency_only_changes_expected_workload_environment(self):
        def render(capacity):
            result = self.render(
                "--set",
                "cutover.gpuEnabled=true,cutover.refreshSlot=seed",
                *(
                    arg
                    for key, value in capacity.plan().items()
                    for arg in ("--set", f"aiConcurrency.{key}={value}")
                ),
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return {
                (obj["kind"], obj["metadata"]["name"]): obj
                for obj in yaml.safe_load_all(result.stdout)
                if obj is not None
            }

        default = render(AIConcurrency())
        two_runners = {"OLLAMA_NUM_PARALLEL": "2"}
        for capacity, expected in (
            (
                AIConcurrency(max_inflight_turns=2),
                {"conversation-api": {"SEARCH_API_TURN_SLOTS": "2"}},
            ),
            (
                AIConcurrency(2, answer_slots=2, answer_ollama_parallel=2),
                {
                    "conversation-api": {
                        "SEARCH_API_TURN_SLOTS": "2",
                        "SEARCH_API_ANSWER_SLOTS": "2",
                    },
                    "answer-model": two_runners,
                },
            ),
            (
                AIConcurrency(4, 2, 2, 2, 2),
                {
                    "conversation-api": {
                        "SEARCH_API_TURN_SLOTS": "4",
                        "SEARCH_API_SCOPE_SLOTS": "2",
                        "SEARCH_API_ANSWER_SLOTS": "2",
                    },
                    "scope-model": two_runners,
                    "answer-model": two_runners,
                },
            ),
        ):
            with self.subTest(capacity=capacity):
                changed = render(capacity)
                for role, env in expected.items():
                    spec = changed["Deployment", role]["spec"]["template"]
                    (container,) = spec["spec"]["containers"]
                    values = {
                        entry["name"]: entry["value"]
                        for entry in container["env"]
                    }
                    self.assertEqual(env, {name: values[name] for name in env})
                    if role == "conversation-api":
                        container["env"] = [
                            entry
                            for entry in container["env"]
                            if entry["name"] not in env
                        ]
                    else:
                        for entry in container["env"]:
                            if entry["name"] == "OLLAMA_NUM_PARALLEL":
                                entry["value"] = "1"
                self.assertEqual(default, changed)

    def test_ai_concurrency_rejects_invalid_settings(self):
        for option in (
            "max_inflight_turns=0",
            "max_inflight_turns=5",
            "max_inflight_turns=1.5",
            "answer_slots=true",
            "answer_slots=2",
            "scope_slots=2",
            "scope_ollama_parallel=3",
            "answer_ollama_parallel=0",
            "unknown=1",
        ):
            with self.subTest(option=option):
                result = self.render("--set", f"aiConcurrency.{option}")
                self.assertNotEqual(0, result.returncode)
                self.assertRegex(result.stderr, r"aiConcurrency|slot count")

    def test_scope_startup_and_readiness_require_pinned_serving_model(self):
        result = self.render("--set", "cutover.gpuEnabled=true")
        self.assertEqual(0, result.returncode, result.stderr)
        deployment = next(
            item
            for item in yaml.safe_load_all(result.stdout)
            if item["kind"] == "Deployment"
            and item["metadata"]["name"] == "scope-model"
        )
        self.assertEqual(1, deployment["spec"]["replicas"])
        (container,) = deployment["spec"]["template"]["spec"]["containers"]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, tag = SCOPE_MODEL.split(":")
            repository = f"manifests/registry.ollama.ai/library/{model}"
            manifests = root / repository
            manifests.mkdir(parents=True)
            pins = DEPLOY / "models/ollama" / model
            incumbent = "8b-instruct-2512-q4_K_M"
            base = (pins / f"{incumbent}.json").read_bytes()
            (manifests / incumbent).write_bytes(base)
            pinned = (pins / f"{tag}.json").read_bytes()
            base_list = (
                f"NAME    ID    SIZE    MODIFIED\n"
                f"{model}:{incumbent}    {sha256(base).hexdigest()[:12]}"
            )
            scope_list = (
                f"{base_list}\n{SCOPE_MODEL}    {SCOPE_MODEL_DIGEST[:12]}"
            )
            ollama = root / "ollama"
            ollama.write_text(
                '#!/bin/sh -e\ntest "$*" = list\n'
                'printf "%s\\n" "$OLLAMA_LIST"\n'
            )
            ollama.chmod(0o700)
            candidate = manifests / tag
            for name, manifest, listing, ready in (
                ("incumbent only", b"", base_list, False),
                ("wrong manifest digest", pinned + b"\n", scope_list, False),
                ("tag missing from serving list", pinned, base_list, False),
                (
                    "wrong digest in serving list",
                    pinned,
                    f"{base_list}\n{SCOPE_MODEL}    {'0' * 12}",
                    False,
                ),
                ("pinned tag and digest", pinned, scope_list, True),
            ):
                if manifest:
                    candidate.write_bytes(manifest)
                for probe in ("startupProbe", "readinessProbe"):
                    with self.subTest(probe=probe, cache=name):
                        check = subprocess.run(
                            container[probe]["exec"]["command"],
                            env={
                                **os.environ,
                                "OLLAMA_MODELS": tmp,
                                "OLLAMA_LIST": listing,
                                "PATH": f"{tmp}:{os.environ['PATH']}",
                            },
                            capture_output=True,
                            text=True,
                            timeout=5,
                            check=False,
                        )
                        self.assertEqual(
                            ready, check.returncode == 0, check.stderr
                        )

    def test_refresh_slot_routes_to_one_generation_without_changing_seed(self):
        result = self.render(
            "--set-string", "cutover.refreshSlot=0123456789abcdef"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        api = {
            item["kind"]: item["spec"]
            for item in yaml.safe_load_all(result.stdout)
            if item and item["metadata"]["name"] == "conversation-api"
        }
        key = "depositarai-catalog-slot"
        seed = api["Deployment"]
        self.assertEqual("seed", seed["selector"]["matchLabels"][key])
        self.assertEqual("seed", seed["template"]["metadata"]["labels"][key])
        self.assertEqual("0123456789abcdef", api["Service"]["selector"][key])

    def test_refresh_slot_release_only_changes_seed_replicas(self):
        def api_objects(slot):
            result = self.render(
                "--set",
                "cutover.gpuEnabled=true",
                "--set-string",
                f"cutover.refreshSlot={slot}",
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return {
                row["kind"]: row
                for row in yaml.safe_load_all(result.stdout)
                if row and row["metadata"]["name"] == "conversation-api"
            }

        slot = "0123456789012345"
        seed = api_objects("seed")
        promoted = api_objects(slot)
        key = "depositarai-catalog-slot"
        self.assertEqual(slot, promoted["Service"]["spec"]["selector"][key])
        self.assertEqual(1, seed["Deployment"]["spec"].pop("replicas"))
        self.assertEqual(0, promoted["Deployment"]["spec"].pop("replicas"))
        self.assertEqual(seed["Deployment"], promoted["Deployment"])
        spec = promoted["Deployment"]["spec"]
        self.assertEqual("seed", spec["selector"]["matchLabels"][key])
        [api] = spec["template"]["spec"]["containers"]
        self.assertEqual(
            {"cpu": "2", "memory": "2Gi"}, api["resources"]["requests"]
        )

    def test_cutover_starts_with_gpu_redis_and_office_disabled(self):
        result = self.render()
        self.assertEqual(0, result.returncode, result.stderr)
        objects = {
            item["metadata"]["name"]: item
            for item in yaml.safe_load_all(result.stdout)
            if item["kind"] in {"Deployment", "StatefulSet"}
        }
        for name in (
            "scope-model",
            "answer-model",
            "reranker",
            "session-redis",
            "quota-redis",
        ):
            self.assertEqual(0, objects[name]["spec"]["replicas"])
        index = objects["opensearch-search"]["spec"]
        self.assertEqual(
            "", index["volumeClaimTemplates"][0]["spec"]["storageClassName"]
        )
        self.assertEqual(
            ["opensearch-search"],
            [c["name"] for c in index["template"]["spec"]["containers"]],
        )
        self.assertNotIn("hostPort", result.stdout)
        self.assertEqual(2000, self.active_cpu(objects, "limits"))
        self.assertEqual(2000, self.active_cpu(objects, "requests"))

    def active_cpu(self, workloads, kind):
        return sum(
            cpu_millicores(c["resources"][kind]["cpu"])
            for item in workloads.values()
            if item["spec"]["replicas"]
            for c in item["spec"]["template"]["spec"]["containers"]
        )

    def test_private_inputs_are_copied_under_the_pod_identity(self):
        result = self.render("--set", "identity.uid=12345,identity.gid=12346")
        self.assertEqual(0, result.returncode, result.stderr)
        pods = {
            item["metadata"]["name"]: item["spec"]["template"]["spec"]
            for item in yaml.safe_load_all(result.stdout)
            if item["kind"] == "Deployment"
        }
        expected = {
            "web": {"api_key", "public_edge_key", "session_redis_password"},
            "conversation-api": {
                "api_key",
                "index_query_password",
                "binding.json",
            },
        }
        for name, filenames in expected.items():
            with self.subTest(name=name):
                self.check_private_mounts(pods[name], filenames)

    def check_private_mounts(self, pod, filenames):
        (init,) = pod["initContainers"]
        (app,) = pod["containers"]
        self.assertEqual(app["image"], init["image"])
        self.assertEqual(12345, pod["securityContext"]["runAsUser"])
        self.assertEqual(12346, pod["securityContext"]["fsGroup"])
        self.assertEqual(
            "Memory",
            next(
                v["emptyDir"]["medium"]
                for v in pod["volumes"]
                if v["name"] == "private-files"
            ),
        )
        inputs = [
            m for m in init["volumeMounts"] if m["name"] != "private-files"
        ]
        self.assertEqual(
            filenames,
            {Path(m["mountPath"]).name for m in inputs if m["readOnly"]},
        )
        mounts = [
            m for m in app["volumeMounts"] if m["name"] == "private-files"
        ]
        self.assertEqual(
            filenames,
            {m["subPath"] for m in mounts if m["readOnly"]},
        )
        self.assertFalse(
            {m["name"] for m in app["volumeMounts"]}
            & {m["name"] for m in inputs}
        )

    def test_loader_reads_the_files_created_by_the_rendered_init_command(self):
        result = self.render()
        self.assertEqual(0, result.returncode, result.stderr)
        (pod,) = (
            item["spec"]["template"]["spec"]
            for item in yaml.safe_load_all(result.stdout)
            if item["kind"] == "Deployment"
            and item["metadata"]["name"] == "conversation-api"
        )
        (init,) = pod["initContainers"]
        bundle = SimpleNamespace(bundle_id="b" * 64, manifest_sha256="c" * 64)
        binding = {
            "index": catalog_index(bundle.bundle_id),
            "bundle_id": bundle.bundle_id,
            "manifest_sha256": bundle.manifest_sha256,
            "projection_schema": index_filters.VERSION,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projected, private = root / "projected", root / "private-files"
            projected.mkdir()
            private.mkdir()
            members = {
                "api_key": "a" * 64,
                "index_query_password": "d" * 64,
                "binding.json": json.dumps(binding),
            }
            for name, value in members.items():
                source = projected / name
                source.write_text(value)
                source.chmod(0o440 if name != "binding.json" else 0o644)
            (command,) = init["args"]
            command = command.replace("/projected/", f"{projected}/")
            command = command.replace("/private-files/", f"{private}/")
            for _ in range(2):
                subprocess.run(
                    [*init["command"], command], check=True, timeout=5
                )
            for name in members:
                info = (private / name).stat()
                self.assertEqual(os.geteuid(), info.st_uid)
                self.assertEqual(0o400, info.st_mode & 0o777)
                self.assertEqual(1, info.st_nlink)
            self.assertEqual(
                members["api_key"], read_secret(private / "api_key")
            )
            self.assertEqual(
                members["index_query_password"],
                read_secret(private / "index_query_password"),
            )
            self.assertEqual(
                binding, load_binding(private / "binding.json", bundle)
            )

    def test_office_precheck_has_only_the_pod_port(self):
        result = self.render(
            "--set",
            "cutover.office.precheck=true,cutover.office.settings=office,cutover.office.tls=office-tls",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        schema = validate(result.stdout)
        self.assertEqual(0, schema.returncode, schema.stdout + schema.stderr)
        objects = list(yaml.safe_load_all(result.stdout))
        row = next(
            x for x in objects if x["metadata"]["name"] == "office-origin"
        )
        (origin,) = row["spec"]["template"]["spec"]["containers"]
        self.assertEqual(
            [{"name": "service", "containerPort": 8443}], origin["ports"]
        )
        self.assertNotIn("hostPort", result.stdout)
        self.assertNotIn("office-to-origin", result.stdout)

    def test_office_listener_is_single_and_gpu_uses_approved_runtime(self):
        rendered = self.render_office()
        schema = validate(rendered)
        self.assertEqual(0, schema.returncode, schema.stdout + schema.stderr)
        objects = list(yaml.safe_load_all(rendered))
        self.assertFalse(any(x["kind"] == "Ingress" for x in objects))
        rolling, recreated = drained_deployments(self, objects, office=True)
        self.assertEqual(SERVING | {"public-edge"}, rolling)
        self.assertEqual(GPU_MODELS | {"office-origin"}, recreated)
        deploy = {
            x["metadata"]["name"]: x["spec"]
            for x in objects
            if x["kind"] == "Deployment"
        }
        for name, count in (
            ("scope-model", 1),
            ("answer-model", 2),
            ("reranker", 1),
        ):
            spec = deploy[name]["template"]["spec"]
            self.assertEqual("depositarai-nvidia", spec["runtimeClassName"])
            self.assertEqual(
                {
                    "depositarai-gpu-handoff": "approved",
                    "depositarai-gpu-product": "approved",
                },
                spec["nodeSelector"],
            )
            self.assertEqual(
                count,
                spec["containers"][0]["resources"]["limits"]["nvidia.com/gpu"],
            )
        (origin,) = deploy["office-origin"]["template"]["spec"]["containers"]
        self.assertEqual("office-origin", origin["name"])
        (listener,) = origin["ports"]
        self.assertEqual("192.0.2.7", listener["hostIP"])
        self.assertEqual(9443, listener["hostPort"])
        (policy,) = (
            x["spec"]
            for x in objects
            if x["metadata"]["name"] == "office-to-origin"
        )
        self.assertEqual(
            {"cidr": "192.0.2.8/32"},
            policy["ingress"][0]["from"][0]["ipBlock"],
        )

    def test_office_edge_service_pins_origin_connections(self):
        (service,) = (
            row["spec"]
            for row in yaml.safe_load_all(self.render_office())
            if row["kind"] == "Service"
            and row["metadata"]["name"] == "public-edge"
        )
        self.assertEqual("ClientIP", service["sessionAffinity"])
        self.assertEqual(
            {"clientIP": {"timeoutSeconds": k3s_release.HELM_WAIT_SECONDS}},
            service["sessionAffinityConfig"],
        )

    def test_office_service_only_admits_the_origin(self):
        objects = {
            (row["kind"], row["metadata"]["name"]): row["spec"]
            for row in yaml.safe_load_all(self.render_office())
            if "spec" in row
        }
        edge = objects["Deployment", "public-edge"]
        service = objects["Service", "public-edge"]
        self.assertEqual("ClusterIP", service["type"])
        self.assertEqual([{"name": "service", "port": 9444}], service["ports"])
        self.assertEqual(edge["selector"]["matchLabels"], service["selector"])
        self.assertNotIn(("Service", "office-origin"), objects)
        origin = objects["Deployment", "office-origin"]
        ingress = objects["NetworkPolicy", "office-origin-to-public-edge"]
        self.assertEqual(
            service["selector"], ingress["podSelector"]["matchLabels"]
        )
        self.assertEqual(
            [
                {
                    "from": [{"podSelector": origin["selector"]}],
                    "ports": [{"port": service["ports"][0]["port"]}],
                }
            ],
            ingress["ingress"],
        )
        egress = objects["NetworkPolicy", "office-origin-egress"]
        self.assertEqual(origin["selector"], egress["podSelector"])
        self.assertEqual(
            [
                {
                    "to": [{"podSelector": ingress["podSelector"]}],
                    "ports": ingress["ingress"][0]["ports"],
                }
            ],
            egress["egress"],
        )
        vm_access = objects["NetworkPolicy", "office-to-origin"]
        self.assertEqual(
            ["office-origin", "public-edge"],
            vm_access["podSelector"]["matchExpressions"][0]["values"],
        )
        self.assertEqual(
            [{"port": 8443, "protocol": "TCP"}],
            vm_access["ingress"][0]["ports"],
        )
        self.assertNotIn(("NetworkPolicy", "shadow-traefik"), objects)

    def test_office_shared_store_uses_its_own_secret(self):
        password = "e" * 64
        policy = challenge_store_secret(password)
        self.assertEqual(password, policy["antibot-redis-password"])
        store = json.loads(policy["antibot-policy.yaml"])["store"]
        target = urlsplit(store["parameters"]["url"])
        self.assertEqual("valkey", store["backend"])
        self.assertEqual(
            ("anubis", password), (target.username, target.password)
        )
        self.assertEqual(
            ("quota-redis", 6379, "/0"),
            (target.hostname, target.port, target.path),
        )
        with self.assertRaisesRegex(
            ValueError, "anubis_redis_password_invalid"
        ):
            challenge_store_secret("wrong")
        pods = {
            row["metadata"]["name"]: row["spec"]["template"]["spec"]
            for row in k3s_release.release_workloads(
                self.render_office(), NAMESPACE
            )
            if row["kind"] in {"Deployment", "StatefulSet"}
        }
        for pod, path in (
            ("public-edge", "/etc/anubis/policy.yaml"),
            ("quota-redis", "/run/secrets/antibot-redis-password"),
        ):
            spec = pods[pod]
            self.assertIn(
                "fixture-antibot-store",
                {
                    v["secret"]["secretName"]
                    for v in spec["volumes"]
                    if "secret" in v
                },
            )
            self.assertIn(
                path,
                {
                    m["mountPath"]
                    for c in spec["containers"]
                    for m in c["volumeMounts"]
                    if m["name"] == "antibot-store"
                },
            )

    def test_office_and_edge_input_checksums_roll_only_the_consumer(self):
        def deployments(manifest):
            return k3s_release._deployments(
                k3s_release.release_workloads(manifest, NAMESPACE)
            )

        settings = (
            "--set",
            "countryCollector.namespace=fixture,countryCollector.release=fixture,"
            "countryCollector.entrySettings=fixture-country-entry",
        )
        base = deployments(self.render_office(*settings))
        release = k3s_release.Release("fixture", NAMESPACE, "")
        versions = {}
        original = deepcopy(base)
        metadata_output = (
            'jsonpath={.metadata.uid}{" "}{.metadata.resourceVersion}'
        )
        with patch.object(
            release,
            "kube",
            side_effect=lambda _action, kind, name, *_args, **_kwargs: (
                f"{kind}-{name} {versions.get((kind, name), 1)}".encode()
            ),
        ) as kube:
            options = release.pin_input_checksums(original)
            references = {
                (args[1], args[2]) for args, _ in kube.call_args_list
            }
            self.assertIn(("configmap", "fixture-country-entry"), references)
            self.assertEqual(
                original, deployments(self.render_office(*settings, *options))
            )
            unchanged = deepcopy(base)
            self.assertEqual(options, release.pin_input_checksums(unchanged))
            self.assertEqual(original, unchanged)
            for reference in references:
                with self.subTest(reference=reference):
                    changed = deepcopy(base)
                    versions[reference] = 2
                    release.pin_input_checksums(changed)
                    versions.clear()
                    changed_names = {
                        name
                        for name in changed
                        if changed[name] != original[name]
                    }
                    self.assertEqual(
                        {"office-origin"}
                        if reference[1] in {"office", "office-tls"}
                        else {"public-edge"},
                        changed_names,
                    )
            secret_outputs = {
                args[3:]
                for args, _ in kube.call_args_list
                if args[:2] == ("get", "secret")
            }
            self.assertEqual({("-o", metadata_output)}, secret_outputs)

    def test_edge_affinity_update_needs_no_extra_rollout_capacity(self):
        rows = k3s_release.release_workloads(self.render_office(), NAMESPACE)
        desired = k3s_release._deployments(rows)
        (service,) = (
            row["spec"]
            for row in rows
            if row["kind"] == "Service"
            and row["metadata"]["name"] == "public-edge"
        )
        del service["sessionAffinity"]
        del service["sessionAffinityConfig"]
        incumbent = {"manifest": yaml.safe_dump_all(rows)}
        runner = Mock(slot="", namespace=NAMESPACE, routed="")
        runner.name = "fixture"
        runner.helm.return_value = b'[{"name": "fixture"}]'
        runner.status.return_value = runner.incumbent.return_value = incumbent
        runner.inventory.return_value = desired
        runner.kube.side_effect = [
            b'{"items":[{"metadata":{"name":"fixture"},"status":{"allocatable":{}}}]}',
            b'{"items":[]}',
        ]
        with redirect_stdout(StringIO()) as output:
            k3s_release.Release.plan(runner, desired)
        report = json.loads(output.getvalue())
        self.assertEqual("ok", report["capacity_preflight"])
        self.assertFalse(report["office_origin_template_changed"])
        self.assertIsNone(report["largest_cpu_surge"])
        self.assertEqual(0, report["required_cpu_m"])
        self.assertEqual(0, report["required_memory_mi"])

    def test_edge_image_rollout_keeps_origin_and_requires_full_surge(self):
        incumbent = self.render_office()
        refreshed = self.render_office(
            "--set-string",
            f"images.public-edge=example.test/edge@sha256:{'e' * 64}",
        )
        old = k3s_release._deployments(
            k3s_release.release_workloads(incumbent, NAMESPACE)
        )
        new = k3s_release._deployments(
            k3s_release.release_workloads(refreshed, NAMESPACE)
        )
        self.assertEqual(old["office-origin"], new["office-origin"])
        self.assertNotEqual(old["public-edge"], new["public-edge"])
        assert_rolling_deployment(self, new["public-edge"]["spec"])
        edge = new["public-edge"]["spec"]["template"]["spec"]
        self.assertEqual(
            {"public-edge", "public-entry", "antibot"},
            {c["name"] for c in edge["containers"]},
        )
        self.assertFalse(edge.get("hostNetwork"))
        self.assertTrue(
            all(
                {"emptyDir", "secret", "configMap"} & volume.keys()
                for volume in edge["volumes"]
            )
        )
        self.assertEqual(
            {"public-edge": "500m", "public-entry": "1", "antibot": "500m"},
            {
                c["name"]: c["resources"]["requests"]["cpu"]
                for c in edge["containers"]
            },
        )
        self.assert_edge_surge_capacity(incumbent, old, new)

    def test_first_office_split_accounts_for_the_new_origin_and_edge_surge(
        self,
    ):
        rendered = self.render_office()
        new = k3s_release._deployments(
            k3s_release.release_workloads(rendered, NAMESPACE)
        )
        old = deepcopy(new)
        origin = old.pop("office-origin")
        edge = old["public-edge"]["spec"]
        edge["strategy"] = {"type": "Recreate"}
        edge["template"]["spec"]["containers"].extend(
            origin["spec"]["template"]["spec"]["containers"]
        )
        incumbent = "\n---\n".join(map(json.dumps, old.values()))
        self.assert_edge_surge_capacity(incumbent, old, new, first=True)

    def assert_edge_surge_capacity(self, incumbent, old, new, *, first=False):
        runner = Mock(slot="", namespace=NAMESPACE, routed="")
        runner.name = "fixture"
        runner.helm.return_value = b'[{"name": "fixture"}]'
        runner.status.return_value = runner.incumbent.return_value = {
            "manifest": incumbent
        }
        runner.inventory.return_value = old
        pod = {
            "metadata": {"namespace": NAMESPACE},
            "status": {"phase": "Running"},
            "spec": {
                **old["public-edge"]["spec"]["template"]["spec"],
                "nodeName": "fixture",
            },
        }
        required = 2350 if first else 2100
        threshold = 4600 if first else 4100
        for allocatable_cpu, expected in (
            (threshold, "ok"),
            (threshold - 1, "refused"),
        ):
            with self.subTest(allocatable_cpu=allocatable_cpu):
                node = {
                    "metadata": {"name": "fixture"},
                    "status": {
                        "allocatable": {
                            "cpu": f"{allocatable_cpu}m",
                            "memory": "4Gi",
                        }
                    },
                }
                runner.kube.side_effect = iter(
                    (
                        json.dumps({"items": [node]}).encode(),
                        json.dumps({"items": [pod]}).encode(),
                    )
                )
                with redirect_stdout(StringIO()) as output:
                    if expected == "ok":
                        k3s_release.Release.plan(runner, new)
                    else:
                        with self.assertRaisesRegex(
                            ValueError, "scheduler capacity"
                        ):
                            k3s_release.Release.plan(runner, new)
                report = json.loads(output.getvalue())
                self.assertEqual(expected, report["capacity_preflight"])
                self.assertEqual(required, report["required_cpu_m"])
                self.assertEqual(
                    768 if first else 704, report["required_memory_mi"]
                )
                self.assertEqual(
                    first, report["office_origin_template_changed"]
                )
                self.assertEqual(
                    {
                        "deployment": "public-edge",
                        "cpu_m": 2000,
                        "memory_mi": 704,
                    },
                    report["largest_cpu_surge"],
                )

    def test_cutover_refuses_shadow_route_dynamic_storage_and_early_office(
        self,
    ):
        for value, message in (
            ("route.enabled=true", "no shadow route"),
            (
                "cutover.office.enabled=true,route.enabled=true",
                "the office profile requires route.enabled=false",
            ),
            (
                "cutover.office.precheck=true,route.enabled=true",
                "the office profile requires route.enabled=false",
            ),
            ("storage.className=local-path", "pre-bound claims"),
            ("cutover.office.enabled=true", "requires GPU and state"),
            (
                "cutover.office.enabled=true,cutover.office.precheck=true",
                "mutually exclusive",
            ),
        ):
            with self.subTest(value=value):
                result = (
                    self.render("--set-string", value)
                    if value.startswith("storage")
                    else self.render("--set", value)
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn(message, result.stderr)


class GPUPluginTests(unittest.TestCase):
    def test_gpu_namespace_denies_all_egress(self):
        root = DEPLOY / "k3s/gpu"
        daemon = yaml.safe_load((root / "device-plugin.yaml").read_text())
        policy = yaml.safe_load((root / "network.yaml").read_text())
        self.assertEqual(policy["kind"], "NetworkPolicy")
        self.assertEqual(
            policy["metadata"]["namespace"], daemon["metadata"]["namespace"]
        )
        self.assertEqual(
            policy["spec"],
            {"podSelector": {}, "policyTypes": ["Egress"], "egress": []},
        )
        pod = daemon["spec"]["template"]["spec"]
        self.assertFalse(pod.get("hostNetwork"))
        self.assertIs(pod["automountServiceAccountToken"], False)

    def test_gpu_admission_keeps_the_unlabeled_node_in_scope(self):
        manifest = DEPLOY / "k3s/gpu/admission.yaml"
        policy, binding = yaml.safe_load_all(manifest.read_text())
        self.assertEqual("ValidatingAdmissionPolicy", policy["kind"])
        self.assertEqual("ValidatingAdmissionPolicyBinding", binding["kind"])
        spec = policy["spec"]
        self.assertEqual("Fail", spec["failurePolicy"])
        self.assertEqual(
            {"apiVersion": "v1", "kind": "Node"}, spec["paramKind"]
        )
        constraints = spec["matchConstraints"]
        self.assertNotIn("namespaceSelector", constraints)
        (rule,) = constraints["resourceRules"]
        self.assertEqual({"CREATE", "UPDATE"}, set(rule["operations"]))
        self.assertIn("pods", rule["resources"])
        self.assertIn("pods/ephemeralcontainers", rule["resources"])
        self.assertNotIn("matchResources", binding["spec"])
        self.assertEqual(
            policy["metadata"]["name"], binding["spec"]["policyName"]
        )
        self.assertEqual(["Deny"], binding["spec"]["validationActions"])
        self.assertEqual(
            {
                "selector": {},
                "parameterNotFoundAction": "Deny",
            },
            binding["spec"]["paramRef"],
        )

    def test_gpu_admission_checks_host_network_and_added_capabilities(self):
        manifest = DEPLOY / "k3s/gpu/admission.yaml"
        policy, _ = yaml.safe_load_all(manifest.read_text())
        (condition,) = policy["spec"]["matchConditions"]
        expression = " ".join(condition["expression"].split())
        baseline = (
            "'AUDIT_WRITE', 'CHOWN', 'DAC_OVERRIDE', 'FOWNER', 'FSETID', "
            "'KILL', 'MKNOD', 'NET_BIND_SERVICE', 'SETFCAP', 'SETGID', "
            "'SETPCAP', 'SETUID', 'SYS_CHROOT'"
        )
        capability_check = (
            "c.?securityContext.?capabilities.?add.orValue([]).exists(cap, "
            f"!(cap.upperAscii() in [{baseline}]))"
        )
        self.assertIn("object.spec.?hostNetwork.orValue(false) ||", expression)
        self.assertEqual(expression.count(capability_check), 2)
        self.assertNotIn("hostPort", expression)

    def test_plugin_needs_the_label_and_explicit_uuid(self):
        root = DEPLOY / "k3s/gpu"
        runtime = yaml.safe_load((root / "runtime-class.yaml").read_text())
        daemon = yaml.safe_load((root / "device-plugin.yaml").read_text())
        self.assertEqual(
            "depositarai-gpu-plugin", daemon["metadata"]["namespace"]
        )
        pod = daemon["spec"]["template"]["spec"]
        self.assertEqual(runtime["metadata"]["name"], pod["runtimeClassName"])
        self.assertEqual(runtime["handler"], "nvidia")
        self.assertEqual(
            runtime["scheduling"]["nodeSelector"], pod["nodeSelector"]
        )
        self.assertEqual(
            pod["nodeSelector"], {"depositarai-gpu-handoff": "approved"}
        )
        (plugin,) = pod["containers"]
        self.assertRegex(plugin["image"], r"@sha256:[a-f0-9]{64}$")
        self.assertEqual(plugin["imagePullPolicy"], "Never")
        self.assertFalse(plugin["securityContext"]["privileged"])
        env = {var["name"]: var for var in plugin["env"]}
        for name in (
            "NVIDIA_VISIBLE_DEVICES",
            "DEPOSITARAI_APPROVED_GPU_UUIDS",
        ):
            self.assertEqual(
                env[name]["valueFrom"]["configMapKeyRef"],
                {"name": "depositarai-gpu-handoff", "key": "uuid"},
            )

    def test_plugin_refuses_to_register_an_unapproved_visible_set(self):
        root = DEPLOY / "k3s/gpu/device-plugin.yaml"
        daemon = yaml.safe_load(root.read_text())
        (plugin,) = daemon["spec"]["template"]["spec"]["containers"]
        shell, flag, start = plugin["command"]
        probe = 'fixture_smi() { printf "%s\\n" "$SEEN"; }\n'
        script = probe + start.replace("nvidia-smi ", "fixture_smi ").replace(
            "exec /usr/bin/nvidia-device-plugin", "exit 0"
        )
        uuid = "GPU-12345678-1234-1234-1234-123456789abc"
        four = [uuid.replace("12345678", f"{i:08d}") for i in range(4)]
        for allowed, seen, expected in (
            ("all", uuid, 1),
            ("", "", 1),
            (uuid, "", 1),
            (uuid, f"{uuid}\nGPU-foreign", 1),
            (uuid, uuid, 0),
            (",".join(four), "\n".join(reversed(four)), 0),
            (",".join(four), "\n".join(four[:-1]), 1),
            (",".join(four[:2]), "\n".join(four[:2]), 1),
            (",".join([uuid] * 4), uuid, 1),
        ):
            with self.subTest(allowed=allowed, seen=seen):
                result = subprocess.run(
                    [shell, flag, script],
                    env={
                        "NVIDIA_VISIBLE_DEVICES": "void",
                        "DEPOSITARAI_APPROVED_GPU_UUIDS": allowed,
                        "SEEN": seen,
                    },
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(expected, result.returncode, result.stderr)
