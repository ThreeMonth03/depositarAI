"""Offline Helm render and strict Kubernetes validation."""

import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace
from unittest.mock import Mock, patch

import yaml

from depositarai.api.retrieval.index import load_binding
from depositarai.catalog.index_name import catalog_index, scoped_query_user
from depositarai.conditions import index_fields
from depositarai.model_policy import SCOPE_MODEL, SCOPE_MODEL_DIGEST
from depositarai.operations.deployment import (
    certificate_check,
    entry_settings,
    session_redis_config,
    tls,
)
from depositarai.operations.deployment.public_entry import redis_disk
from depositarai.operations.deployment.release import run as release
from depositarai.operations.shared import kubernetes_yaml
from depositarai.operations.shared.paths import repository_root
from depositarai.secrets import read_secret
from depositarai.website_backend import site_notice
from depositarai.website_backend.origin import validate_origin
from tests.support.handbook import commands_under

ROOT = repository_root()
DEPLOY = ROOT / "deploy"
CHART = DEPLOY / "k3s/chart"
SCHEMAS = DEPLOY / "k3s/schemas"
FIXTURE = Path(__file__).with_name("values.yaml")
NAMESPACE = "2027"  # A number in YAML, unless a template quotes it
ORIGIN = "https://office.example.test"  # As in FIXTURE
LISTENER = ("-f", str(FIXTURE.with_name("values-listener.yaml")))
ASSETS = {
    "dns_service_ip": "203.0.113.53",
    "internal_cidrs": ["203.0.113.0/25"],
    "front_machine_peer": "192.0.2.7",
    "client_fingerprints": ["a" * 64],
}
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


def drained_deployments(test, objects, *, office=False):
    """Check strategy, drain, readiness and exclusive port ownership."""
    rolling, recreated = set(), set()
    recreate_names = GPU_MODELS | {"office-origin"}
    if not office:
        recreate_names.add("public-edge")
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


# Each verb is one kubectl call of the refresh, the hourly check or the notice.
REFRESH_RIGHTS = {
    "ClusterRole": {"nodes": {"list"}, "pods": {"list"}},
    "Role": {
        "endpointslices.discovery.k8s.io": {"list"},
        "deployments.apps": {
            "get",
            "list",
            "watch",
            "create",
            "patch",
            "delete",
        },
        "configmaps": {"create", "delete"},
        "secrets": {"create", "delete"},
        "services/conversation-api": {"get", "patch"},
        "configmaps/test-withdrawals": {"get", "patch"},
        "configmaps/test-notice": {"get", "patch"},
    },
}


def rights(role):
    """Return the verbs of a Role for each resource, or each named object."""
    found = {}
    for rule in role["rules"]:
        for group, resource, name in itertools.product(
            rule["apiGroups"],
            rule["resources"],
            rule.get("resourceNames", [None]),
        ):
            key = f"{resource}.{group}" if group else resource
            key = f"{key}/{name}" if name else key
            found.setdefault(key, set()).update(rule["verbs"])
    return found


DENIED = [
    "create secrets --all-namespaces",
    "get configmaps",
    "get secrets",
    "patch configmaps",
    "patch secrets",
]


def refresh_questions(missing=""):
    commands = commands_under(
        "nightly-refresh.md", "Rights in the cluster", block=2
    )
    fake = Path(__file__).with_name("fixtures") / "rights_questions.sh"
    names = (
        "SITE_NAMESPACE=2027 REFRESH_KUBECONFIG=fixture "
        "list_name=test-withdrawals notice_name=test-notice\n"
    )
    return subprocess.run(
        [
            *("bash", "-c", fake.read_text() + names + commands),
            *("rights", missing, *DENIED),
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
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


def cluster_policy():
    return entry_settings.K3sEntryPolicy(ORIGIN, Path("/fixture/tls"))


def assert_restricted(case, pod):
    """Refuse root and extra privileges in every container of the Pod."""
    case.assertEqual(
        "Strict", pod["securityContext"]["supplementalGroupsPolicy"]
    )
    case.assertTrue(pod["securityContext"]["runAsNonRoot"])
    case.assertGreater(pod["securityContext"]["runAsUser"], 0)
    case.assertGreater(pod["securityContext"]["runAsGroup"], 0)
    case.assertEqual(
        {"type": "RuntimeDefault"}, pod["securityContext"]["seccompProfile"]
    )
    for volume in pod["volumes"]:
        if "secret" in volume and volume["name"] != "trace-notice":
            case.assertEqual(0o440, volume["secret"]["defaultMode"])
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

    def test_office_origin_terminates_mtls_and_uses_edge_service(self):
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


# These containers run another container's image.
SHARED_IMAGES = {
    "answer-model": "scope-model",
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
        "claim test-catalog-cache": {"/download": "download"},
        "config test-notice": {"/run/site-notice": None},
        "config test-entry-mode": {
            "/etc/depositar-public-entry-mode/current": None
        },
        "config monitoring-records": {"/run/monitoring": None},
    },
    "conversation-api": {
        "claim test-catalog-bundle": {"/catalog/sha256-" + "b" * 64: None},
        "config test-withdrawals": {"/run/eligibility": None},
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
    "resource-extractor": {},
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
        # The rest of this volume names contact persons.
        "claim test-catalog-cache": {"/download": "download"},
        "config test-gateway-settings": {"/etc/nginx/k3s": None},
        "secret test-gateway-tls": files(
            "/run/secrets/local-tls",
            "ca.pem",
            "native-gateway.key",
            "native-gateway.pem",
        ),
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


def selects(selector, labels):
    """Say whether a network policy with this selector covers the Pod."""
    expected = {"In": True, "NotIn": False}
    return selector.get("matchLabels", {}).items() <= labels.items() and all(
        (labels.get(rule["key"]) in rule["values"])
        is expected[rule["operator"]]
        for rule in selector.get("matchExpressions", [])
    )


def yaml_children(node):
    if isinstance(node, yaml.MappingNode):
        return {key.value: (key, value) for key, value in node.value}
    return {}


def schema_properties(field, definitions):
    """Include the shared fields of a model before its own restrictions."""
    children = {}
    for part in field.get("allOf", [field]):
        if "$ref" in part:
            name = part["$ref"].split("/")[-1]
            children.update(definitions[name].get("properties", {}))
    for part in field.get("anyOf", []):
        children.update(part.get("properties", {}))
    return children | field.get("properties", {})


def test_site_labels_follow_the_chart_or_its_override():
    for name in ("depositarai", "depositarai-shadow"):
        options = (
            () if name == "depositarai" else ("--set", f"nameOverride={name}")
        )
        result = helm(*options)
        assert result.returncode == 0, result.stderr
        for row in kubernetes_yaml.objects(result.stdout):
            spec = row.get("spec", {})
            key = "app.kubernetes.io/name"
            if row["kind"] in {"Deployment", "StatefulSet"}:
                assert spec["template"]["metadata"]["labels"][key] == name
                assert spec["selector"]["matchLabels"][key] == name
            if row["kind"] == "Service":
                assert spec["selector"][key] == name
            if row["kind"] == "NetworkPolicy":
                labels = spec["podSelector"].get("matchLabels", {})
                assert labels.get(key, name) == name


class _OwnerCheck:
    """The schema assigns each choice to the operator or a command."""

    choices = "# What you choose"
    commands = "# What the commands fill in"

    def __init__(self, case, lines, owners, schema):
        self.case, self.lines, self.owners = case, lines, owners
        self.schema = schema

    def has_choice(self, field):
        if not isinstance(field, dict) or "x-owner" in field:
            return False
        children = schema_properties(field, self.schema["definitions"])
        return not children or any(map(self.has_choice, children.values()))

    def sections(self, root):
        for heading in (self.choices, self.commands):
            self.case.assertEqual(self.lines.count(heading), 1, heading)
        start = self.lines.index(self.choices)
        split = self.lines.index(self.commands)
        self.case.assertLess(start, split, self.choices)
        for key, _ in root.value:
            name = key.value
            line = key.start_mark.line
            if self.has_choice(self.schema["properties"][name]):
                self.case.assertTrue(
                    start < line < split,
                    f"{name} belongs under {self.choices}",
                )
            else:
                self.case.assertGreater(
                    line, split, f"{name} belongs under {self.commands}"
                )

    def comment(self, key):
        index = key.start_mark.line
        remark = self.lines[index].partition("#")[2]
        prefix = " " * key.start_mark.column + "#"
        while index and self.lines[index - 1].startswith(prefix):
            index -= 1
            if self.lines[index] in (self.choices, self.commands):
                break
            remark += " " + self.lines[index][len(prefix) :]
        return remark.strip()

    def field(self, field, node, path, remarks=""):
        if (owner := field.get("x-owner")) in self.owners:
            words = f"Set by {self.owners[owner]}."
            self.case.assertIn(words, remarks, path)
        children = schema_properties(field, self.schema["definitions"])
        for name in yaml_children(node):
            self.case.assertIn(name, children, f"{path}.{name} needs a group")
        for name in field.get("propertyNames", {}).get("enum", []):
            self.case.assertIn(name, remarks, f"{path}.{name} needs a comment")
        for name, child in children.items():
            if child is not False:
                self.child(child, node, name, path, remarks)
        for child in field.get("patternProperties", {}).values():
            self.field(child, node, path, remarks)

    def child(self, child, node, name, path, remarks):
        path = f"{path}.{name}" if path else name
        defaults = yaml_children(node)
        if name in defaults:
            key, value = defaults[name]
            comment = self.comment(key)
            if self.has_choice(child):
                self.case.assertTrue(
                    comment.strip(". ") not in ("", name, path),
                    f"{path} needs a comment",
                )
                if not child.get("properties"):
                    self.case.assertNotIn("Set by ", comment, path)
            else:
                self.case.assertIn("Set by ", comment, path)
            self.field(child, value, path, comment)
            return
        if child.get("x-owner") == "retired":
            return
        if "const" in child and child["const"] == "":
            return
        self.case.assertRegex(
            remarks, rf"\b{re.escape(name)}\b", f"{path} needs a comment"
        )
        self.field(child, None, path, remarks)


class HelmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        render = helm()
        if render.returncode:
            raise AssertionError(render.stderr)
        cls.render = render.stdout
        cls.objects = list(kubernetes_yaml.objects(render.stdout))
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

    def test_helm_restart_nonce_changes_only_the_target_pod_template(self):
        for nonce in ("001", "002"):
            with self.subTest(nonce=nonce):
                render = helm("--set-string", f"restartNonce.web={nonce}")
                self.assertEqual(0, render.returncode, render.stderr)
                validated = validate(render.stdout)
                self.assertEqual(0, validated.returncode, validated.stderr)
                objects = list(kubernetes_yaml.objects(render.stdout))
                [web] = [
                    obj
                    for obj in objects
                    if obj["kind"] == "Deployment"
                    and obj["metadata"]["name"] == "web"
                ]
                metadata = web["spec"]["template"]["metadata"]
                self.assertEqual(
                    {"io.depositar.ai/restart-nonce": nonce},
                    metadata.pop("annotations"),
                )
                self.assertEqual(self.objects, objects)

    def test_restart_nonce_rejects_non_deployments(self):
        for name in ("opensearch-search", "missing-deployment"):
            with self.subTest(name=name):
                result = helm("--set-string", f"restartNonce.{name}=fixture")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(
                    "restartNonce target must be a rendered Deployment",
                    result.stderr,
                )

    def test_the_logs_have_no_anubis_request_metadata(self):
        _, antibot = self.containers["antibot"]
        self.assertIn(
            {"name": "SLOG_LEVEL", "value": "ERROR+1"}, antibot["env"]
        )

    def test_eligibility_scraper_is_narrow_and_opt_in(self):
        self.assertNotIn("name: conversation-api-metrics", self.render)
        result = helm(
            "--set",
            "withdrawals.metricsNamespace=fixture-observability,"
            "withdrawals.metricsRelease=fixture",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = {
            (item["kind"], item["metadata"]["name"]): item
            for item in kubernetes_yaml.objects(result.stdout)
        }
        policy = rendered["NetworkPolicy", "conversation-api-metrics"]["spec"]
        (rule,) = policy["ingress"]
        service = rendered["Service", "conversation-api"]["spec"]
        (api,) = service["ports"]
        self.assertEqual(
            [{"port": api["port"], "protocol": "TCP"}], rule["ports"]
        )
        (peer,) = rule["from"]
        self.assertEqual(
            {"kubernetes.io/metadata.name": "fixture-observability"},
            peer["namespaceSelector"]["matchLabels"],
        )
        self.assertEqual(
            {
                "app.kubernetes.io/name": "depositarai-observability",
                "app.kubernetes.io/instance": "fixture",
                "app.kubernetes.io/component": "metrics",
            },
            peer["podSelector"]["matchLabels"],
        )

    def test_refresh_user_gets_exactly_the_rights_it_uses(self):
        self.assertNotIn("rbac.authorization.k8s.io", self.render)
        self.assertEqual(self.render, helm("--set", "refresh=null").stdout)
        result = helm("--set-string", "refresh.user=fixture-refresh")
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
        added = [item for item in objects if item not in self.objects]
        self.assertEqual(
            self.objects, [item for item in objects if item in self.objects]
        )
        roles = {item["kind"]: item for item in added}
        self.assertEqual(4, len(added))
        for kind, metadata in (
            ("ClusterRole", {"name": "shadow-refresh-capacity-reader"}),
            ("Role", {"name": "shadow-refresh", "namespace": NAMESPACE}),
        ):
            name = metadata["name"]
            role, binding = roles[kind], roles[kind + "Binding"]
            self.assertEqual(metadata, role["metadata"])
            self.assertEqual(REFRESH_RIGHTS[kind], rights(role))
            self.assertEqual(metadata, binding["metadata"])
            group = "rbac.authorization.k8s.io"
            self.assertEqual(
                {"apiGroup": group, "kind": kind, "name": name},
                binding["roleRef"],
            )
            self.assertEqual(
                [
                    {
                        "apiGroup": group,
                        "kind": "User",
                        "name": "fixture-refresh",
                    }
                ],
                binding["subjects"],
            )

        self.check_refresh_questions(roles)

    def check_refresh_questions(self, roles):
        grants = []
        for kind in REFRESH_RIGHTS:
            for resource, verbs in rights(roles[kind]).items():
                resource = resource.replace("services/", "service/")
                resource = resource.replace("configmaps/", "configmap/")
                if resource == "pods":
                    resource += " --all-namespaces"
                grants.extend(f"{verb} {resource}" for verb in verbs)
        result = refresh_questions()
        self.assertEqual(0, result.returncode)
        before, after = result.stdout.split("These must be no:\n")
        self.assertCountEqual(
            [f"{call}: yes" for call in grants], before.splitlines()
        )
        self.assertCountEqual(
            [f"{call}: no" for call in DENIED], after.splitlines()
        )
        self.assertCountEqual(grants + DENIED, result.stderr.splitlines())

    def test_missing_refresh_answer_stands_out(self):
        for question in ("get deployments.apps", "get secrets"):
            with self.subTest(question=question):
                result = refresh_questions(question)
                self.assertIn(f"{question}: ?", result.stdout.splitlines())
                self.assertEqual(24, len(result.stdout.splitlines()) - 1)

    def test_no_older_name_gives_an_account_the_rights_of_the_refresh(self):
        for name in (
            "refresh.capacityReader",
            "eligibility.writer",
            "notice.writer",
        ):
            with self.subTest(name=name):
                old = ("--set-string", f"{name}=fixture-reader")
                refused = helm(*old)
                self.assertNotEqual(0, refused.returncode)
                self.assertIn("additional properties", refused.stderr)
                unchecked = helm(*old, "--skip-schema-validation")
                self.assertEqual(self.render, unchecked.stdout)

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
            "9977ce21d250cd270e54feabc54a2eac7a63b2e20c26528e27e69754d75384f4",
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

    def check_owners(self, definitions, field, default, path):
        children = schema_properties(field, definitions)
        # A value without an owner is for the operator of the site.
        self.assertIn(
            field.get("x-owner", "install"),
            {"install", "release", "frontMachine", "command", "retired"},
            path,
        )
        for child in field.get("patternProperties", {}).values():
            self.check_owners(definitions, child, {}, path)
        if not children:
            return
        if default is None and "anyOf" in field:
            default = {}
        self.assertLessEqual(set(default), set(children), path)
        for name, child in children.items():
            if child is not False:
                self.check_owners(
                    definitions, child, default.get(name, {}), f"{path}.{name}"
                )

    def test_the_schema_names_every_value_and_known_owners(self):
        schema = json.loads((CHART / "values.schema.json").read_text())
        values = yaml.safe_load((CHART / "values.yaml").read_text())
        definitions = schema["definitions"]
        self.check_owners(definitions, schema, values, "")
        for name, field in definitions.items():
            if "properties" in field:
                self.check_owners(definitions, field, {}, name)

    def test_generated_values_name_the_command_that_fills_them(self):
        schema = json.loads((CHART / "values.schema.json").read_text())
        text = (CHART / "values.yaml").read_text()
        owners = {
            "install": "install",
            "release": "release",
            "frontMachine": "release with a listener",
            "command": "install",
        }

        check = _OwnerCheck(self, text.splitlines(), owners, schema)
        root = yaml.compose(text)
        check.sections(root)
        check.field(schema, root, "")

    def test_images_name_only_what_the_chart_reads(self):
        schema = json.loads((CHART / "values.schema.json").read_text())
        images = schema["properties"]["images"]["properties"]
        bake = json.loads((DEPLOY / "docker/bake.json").read_text())
        targets = bake["group"]["k3s"]["targets"]
        self.assertEqual(
            {
                name
                for name, field in images.items()
                if field.get("x-owner") == "release"
            },
            set(targets),
        )
        self.assertNotIn("x-owner", images["frontMachineListener"])
        workloads = yaml.safe_load((CHART / "workloads.yaml").read_text())
        read = {
            workload.get("imageKey", name)
            for name, workload in workloads.items()
            if "image" not in workload
        }
        self.assertEqual({*read, "frontMachineListener"}, set(images))
        # A stored digest that no container runs would mislead the operator.
        for name in ("antibot", "quota-redis"):
            with self.subTest(name=name):
                pin = f"images.{name}=example.test/a@sha256:{'a' * 64}"
                result = helm("--set-string", pin)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(name, result.stderr)

    def test_each_identity_is_required(self):
        # Helm drops a key that a values file sets to null.
        for name in ("uid", "bundle", "manifest", "embeddingManifest"):
            for value in ("", "null"):
                with self.subTest(name=name, value=value):
                    result = helm("--set", f"identity.{name}={value}")
                    self.assertNotEqual(0, result.returncode)
                    self.assertRegex(
                        result.stderr,
                        f"UID and GID must|required for identity.{name}",
                    )

    def test_the_site_cannot_run_as_the_reader_of_files(self):
        workloads = yaml.safe_load((CHART / "workloads.yaml").read_text())
        reader = workloads["resource-extractor"]["uid"]
        for name in ("uid", "gid"):
            with self.subTest(name=name):
                result = helm("--set", f"identity.{name}={reader}")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"can't be {reader}", result.stderr)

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
        # The public guide's unlabelled Pod gets no service exceptions.
        for policy in policies.values():
            if selects(policy["podSelector"], {}):
                self.assertFalse(policy.get("egress"))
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

    def test_only_site_pods_can_ask_cluster_dns(self):
        (dns,) = (
            obj["spec"]
            for obj in self.objects
            if obj["metadata"]["name"] == "shadow-dns"
        )
        self.assertEqual(dns["policyTypes"], ["Egress"])
        self.assertFalse(
            selects(
                dns["podSelector"],
                {"app.kubernetes.io/name": "unrelated"},
            )
        )
        for obj in self.objects:
            if obj["kind"] in {"Deployment", "StatefulSet"}:
                labels = obj["spec"]["template"]["metadata"]["labels"]
                self.assertEqual(
                    obj["metadata"]["name"] != "resource-extractor",
                    selects(dns["podSelector"], labels),
                )
        (rule,) = dns["egress"]
        self.assertEqual(
            rule["to"],
            [
                {
                    "namespaceSelector": {
                        "matchLabels": {
                            "kubernetes.io/metadata.name": "kube-system"
                        }
                    },
                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                }
            ],
        )
        self.assertEqual(
            rule["ports"],
            [{"port": 53, "protocol": p} for p in ("UDP", "TCP")],
        )

    def test_each_service_accepts_only_its_callers(self):
        services = {
            obj["metadata"]["name"]: obj["spec"]
            for obj in self.objects
            if obj["kind"] == "Service"
        }
        policies = {
            obj["metadata"]["name"]: obj["spec"]
            for obj in self.objects
            if obj["kind"] == "NetworkPolicy"
        }
        callers = {
            "public-edge": ("web-nginx", "quota-redis"),
            "web-nginx": ("web",),
            "web": ("conversation-api", "session-redis"),
            "conversation-api": (
                "scope-model",
                "answer-model",
                "reranker",
                "filtered-embedding",
                "opensearch-search",
            ),
        }
        for caller, targets in callers.items():
            outgoing = policies[f"{caller}-egress"]
            source = outgoing["podSelector"]
            self.assertEqual(outgoing["policyTypes"], ["Egress"])
            self.assertEqual(
                source["matchLabels"]["app.kubernetes.io/component"], caller
            )
            self.assertEqual(len(outgoing["egress"]), len(targets))
            for target in targets:
                incoming = policies[f"{caller}-to-{target}"]
                self.assertEqual(incoming["policyTypes"], ["Ingress"])
                service = services[target]
                peer = incoming["podSelector"]
                self.assertEqual(peer["matchLabels"], service["selector"])
                ports = [{"port": service["ports"][0]["port"]}]
                self.assertEqual(
                    incoming["ingress"],
                    [{"from": [{"podSelector": source}], "ports": ports}],
                )
                self.assertIn(
                    {"to": [{"podSelector": peer}], "ports": ports},
                    outgoing["egress"],
                )

    def test_the_reader_of_files_is_off_and_isolated(self):
        office = kubernetes_yaml.objects(SiteChartTests().render_office())
        for objects in (self.objects, list(office)):
            # No Service, so no other Pod finds it by a name.
            (reader,) = (
                item
                for item in objects
                if item["metadata"]["name"] == "resource-extractor"
            )
            self.assertEqual("Deployment", reader["kind"])
            self.assertEqual(0, reader["spec"]["replicas"])
            labels = reader["spec"]["template"]["metadata"]["labels"]
            # Without a rule that allows something, a policy allows nothing.
            self.assertEqual(
                [
                    (
                        "shadow-default-deny",
                        {
                            "podSelector": {},
                            "policyTypes": ["Ingress", "Egress"],
                        },
                    )
                ],
                [
                    (item["metadata"]["name"], item["spec"])
                    for item in objects
                    if item["kind"] == "NetworkPolicy"
                    and selects(item["spec"]["podSelector"], labels)
                ],
            )
            pod = reader["spec"]["template"]["spec"]
            assert_restricted(self, pod)
            self.assertFalse(pod["automountServiceAccountToken"])
            self.assertNotIn("serviceAccountName", pod)
            memory = {"medium": "Memory", "sizeLimit": "192Mi"}
            self.assertEqual(
                [{"name": "tmp-resource-extractor", "emptyDir": memory}],
                pod["volumes"],
            )
            (container,) = pod["containers"]
            # A file can't fill the node with processes.
            self.assertEqual(
                ["/usr/bin/prlimit", "--nproc=128"], container["command"][:2]
            )
            self.assertEqual(
                [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}],
                container["env"],
            )
            # The other Pods share the user of the nightly refresh.
            self.assertEqual(
                {"resource-extractor"},
                {
                    item["metadata"]["name"]
                    for item in objects
                    if item["kind"] in {"Deployment", "StatefulSet"}
                    and item["spec"]["template"]["spec"]["securityContext"][
                        "runAsUser"
                    ]
                    == pod["securityContext"]["runAsUser"]
                },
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
        from depositarai.operations.image_recipes import (
            ANUBIS_IMAGE,
            APISIX_IMAGE,
        )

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
                self.check_probes(role, container)
                self._assert_mounts(role, pod, container)

    def check_probes(self, role, container):
        startup = container["startupProbe"]
        ready = container["readinessProbe"]
        # A container that starts slowly gets more tries of the same check.
        self.assertGreater(
            startup["failureThreshold"], ready["failureThreshold"]
        )
        self.assertEqual(
            startup | {"failureThreshold": 0}, ready | {"failureThreshold": 0}
        )
        if role in {
            "web",
            "conversation-api",
            "reranker",
            "resource-extractor",
        }:
            self.assertEqual(ready["httpGet"]["path"], "/healthz")
            self.assertEqual(
                ready["httpGet"]["port"],
                container["ports"][0]["containerPort"],
            )
        elif role == "public-edge":
            self.assertEqual(
                ready["httpGet"],
                {
                    "path": "/_edge_healthz",
                    "port": 8080,
                    "httpHeaders": [
                        {
                            "name": "Host",
                            "value": ORIGIN.removeprefix("https://"),
                        }
                    ],
                },
            )
        elif role == "web-nginx":
            self.assertEqual(
                ready["exec"]["command"][-1], "http://127.0.0.1:8080/healthz"
            )
        elif role in {"answer-model", "filtered-embedding"}:
            self.assertEqual(ready["exec"]["command"], ["ollama", "list"])

    def test_the_website_starts_without_a_volume_for_the_download(self):
        result = helm("--set-string", "inputs.catalogDownload=")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("download", result.stdout)

    def test_pods_run_without_root_or_extra_privileges(self):
        office = kubernetes_yaml.objects(SiteChartTests().render_office())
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
            for item in kubernetes_yaml.objects(result.stdout)
            if item["kind"] in {"Deployment", "StatefulSet"}
            for container in item["spec"]["template"]["spec"]["containers"]
            if entry in container["env"]
        }
        self.assertEqual({"web", "conversation-api"}, reporting)
        self.assertNotEqual(
            0, helm("--set-string", "sourceRevision=main").returncode
        )

    def test_a_site_file_reaches_every_container_that_reads_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "site.json"
            # Helm must not read a brace in the file as a template.
            path.write_text('{"name": {"en": "{{ .Values.x }}"}}\n')
            given = path.read_text()
            readers = {"conversation-api", "reranker", "web"}
            for text in ("", given):
                setting = ("--set-file", f"site={path}") if text else ()
                result = helm(*setting)
                self.assertEqual(0, result.returncode, result.stderr)
                entry = {"name": "DEPOSITAR_SITE", "value": text}
                self.assertLessEqual(
                    readers,
                    {
                        container["name"]
                        for item in kubernetes_yaml.objects(result.stdout)
                        if item["kind"] in {"Deployment", "Job"}
                        for container in item["spec"]["template"]["spec"][
                            "containers"
                        ]
                        if entry in container.get("env", [])
                    },
                )

    def test_release_bindings_match_product_settings(self):
        pod, web = self.containers["web"]
        env = {item["name"]: item["value"] for item in web["env"]}
        origin = validate_origin(env["WEB_ORIGIN"])
        self.assertEqual("127.0.0.1", origin.hostname)
        self.assertEqual(ORIGIN, env["WEB_NATIVE_PUBLIC_ORIGIN"])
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

    def test_chart_refuses_unsafe_or_unprepared_inputs(self):
        for result, reason in (
            (helm(fixture=False, namespace="depositarai"), "prepared must be"),
            (helm("--set-string", "prepared=true"), "prepared must be"),
            (helm(namespace="default"), "a namespace of its own"),
        ):
            self.assertNotEqual(0, result.returncode)
            self.assertIn(reason, result.stderr)
        self.assertNotEqual(
            0, helm("--set-string", "prepared=false").returncode
        )
        for option in (
            "images.web=web:mutable",
            "inputs.entryCredentials=",
            "placement.nodeName=",
            "entry.origin=http://office.example.test",
        ):
            with self.subTest(option=option):
                self.assertNotEqual(0, helm("--set", option).returncode)

    def test_external_office_boundary(self):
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

    def test_log_drop_in_preserves_kubelet_arguments(self):
        block = commands_under(
            "open-to-visitors.md", "Limit the logs of the machine", block=2
        ).split("<<'YAML'\n", 1)[1]
        drop_in = yaml.safe_load(block.split("    YAML", 1)[0])
        host = yaml.safe_load(
            (DEPLOY / "k3s/host/k3s-config.yaml").read_text()
        )
        host["kubelet-arg"].append("seccomp-default=true")
        merged = deepcopy(host)
        # k3s replaces a setting unless the later key ends in '+'.
        for key, value in drop_in.items():
            if key.endswith("+"):
                merged[key[:-1]] += value
            else:
                merged[key] = value
        host["kubelet-arg"].extend(
            ["container-log-max-size=10Mi", "container-log-max-files=3"]
        )
        self.assertEqual(merged, host)

    def test_new_clusters_encrypt_secrets(self):
        host = yaml.safe_load(
            (DEPLOY / "k3s/host/k3s-config.yaml").read_text()
        )
        install = commands_under("install.md", "Install Kubernetes")
        self.assertIs(host.get("secrets-encryption"), True)
        self.assertIn("--secrets-encryption", shlex.split(install))

    def test_container_logs_have_size_and_file_limits(self):
        host = yaml.safe_load(
            (DEPLOY / "k3s/host/k3s-config.yaml").read_text()
        )
        self.assertLessEqual(
            {"container-log-max-size=10Mi", "container-log-max-files=3"},
            set(host["kubelet-arg"]),
        )
        expected = {
            "driver": "local",
            "options": {"max-size": "10m", "max-file": "3"},
        }
        office = json.loads((DEPLOY / "edge-tls/vm.compose.json").read_text())
        for service in office["services"].values():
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
            "scripts/depositarai.py shared-searches prune --root ",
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

    def test_archive_command_expires_only_aged_archives_in_site_namespace(
        self,
    ):
        service = (
            DEPLOY / "systemd/depositarai-k3s-expiry.service"
        ).read_text()
        self.check_archives(service, extended=False)

    def test_the_guide_extends_expiry_only_to_the_named_pods(self):
        page = ROOT / "docs/guide/operations/open-to-visitors.md"
        (metrics,) = [
            dedent(block.removeprefix("sh\n"))
            for block in page.read_text().split("```")[1::2]
            if "metrics_*" in block
        ]
        traefik = metrics.replace("metrics_*", "kube-system_traefik-*")
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(DEPLOY / "systemd/depositarai-k3s-expiry.service", tmp)
            script = 'sudo() { "$@"; }\nsystemctl() { :; }\n'
            script += metrics + traefik
            subprocess.run(
                ["bash", "-ec", script.replace("/etc/systemd/system", tmp)],
                check=True,
            )
            service = Path(tmp, "depositarai-k3s-expiry.service").read_text()
        self.check_archives(service, extended=True)

    def check_archives(self, service, *, extended):
        # Apply the namespace substitution from open-to-visitors.md.
        service = service.replace("/pods/depositarai_", "/pods/library_")
        (command,) = [
            line.removeprefix("ExecStart=")
            for line in service.splitlines()
            if line.startswith("ExecStart=")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for pod, remove in (
                ("library_api", True),
                ("depositarai_api", False),
                ("depositarai-shadow_api", False),
                ("metrics_prometheus", extended),
                ("depositarai-metrics_prometheus", False),
                ("depositarai-observability_alloy", False),
                ("kube-system_traefik-test", extended),
                ("kube-system_other", False),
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

    def test_raw_questions_reach_the_logs_of_both_programs(self):
        enabled = helm(
            "--set", "rawQuestionEvents=true,logCleanupConfirmed=true"
        )
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        raw = {
            container["name"]: container["env"]
            for obj in kubernetes_yaml.objects(enabled.stdout)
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
            self.assertEqual("", claim["spec"]["storageClassName"])
        self.assertEqual(
            {"public-edge", "public-entry", "antibot"},
            {c["name"] for c in self.pods["public-edge"]["containers"]},
        )
        self.assertEqual(
            {"opensearch-search"},
            {c["name"] for c in self.pods["opensearch-search"]["containers"]},
        )


def test_visitor_counters_resize_the_existing_claim():
    result = helm(
        "--set", "storage.folder=/example,storage.visitorCounters=768Mi"
    )
    assert result.returncode == 0, result.stderr
    specs = {
        (row["kind"], row["metadata"]["name"]): row["spec"]
        for row in kubernetes_yaml.objects(result.stdout)
        if row["kind"] in {"PersistentVolume", "StatefulSet"}
    }
    redis = specs["StatefulSet", "quota-redis"]
    [claim] = redis["volumeClaimTemplates"]
    assert claim["metadata"]["name"] == "data-quota"
    assert claim["spec"]["resources"]["requests"]["storage"] == "768Mi"
    (volume,) = (
        spec
        for (kind, _), spec in specs.items()
        if kind == "PersistentVolume"
        and spec["claimRef"]["name"] == "data-quota-quota-redis-0"
    )
    assert volume["capacity"]["storage"] == "768Mi"
    assert volume["local"]["path"] == "/example/quota"


class OnlyIndexChartTests(unittest.TestCase):
    """The first step of an installation, before there is a catalog."""

    def render(self, *options):
        # Nobody knows the catalog and its read-only user yet.
        return helm(
            "--set",
            "onlyIndex=true",
            "--set-string",
            "identity.bundle=,identity.manifest=,inputs.queryBinding=,"
            "inputs.queryCredentials=",
            *options,
        )

    def test_refresh_user_needs_no_notice_while_the_index_is_built(self):
        result = self.render(
            "--set-string", "refresh.user=fixture-refresh,inputs.notice="
        )
        self.assertEqual(0, result.returncode, result.stderr)
        [role] = [
            item
            for item in kubernetes_yaml.objects(result.stdout)
            if item["kind"] == "Role"
        ]
        expected = dict(REFRESH_RIGHTS["Role"])
        del expected["configmaps/test-notice"]
        self.assertEqual(expected, rights(role))

    def test_ollama_model_roots_use_writable_scratch(self):
        seen = set()
        rendered = helm()
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        for workload in kubernetes_yaml.objects(rendered.stdout):
            if workload["kind"] not in {"Deployment", "StatefulSet"}:
                continue
            pod = workload["spec"]["template"]["spec"]
            volumes = {volume["name"]: volume for volume in pod["volumes"]}
            for container in pod.get("initContainers", []) + pod["containers"]:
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
            {"scope-model", "answer-model", "filtered-embedding"}, seen
        )

    def test_embedding_starts_with_a_legacy_read_only_model_store(self):
        rendered = self.render()
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        (embedding,) = [
            doc
            for doc in kubernetes_yaml.objects(rendered.stdout)
            if doc["kind"] == "Deployment"
        ]
        (embed,) = embedding["spec"]["template"]["spec"]["containers"]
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

    def test_it_starts_only_the_index_and_the_embedding(self):
        result = self.render()
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
        self.assertEqual(
            {"filtered-embedding", "opensearch-search"},
            {
                item["metadata"]["name"]
                for item in objects
                if item["kind"] in {"Deployment", "StatefulSet"}
            },
        )
        self.assertFalse({"Job", "Role"} & {item["kind"] for item in objects})
        (index,) = (i for i in objects if i["kind"] == "StatefulSet")
        self.assertEqual(
            {"whenDeleted": "Retain", "whenScaled": "Retain"},
            index["spec"]["persistentVolumeClaimRetentionPolicy"],
        )

    def test_a_release_without_it_needs_the_catalog(self):
        for value in ("identity.bundle", "identity.manifest"):
            with self.subTest(value=value):
                result = helm("--set-string", f"{value}=")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(value, result.stderr)


def take_back(entries, changed):
    """Undo these variables, so that a test can compare all the rest."""
    for entry in [*entries]:
        if entry["name"] == "OLLAMA_NUM_PARALLEL":
            entry["value"] = "1"
        elif entry["name"] in changed:
            entries.remove(entry)


def test_entry_healthcheck_sends_the_public_host_and_port():
    result = helm("--set", "entry.origin=https://example.org:8443")
    assert result.returncode == 0, result.stderr
    (entry,) = (
        container
        for row in kubernetes_yaml.objects(result.stdout)
        if row["kind"] == "Deployment"
        for container in row["spec"]["template"]["spec"]["containers"]
        if container["name"] == "public-entry"
    )
    env = {field["name"]: field["value"] for field in entry["env"]}
    assert env["ENTRY_HEALTHCHECK_HOST"] == "example.org:8443"
    for probe in ("startupProbe", "readinessProbe"):
        command = entry[probe]["exec"]["command"][-1]
        assert '"$ENTRY_HEALTHCHECK_HOST"' in command


class SiteChartTests(unittest.TestCase):
    def render_office(self, *settings):
        result = helm(*LISTENER, *settings)
        self.assertEqual(0, result.returncode, result.stderr)
        return result.stdout

    def test_release_check_names_every_entry_certificate(self):
        required = certificate_check.references(
            kubernetes_yaml.objects(self.render_office())
        )
        self.assertEqual(
            {
                "server.crt",
                "vm-ca.crt",
                "office-hop-ca.pem",
                "office-origin-hop.pem",
            },
            required["office-tls"],
        )
        self.assertEqual(
            {
                "ca.pem",
                "public-edge.pem",
                "public-edge-hop.pem",
                "public-entry.pem",
                "office-hop-ca.pem",
            },
            required["test-entry-tls"],
        )
        self.assertEqual(
            {"ca.pem", "native-gateway.pem"}, required["test-gateway-tls"]
        )

    def test_serving_deployments_and_refresh_slots_have_time_to_drain(self):
        from depositarai.operations.deployment.refresh import candidate

        result = helm("--set-string", "refresh.slot=0123456789abcdef")
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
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
        active = {"slot": "first"}
        for slot in ("0123456789abcdef", "fedcba9876543210"):
            candidate.deploy(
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
        result = helm()
        self.assertEqual(result.returncode, 0, result.stderr)
        for value in ("WEB_TRACE_ROOT", "search-traces", "trace-notice"):
            self.assertNotIn(value, result.stdout)

    def test_web_mounts_live_notice_without_trace_storage(self):
        result = helm()
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = {
            (item["kind"], item["metadata"]["name"]): item
            for item in kubernetes_yaml.objects(result.stdout)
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

    def test_shared_records_need_their_deletion(self):
        result = helm("--set", "sharedSearches.enabled=true")
        self.assertNotEqual(0, result.returncode)
        self.assertIn(
            "requires sharedSearches.deletionTimerVerified", result.stderr
        )
        self.assertIn("hourly", result.stderr)

        self.assertIn("hourly", result.stderr)

    def test_trace_storage_and_secrets_are_private_to_web(self):
        result = helm(
            "--set",
            "sharedSearches.enabled=true,sharedSearches.deletionTimerVerified=true",
            "--set-string",
            "sharedSearches.hostPath=/example/trace,"
            "sharedSearches.directory=/recordings,"
            "sharedSearches.nodeHostname=storage-node",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = {
            (item["kind"], item["metadata"]["name"]): item
            for item in kubernetes_yaml.objects(result.stdout)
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
            [{"key": "trace-allowance-key", "path": "trace-allowance-key"}],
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
        result = helm(
            "--set",
            "countryCollector.namespace=obs,countryCollector.release=test,"
            "countryCollector.entrySettings=country-entry",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        objects = {
            item["metadata"]["name"]: item
            for item in kubernetes_yaml.objects(result.stdout)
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
            helm("--set", "countryCollector.namespace=obs").returncode,
            0,
        )

    def test_ai_concurrency_only_changes_expected_workload_environment(self):
        def render(capacity):
            result = helm(
                "--set",
                "refresh.slot=first",
                "--set-json",
                "aiConcurrency=" + json.dumps(capacity),
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return {
                (obj["kind"], obj["metadata"]["name"]): obj
                for obj in kubernetes_yaml.objects(result.stdout)
                if obj is not None
            }

        default = render({})
        two_runners = {"OLLAMA_NUM_PARALLEL": "2"}
        for capacity, expected in (
            (
                {"max_inflight_turns": 2},
                {"conversation-api": {"SEARCH_API_TURN_SLOTS": "2"}},
            ),
            (
                {
                    "max_inflight_turns": 2,
                    "answer_slots": 2,
                    "answer_ollama_parallel": 2,
                },
                {
                    "conversation-api": {
                        "SEARCH_API_TURN_SLOTS": "2",
                        "SEARCH_API_ANSWER_SLOTS": "2",
                    },
                    "answer-model": two_runners,
                },
            ),
            (
                {
                    "max_inflight_turns": 4,
                    "scope_slots": 2,
                    "answer_slots": 2,
                    "scope_ollama_parallel": 2,
                    "answer_ollama_parallel": 2,
                },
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
                    take_back(container["env"], env)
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
                result = helm("--set", f"aiConcurrency.{option}")
                self.assertNotEqual(0, result.returncode)
                self.assertRegex(result.stderr, r"aiConcurrency|slot count")

    def test_scope_startup_and_readiness_require_pinned_serving_model(self):
        result = helm()
        self.assertEqual(0, result.returncode, result.stderr)
        deployment = next(
            item
            for item in kubernetes_yaml.objects(result.stdout)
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
        result = helm("--set-string", "refresh.slot=0123456789abcdef")
        self.assertEqual(0, result.returncode, result.stderr)
        api = {
            item["kind"]: item["spec"]
            for item in kubernetes_yaml.objects(result.stdout)
            if item and item["metadata"]["name"] == "conversation-api"
        }
        key = "depositarai-catalog-slot"
        seed = api["Deployment"]
        self.assertEqual("first", seed["selector"]["matchLabels"][key])
        self.assertEqual("first", seed["template"]["metadata"]["labels"][key])
        self.assertEqual("0123456789abcdef", api["Service"]["selector"][key])

    def test_refresh_slot_release_only_changes_seed_replicas(self):
        def api_objects(slot):
            result = helm(
                "--set-string",
                f"refresh.slot={slot}",
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return {
                row["kind"]: row
                for row in kubernetes_yaml.objects(result.stdout)
                if row and row["metadata"]["name"] == "conversation-api"
            }

        slot = "0123456789012345"
        seed = api_objects("first")
        promoted = api_objects(slot)
        key = "depositarai-catalog-slot"
        self.assertEqual(slot, promoted["Service"]["spec"]["selector"][key])
        self.assertEqual(1, seed["Deployment"]["spec"].pop("replicas"))
        self.assertEqual(0, promoted["Deployment"]["spec"].pop("replicas"))
        self.assertEqual(seed["Deployment"], promoted["Deployment"])
        spec = promoted["Deployment"]["spec"]
        self.assertEqual("first", spec["selector"]["matchLabels"][key])
        [api] = spec["template"]["spec"]["containers"]
        self.assertEqual(
            {"cpu": "2", "memory": "2Gi"}, api["resources"]["requests"]
        )

    def test_private_inputs_are_copied_under_the_pod_identity(self):
        result = helm("--set", "identity.uid=12345,identity.gid=12346")
        self.assertEqual(0, result.returncode, result.stderr)
        pods = {
            item["metadata"]["name"]: item["spec"]["template"]["spec"]
            for item in kubernetes_yaml.objects(result.stdout)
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
        result = helm()
        self.assertEqual(0, result.returncode, result.stderr)
        (pod,) = (
            item["spec"]["template"]["spec"]
            for item in kubernetes_yaml.objects(result.stdout)
            if item["kind"] == "Deployment"
            and item["metadata"]["name"] == "conversation-api"
        )
        (init,) = pod["initContainers"]
        bundle = SimpleNamespace(
            bundle_id="b" * 64,
            manifest_sha256="c" * 64,
            embedding_identity=None,
        )
        index = catalog_index(bundle.bundle_id)
        binding = {
            "index": index,
            "username": scoped_query_user(index),
            "bundle_id": bundle.bundle_id,
            "manifest_sha256": bundle.manifest_sha256,
            "projection_schema": index_fields.VERSION,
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
        result = helm(
            "--set",
            "entry.proxy.precheck=true,entry.proxy.settings=office,entry.proxy.tls=office-tls",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        schema = validate(result.stdout)
        self.assertEqual(0, schema.returncode, schema.stdout + schema.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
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
        objects = list(kubernetes_yaml.objects(rendered))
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
        for probe in ("startupProbe", "readinessProbe"):
            self.assertEqual(
                origin[probe]["tcpSocket"], {"port": listener["containerPort"]}
            )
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

    def test_every_service_stays_inside_the_cluster(self):
        for row in kubernetes_yaml.objects(self.render_office()):
            if row["kind"] == "Service":
                with self.subTest(service=row["metadata"]["name"]):
                    self.assertEqual(
                        "ClusterIP", row["spec"].get("type", "ClusterIP")
                    )

    def test_office_edge_service_pins_origin_connections(self):
        (service,) = (
            row["spec"]
            for row in kubernetes_yaml.objects(self.render_office())
            if row["kind"] == "Service"
            and row["metadata"]["name"] == "public-edge"
        )
        self.assertEqual("ClientIP", service["sessionAffinity"])
        self.assertEqual(
            {"clientIP": {"timeoutSeconds": release.HELM_WAIT_SECONDS}},
            service["sessionAffinityConfig"],
        )

    def test_office_service_only_admits_the_origin(self):
        objects = {
            (row["kind"], row["metadata"]["name"]): row["spec"]
            for row in kubernetes_yaml.objects(self.render_office())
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

    def test_browser_checks_and_counters_share_nothing(self):
        containers = {
            container["name"]: {
                (mount["name"], mount.get("subPath"))
                for mount in container["volumeMounts"]
            }
            for row in release.release_workloads(
                self.render_office(), NAMESPACE
            )
            if row["kind"] in {"Deployment", "StatefulSet"}
            for container in row["spec"]["template"]["spec"]["containers"]
        }
        self.assertIn(
            ("entry-settings", "antibot-policy.yaml"), containers["antibot"]
        )
        self.assertFalse(containers["antibot"] & containers["quota-redis"])
        # The gateway is the only user of the counters.
        self.assertEqual(
            ["default", "gateway"],
            re.findall(r"user (\w+) (?:on|off)", redis_disk.START),
        )

    def test_office_and_edge_input_checksums_roll_only_the_consumer(self):
        def deployments(manifest):
            return release._deployments(
                release.release_workloads(manifest, NAMESPACE)
            )

        settings = (
            "--set",
            "countryCollector.namespace=fixture,countryCollector.release=fixture,"
            "countryCollector.entrySettings=fixture-country-entry",
        )
        base = deployments(self.render_office(*settings))
        runner = release.Release("fixture", NAMESPACE, "")
        versions = {}
        original = deepcopy(base)
        metadata_output = (
            'jsonpath={.metadata.uid}{" "}{.metadata.resourceVersion}'
            '{" "}{.immutable}'
        )
        with patch.object(
            runner,
            "kube",
            side_effect=lambda _action, kind, name, *_args, **_kwargs: (
                f"{kind}-{name} {versions.get((kind, name), 1)}".encode()
            ),
        ) as kube:
            options = runner.pin_input_checksums(original)
            references = {
                (args[1], args[2]) for args, _ in kube.call_args_list
            }
            self.assertIn(("configmap", "fixture-country-entry"), references)
            self.assertEqual(
                original, deployments(self.render_office(*settings, *options))
            )
            unchanged = deepcopy(base)
            self.assertEqual(options, runner.pin_input_checksums(unchanged))
            self.assertEqual(original, unchanged)
            switch = ("configmap", "test-entry-mode")
            self.assertIn(switch, references)
            versions[switch] = ""
            with self.assertRaisesRegex(
                release.ReleaseError, "missing mounted input identity"
            ):
                runner.pin_input_checksums(deepcopy(base))
            versions.clear()
            for reference in references:
                with self.subTest(reference=reference):
                    changed = deepcopy(base)
                    versions[reference] = 2
                    runner.pin_input_checksums(changed)
                    versions.clear()
                    changed_names = {
                        name
                        for name in changed
                        if changed[name] != original[name]
                    }
                    consumer = {
                        "office": {"office-origin"},
                        "office-tls": {"office-origin"},
                        "test-entry-mode": set(),
                    }.get(reference[1], {"public-edge"})
                    self.assertEqual(consumer, changed_names)
            secret_outputs = {
                args[3:]
                for args, _ in kube.call_args_list
                if args[:2] == ("get", "secret")
            }
            self.assertEqual({("-o", metadata_output)}, secret_outputs)

    def test_edge_affinity_update_needs_no_extra_rollout_capacity(self):
        rows = release.release_workloads(self.render_office(), NAMESPACE)
        desired = release._deployments(rows)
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
            release.Release.plan(runner, desired)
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
        old = release._deployments(
            release.release_workloads(incumbent, NAMESPACE)
        )
        new = release._deployments(
            release.release_workloads(refreshed, NAMESPACE)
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
        new = release._deployments(
            release.release_workloads(rendered, NAMESPACE)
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
                        release.Release.plan(runner, new)
                    else:
                        with self.assertRaisesRegex(
                            ValueError, "scheduler capacity"
                        ):
                            release.Release.plan(runner, new)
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

    def test_the_listener_refuses_what_would_open_it_wrongly(self):
        for setting, message in (
            ("precheck=true", "precheck and enabled can't both be true"),
            ("bindAddress=0.0.0.0", "entry.proxy.bindAddress"),
            ("frontMachineCIDR=192.0.2.0/24", "entry.proxy.frontMachineCIDR"),
        ):
            with self.subTest(setting=setting):
                result = helm(*LISTENER, "--set", f"entry.proxy.{setting}")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(message, result.stderr)
                if setting.startswith("frontMachineCIDR"):
                    self.assertIn("with /32", result.stderr)


def test_first_catalog_selector_survives_promotion():
    for first in ("first", "seed"):
        for slot in (first, "0123456789abcdef"):
            options = ["--set-string", f"refresh.slot={slot}"]
            if first == "seed":
                options.extend(["--set-string", "refresh.firstSlot=seed"])
            result = helm(*options)
            assert result.returncode == 0, result.stderr
            api = {
                row["kind"]: row["spec"]
                for row in kubernetes_yaml.objects(result.stdout)
                if row["metadata"]["name"] == "conversation-api"
            }
            key = "depositarai-catalog-slot"
            assert api["Service"]["selector"][key] == slot
            selector = api["Deployment"]["selector"]["matchLabels"]
            assert selector[key] == first
            assert api["Deployment"]["replicas"] == int(slot == first)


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
        policy, binding = kubernetes_yaml.objects(manifest.read_text())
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
        policy, _ = kubernetes_yaml.objects(manifest.read_text())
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
