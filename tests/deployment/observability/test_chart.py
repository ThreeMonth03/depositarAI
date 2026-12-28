"""Check the chart, runtime input contracts and filesystem policy offline."""

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import get_args
from unittest.mock import patch

import pytest
import yaml

from depositarai.api.conversation.planning import PlannerRetry
from depositarai.http_server.app_events import OverviewOutcome
from depositarai.operations.shared import kubernetes_yaml
from depositarai.operations.shared.paths import repository_root
from tests.support.handbook import commands_under

from .mounts import mounted_files, workload

ROOT = repository_root()
CHART = ROOT / "deploy/charts/observability"
METRICS_VALUES = ROOT / "deploy/k3s/values-metrics.yaml"
PRODUCT_VALUES = ROOT / "deploy/k3s/values-observability.yaml"
POLICY = {"metrics": 395, "qa": 365, "access": 180}
FIXTURE_VALUES = Path(__file__).with_name("values.yaml")
API_SERVER = yaml.safe_load(FIXTURE_VALUES.read_text())["apiServer"]
API_ADDRESS = API_SERVER["address"]
API_PORT = API_SERVER["port"]
COMPONENT = "app.kubernetes.io/component"
KUBE_VERSION = "1.34.0"
HELM = shutil.which("helm")
KUBECONFORM = shutil.which("kubeconform")
spec = importlib.util.spec_from_file_location(
    "observability_disk", CHART / "files/disk.py"
)
disk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(disk)


def command(*argv, **kwargs):
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=45, **kwargs
    )


def render(
    *options,
    kube_version=KUBE_VERSION,
    namespace="depositarai-shadow",
    release="fixture",
):
    return command(
        HELM,
        "template",
        release,
        str(CHART),
        "--kube-version",
        kube_version,
        "--namespace",
        namespace,
        "--values",
        str(FIXTURE_VALUES),
        *options,
    )


def chart_files(items):
    """Return the files that the containers of the chart mount."""
    (files,) = (
        item["data"]
        for item in items
        if item["kind"] == "ConfigMap"
        and item["metadata"]["name"] == "fixture-obs-config"
    )
    return files


def runtime_config(test, items, pod, container, flag, *remaining_args):
    args = container["args"]
    test.assertTrue(args[0].startswith(flag + "="), args)
    # Pinned image entrypoints apply CLI flags after reading YAML. Allow only
    # the arguments whose effect the retention check accounts for.
    test.assertEqual(args[1:], list(remaining_args), "unexpected runtime args")
    for field in ("command", "env", "envFrom"):
        test.assertFalse(container.get(field), field)
    path = PurePosixPath(args[0].partition("=")[2])
    test.assertTrue(path.is_absolute(), args)
    return yaml.safe_load(mounted_files(items, pod, container)[path])


def assert_prometheus_retention(test, items, size):
    pod, container = workload(items, "metrics")
    config = runtime_config(
        test,
        items,
        pod,
        container,
        "--config.file",
        "--storage.tsdb.path=/data",
    )
    test.assertEqual(
        config["storage"]["tsdb"]["retention"],
        {"time": f"{POLICY['metrics']}d", "size": size},
    )


def assert_grafana_retention(test, items, annotation_age="7d"):
    _, grafana = workload(items, "grafana")
    for field in ("command", "args", "envFrom"):
        test.assertFalse(grafana.get(field), field)
    env = {item["name"]: item.get("value") for item in grafana["env"]}
    for name in (
        "GF_SNAPSHOTS_ENABLED",
        "GF_SNAPSHOTS_EXTERNAL_ENABLED",
        "GF_QUERY_HISTORY_ENABLED",
    ):
        test.assertEqual(env[name], "false")
    for name in (
        "GF_ANNOTATIONS_DASHBOARD_MAX_AGE",
        "GF_ANNOTATIONS_API_MAX_AGE",
        "GF_UNIFIED_ALERTING_STATE_HISTORY_ANNOTATIONS_MAX_AGE",
    ):
        test.assertEqual(env[name], annotation_age)
    test.assertEqual(
        env["GF_UNIFIED_ALERTING_NOTIFICATION_LOG_RETENTION"], "5d"
    )


def assert_restricted(test, pod):
    security = pod["securityContext"]
    test.assertTrue(security["runAsNonRoot"])
    test.assertGreater(security["runAsUser"], 0)
    test.assertEqual(security["seccompProfile"], {"type": "RuntimeDefault"})
    for container in pod.get("initContainers", []) + pod["containers"]:
        test.assertEqual(
            container["securityContext"],
            {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
        )


def assert_egress(test, items, expected):
    policies = {
        item["metadata"]["name"].removeprefix("fixture-obs-"): item["spec"]
        for item in items
        if item["kind"] == "NetworkPolicy"
        and (
            "Egress" in item["spec"].get("policyTypes", [])
            or "egress" in item["spec"]
        )
    }
    test.assertEqual(
        policies.pop("default-deny-egress"),
        {
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [],
            "egress": [],
        },
    )
    test.assertEqual(policies.keys(), expected.keys())
    for item in items:
        if item["kind"] in {"Deployment", "StatefulSet"}:
            role = item["metadata"]["name"].removeprefix("fixture-obs-")
            labels = item["spec"]["template"]["metadata"]["labels"]
            test.assertTrue(
                observer_selector(role)["matchLabels"].items()
                <= labels.items()
            )
    for name, (sources, rules) in expected.items():
        with test.subTest(policy=name):
            test.assertEqual(
                policies[name],
                {
                    "podSelector": observer_selector(*sources),
                    "policyTypes": ["Egress"],
                    "egress": rules,
                },
            )


def observer_selector(*components):
    labels = {
        "app.kubernetes.io/name": "depositarai-observability",
        "app.kubernetes.io/instance": "fixture",
    }
    if len(components) == 1:
        return {"matchLabels": labels | {COMPONENT: components[0]}}
    return {
        "matchLabels": labels,
        "matchExpressions": [
            {"key": COMPONENT, "operator": "In", "values": list(components)}
        ],
    }


def local_egress(port, *components):
    return {
        "to": [{"podSelector": observer_selector(*components)}],
        "ports": [{"port": port, "protocol": "TCP"}],
    }


DNS_EGRESS = {
    "to": [
        {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
            },
            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
        }
    ],
    "ports": [
        {"port": 53, "protocol": protocol} for protocol in ("UDP", "TCP")
    ],
}


def assert_loki_tenant_policy(test, items, pod, container, runtime_file, days):
    test.assertEqual(runtime_file, "/data/runtime/overrides.yaml")
    (init,) = (c for c in pod["initContainers"] if c["name"] == "verify-input")
    (watch,) = (
        c for c in pod["containers"] if c["name"] == "retention-pressure"
    )
    data_mount = {"name": "data", "mountPath": "/data"}
    for worker in (container, init, watch):
        test.assertIn(data_mount, worker["volumeMounts"])
    for worker, action in ((init, "init"), (watch, "watch")):
        test.assertEqual(
            worker["command"], ["python3", "-B", "/etc/obs/disk.py"]
        )
        test.assertFalse(worker.get("env"))
        test.assertFalse(worker.get("envFrom"))
        program = PurePosixPath(worker["command"][-1])
        source = mounted_files(items, pod, worker)[program]
        test.assertEqual(
            source.strip(), (CHART / "files/disk.py").read_text().strip()
        )
        test.assertEqual(
            worker["args"], [action, "/data", init["args"][2], str(days)]
        )
    with tempfile.TemporaryDirectory() as directory:
        file = Path(directory, "runtime/overrides.yaml")
        argv = ["disk.py", "init", directory, *init["args"][2:]]
        with patch.object(disk, "usage"), patch.object(disk.sys, "argv", argv):
            disk.main()
        assert_tenant_period(test, file, days * 24)

        argv = ["disk.py", "watch", directory, *watch["args"][2:]]
        with (
            patch.object(disk, "usage", return_value=0.75),
            patch.object(disk.sys, "argv", argv),
            patch.object(disk.time, "sleep", side_effect=InterruptedError),
            test.assertRaises(InterruptedError),
        ):
            disk.main()
        assert_tenant_period(test, file, days * 12)


def assert_tenant_period(test, file, hours):
    tenants = yaml.safe_load(file.read_text())["overrides"]
    test.assertEqual(set(tenants), {"fake"})
    test.assertEqual(tenants["fake"]["retention_period"], f"{hours}h")
    test.assertFalse(
        tenants["fake"].get("retention_stream"), "tenant stream retention"
    )


def assert_loki_retention(test, items, layer):
    pod, container = workload(items, layer)
    config = runtime_config(test, items, pod, container, "-config.file")
    test.assertIs(config["auth_enabled"], False)
    test.assertIs(config["compactor"]["retention_enabled"], True)
    test.assertGreater(config["compactor"]["retention_delete_worker_count"], 0)
    limits = config["limits_config"]
    hours = f"{POLICY[layer] * 24}h"
    test.assertEqual(limits["retention_period"], hours)
    test.assertEqual(limits["max_query_lookback"], hours)
    test.assertIs(limits["reject_old_samples"], True)
    test.assertGreater(limits["ingestion_rate_mb"], 0)
    # Stream rules can take precedence over the checked default periods.
    test.assertFalse(limits.get("retention_stream"), "global stream retention")
    assert_loki_tenant_policy(
        test,
        items,
        pod,
        container,
        config["runtime_config"]["file"],
        POLICY[layer],
    )


@unittest.skipUnless(HELM, "offline Helm required")
def test_log_collection_follows_both_product_names():
    result = render()
    assert result.returncode == 0, result.stderr
    config = chart_files(kubernetes_yaml.objects(result.stdout))
    assert (
        "app.kubernetes.io/name in (depositarai,depositarai-shadow)"
        in (config["config.alloy"])
    )


def test_monitoring_requires_an_explicit_site_namespace():
    result = render("--set-string", "productNamespace=")
    assert result.returncode != 0
    assert "productNamespace" in result.stderr
    result = render("--set-string", "productNamespace=depositarai-shadow")
    assert result.returncode == 0, result.stderr
    [records] = [
        row
        for row in kubernetes_yaml.objects(result.stdout)
        if row["metadata"]["name"] == "monitoring-records"
    ]
    assert records["metadata"]["namespace"] == "depositarai-shadow"


class ReleaseNameTests(unittest.TestCase):
    def test_instance_labels_keep_the_release_name_as_text(self):
        for name in ("on", "2027"):
            with self.subTest(name=name):
                result = render(release=name)
                self.assertEqual(result.returncode, 0, result.stderr)
                for item in kubernetes_yaml.objects(result.stdout):
                    if item["kind"] == "Service":
                        selector = item["spec"]["selector"]
                        self.assertEqual(
                            selector["app.kubernetes.io/instance"], name
                        )


class PolicyTests(unittest.TestCase):
    def test_documents_name_the_periods_of_the_chart(self):
        chart_doc = (CHART / "README.md").read_text()
        guide = ROOT / "docs/guide/operations/visitor-data.md"
        for period, layer in (
            ("13 months", "metrics"),
            ("1 year", "qa"),
            ("6 months", "access"),
        ):
            text = f"{period} ({POLICY[layer]} days)"
            self.assertIn(text, chart_doc)
            self.assertIn(text, guide.read_text())


@unittest.skipUnless(HELM and KUBECONFORM, "offline Helm tools required")
class ChartTests(unittest.TestCase):
    ALL_ALERTS = (
        "--set",
        "productHealth.secretNames={fixture-tls},scrapeSearchApi=true,"
        "scrapeK3sCertificates=true,grafana.provisionAbuseAlerts=true,"
        "grafana.healthchecks.secret=fixture-key",
    )

    def test_external_rules_share_the_mount_with_the_log_alarm(self):
        result = render("--set", "grafana.alertRulesConfigMap=external")
        self.assertEqual(result.returncode, 0, result.stderr)
        items = list(kubernetes_yaml.objects(result.stdout))
        pod, grafana = workload(items, "grafana")
        folder = "/etc/grafana/provisioning/alerting"
        (mount,) = [
            m
            for m in grafana["volumeMounts"]
            if m["mountPath"].startswith(folder)
        ]
        self.assertEqual(mount["mountPath"], folder)
        alerts = next(v for v in pod["volumes"] if v["name"] == mount["name"])
        external, bundled = alerts["projected"]["sources"]
        self.assertEqual(external["configMap"]["name"], "external")
        config = bundled["configMap"]
        self.assertEqual(config["name"], "fixture-obs-config")
        self.assertEqual(
            config["items"][0]["key"], "log-collection-alerts.yaml"
        )

    def test_stable_group_policy_covers_all_monitoring_pods(self):
        for version in ("1.35.0", "v1.36.7+k3s1"):
            result = render(
                "--set",
                "productNamespace=fixture-product,"
                "productHealth.secretNames={fixture-tls}",
                namespace="fixture-observability",
                kube_version=version,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for item in kubernetes_yaml.objects(result.stdout):
                if item["kind"] in {"Deployment", "StatefulSet"}:
                    pod = item["spec"]["template"]["spec"]
                    self.assertEqual(
                        pod["securityContext"]["supplementalGroupsPolicy"],
                        "Strict",
                    )

    def test_full_egress_is_limited_to_required_destinations(self):
        api_address, api_port = "203.0.113.10", 6443
        result = render(
            "--set",
            "productNamespace=fixture-product,scrapeSearchApi=true",
            "--set",
            f"apiServer.address={api_address},apiServer.port={api_port}",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        assert_egress(
            self,
            list(kubernetes_yaml.objects(result.stdout)),
            {
                "dns-egress": (("grafana", "metrics", "alloy"), [DNS_EGRESS]),
                "grafana-egress": (
                    ("grafana",),
                    [local_egress(9090, "metrics")],
                ),
                "loki-egress": (
                    ("alloy", "grafana", "metrics"),
                    [local_egress(3100, "qa", "access")],
                ),
                "alloy-api-egress": (
                    ("alloy",),
                    [
                        {
                            "to": [{"ipBlock": {"cidr": f"{api_address}/32"}}],
                            "ports": [{"port": api_port, "protocol": "TCP"}],
                        }
                    ],
                ),
                "metrics-egress": (
                    ("metrics",),
                    [local_egress(12345, "alloy"), self.conversation_egress()],
                ),
            },
        )

    def test_product_health_has_named_reads_and_only_required_egress(self):
        result = render(
            "--set",
            "productNamespace=fixture-product,"
            "productHealth.secretNames={fixture-catalog,fixture-tls},"
            "productHealth.edgeTargets[0].name=fixture-entry,"
            "productHealth.edgeTargets[0].address=192.0.2.10,"
            "productHealth.edgeTargets[0].port=443,"
            "productHealth.edgeTargets[0].serverName=depositarai.test",
            namespace="fixture-observability",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        items = list(kubernetes_yaml.objects(result.stdout))
        self.assert_product_health_identity(items)
        self.assert_product_health_egress(items)
        schema = CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"
        result = command(
            KUBECONFORM,
            "-strict",
            "-schema-location",
            str(schema),
            input=result.stdout,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_product_health_identity(self, items):
        name = "fixture-obs-product-health"
        reader = {
            item["kind"]: item
            for item in items
            if item["metadata"]["name"] == name
        }
        self.assertEqual(
            reader["Role"]["metadata"]["namespace"], "fixture-product"
        )
        self.assertEqual(
            reader["Role"]["rules"],
            [
                {
                    "apiGroups": [""],
                    "resources": ["secrets"],
                    "resourceNames": ["fixture-catalog", "fixture-tls"],
                    "verbs": ["get"],
                },
                {
                    "apiGroups": ["apps"],
                    "resources": ["statefulsets"],
                    "resourceNames": ["opensearch-search"],
                    "verbs": ["get"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["services"],
                    "resourceNames": ["conversation-api"],
                    "verbs": ["get"],
                },
                {
                    "apiGroups": ["apps"],
                    "resources": ["deployments"],
                    "verbs": ["list"],
                },
            ],
        )
        binding = reader["RoleBinding"]
        self.assertEqual(binding["metadata"]["namespace"], "fixture-product")
        self.assertEqual(binding["roleRef"]["name"], name)
        self.assertEqual(
            binding["subjects"],
            [
                {
                    "kind": "ServiceAccount",
                    "name": name,
                    "namespace": "fixture-observability",
                }
            ],
        )
        pod = reader["Deployment"]["spec"]["template"]["spec"]
        assert_restricted(self, pod)
        self.assertEqual(pod["serviceAccountName"], name)
        self.assertFalse(pod["automountServiceAccountToken"])
        (container,) = pod["containers"]
        self.assertEqual(
            container["readinessProbe"]["httpGet"],
            {"path": "/metrics", "port": "metrics"},
        )
        (identity,) = (v for v in pod["volumes"] if v["name"] == "identity")
        token, ca = identity["projected"]["sources"]
        self.assertEqual(
            token["serviceAccountToken"],
            {"path": "token", "expirationSeconds": 3600},
        )
        self.assertEqual(
            ca["configMap"]["items"], [{"key": "ca.crt", "path": "ca.crt"}]
        )
        self.assertEqual(
            {m["name"] for m in container["volumeMounts"] if m["readOnly"]},
            {"config", "identity"},
        )
        self.assertFalse(
            workload(items, "metrics")[0]["automountServiceAccountToken"]
        )
        self.assertFalse(
            workload(items, "grafana")[0]["automountServiceAccountToken"]
        )

    def assert_product_health_egress(self, items):
        def host(address, port):
            return {
                "to": [{"ipBlock": {"cidr": f"{address}/32"}}],
                "ports": [{"port": port, "protocol": "TCP"}],
            }

        assert_egress(
            self,
            items,
            {
                "dns-egress": (("grafana", "metrics", "alloy"), [DNS_EGRESS]),
                "grafana-egress": (
                    ("grafana",),
                    [local_egress(9090, "metrics")],
                ),
                "loki-egress": (
                    ("alloy", "grafana", "metrics"),
                    [local_egress(3100, "qa", "access")],
                ),
                "alloy-api-egress": (
                    ("alloy",),
                    [host(API_ADDRESS, API_PORT)],
                ),
                "product-health-egress": (
                    ("product-health",),
                    [host(API_ADDRESS, API_PORT), host("192.0.2.10", 443)],
                ),
                "metrics-egress": (
                    ("metrics",),
                    [
                        local_egress(12345, "alloy"),
                        local_egress(9809, "product-health"),
                    ],
                ),
            },
        )

    def test_product_health_rejects_broad_or_incomplete_inventory(self):
        cases = (
            ("productHealth.secretNames={fixture-tls}", "productNamespace"),
            ("productHealth.secretNames={fixture-tls,fixture-tls}", "unique"),
            ("productHealth.secretNames={*}", "unique"),
            ("productHealth.edgeTargets[0].name=fixture", "Secret inventory"),
            (
                "productHealth.secretNames={fixture-tls},"
                "productHealth.edgeTargets[0].name=fixture,"
                "productHealth.edgeTargets[0].address=0.0.0.0/0",
                "unicast IPv4",
            ),
        )
        for value, message in cases:
            with self.subTest(value=value):
                opts = (
                    ["--set-string", "productNamespace="]
                    if message == "productNamespace"
                    else [
                        "--set",
                        "productNamespace=fixture-product",
                    ]
                )
                result = render(*opts, "--set", value)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(message, result.stderr)

    def conversation_egress(self):
        return {
            "to": [
                {
                    "namespaceSelector": {
                        "matchLabels": {
                            "kubernetes.io/metadata.name": "fixture-product"
                        }
                    },
                    "podSelector": {
                        "matchLabels": {
                            COMPONENT: "conversation-api",
                        },
                        "matchExpressions": [
                            {
                                "key": "app.kubernetes.io/name",
                                "operator": "In",
                                "values": [
                                    "depositarai",
                                    "depositarai-shadow",
                                ],
                            }
                        ],
                    },
                }
            ],
            "ports": [{"port": 8000, "protocol": "TCP"}],
        }

    def test_alloy_egress_rejects_invalid_api_backend(self):
        for value in (
            "apiServer.address=",
            "apiServer.address=203.0.113.10/32",
            "apiServer.address=10.123.45.999",
            "apiServer.address=0.0.0.0",
            "apiServer.address=0.1.2.3",
            "apiServer.address=127.0.0.1",
            "apiServer.address=169.254.1.1",
            "apiServer.address=224.0.0.0",
            "apiServer.address=240.0.0.0",
            "apiServer.address=255.255.255.255",
            "apiServer.port=0",
            "apiServer.port=65536",
        ):
            with self.subTest(value=value):
                result = render("--set", value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(value.partition("=")[0], result.stderr)

    def test_grafana_keeps_external_tasks_disabled(self):
        _, grafana = workload(self.items, "grafana")
        env = {item["name"]: item.get("value") for item in grafana["env"]}
        for setting in (
            "GF_ANALYTICS_REPORTING_ENABLED",
            "GF_ANALYTICS_CHECK_FOR_UPDATES",
            "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES",
            "GF_PLUGINS_PLUGIN_ADMIN_ENABLED",
            "GF_NEWS_NEWS_FEED_ENABLED",
        ):
            self.assertEqual(env[setting], "false", setting)
        for setting in (
            "GF_PLUGINS_PREINSTALL_DISABLED",
            "GF_PLUGINS_PUBLIC_KEY_RETRIEVAL_DISABLED",
            "GF_SECURITY_DISABLE_GRAVATAR",
        ):
            self.assertEqual(env[setting], "true", setting)

    def test_visibility_alert_scrapes_the_routed_service(self):
        result = render(
            "--set",
            "productNamespace=fixture-product,scrapeSearchApi=true",
            namespace="fixture-observability",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        items = list(kubernetes_yaml.objects(result.stdout))
        data = chart_files(items)
        job = next(
            job
            for job in yaml.safe_load(data["prometheus.yaml"])[
                "scrape_configs"
            ]
            if job["job_name"] == "conversation-eligibility"
        )
        self.assertEqual(
            [{"targets": ["conversation-api.fixture-product.svc:8000"]}],
            job["static_configs"],
        )
        rule = yaml.safe_load(data["eligibility-alert.yaml"])["groups"][0][
            "rules"
        ][0]
        self.assertEqual("Alerting", rule["noDataState"])
        self.assertEqual(
            "observability-metrics", rule["data"][0]["datasourceUid"]
        )
        self.assertEqual(
            [10800],
            rule["data"][1]["model"]["conditions"][0]["evaluator"]["params"],
        )
        _, grafana = workload(items, "grafana")
        self.assertIn(
            "eligibility-alert.yaml",
            {item.get("subPath") for item in grafana["volumeMounts"]},
        )
        name = "model-alerts.yaml"
        self.assertIn(
            name, [m.get("subPath") for m in grafana["volumeMounts"]]
        )
        group = yaml.safe_load(data[name])["groups"][0]
        rules = {r["uid"]: r for r in group["rules"]}
        self.assertEqual(rules["depositar-model-off-gpu"]["noDataState"], "OK")
        self.assertEqual(rules["depositar-model-stalled"]["noDataState"], "OK")
        expr = rules["depositar-model-off-gpu"]["data"][0]["model"]["expr"]
        self.assertIn("unless depositar_model_off_gpu", expr)

    def test_model_alarm_keeps_the_sample_before_the_first_failure(self):
        result = render("--set", "scrapeSearchApi=true")
        data = chart_files(list(kubernetes_yaml.objects(result.stdout)))
        config = yaml.safe_load(data["prometheus.yaml"])
        interval = int(config["global"]["scrape_interval"].removesuffix("s"))
        group = yaml.safe_load(data["model-alerts.yaml"])["groups"][0]
        expr = group["rules"][0]["data"][0]["model"]["expr"]
        for counter in ("failed", "unconfirmed"):
            name = f"depositar_model_{counter}_total"
            match = re.search(rf"min_over_time\({name}\[(\d+)([ms])\]\)", expr)
            assert match
            window = int(match[1]) * (60 if match[2] == "m" else 1)
            # Samples at 15 and 300 already include failures at 10 and 290.
            times = range(0, 301, interval)
            samples = [
                int(t >= 10) + int(t >= 290) for t in times if t > 300 - window
            ]
            self.assertEqual(samples[-1] - min(samples), 2)
            self.assertEqual(window, 300 + interval)
            # A reset followed by one failure must not raise the alarm.
            reset = [5, 0, 1]
            self.assertEqual(reset[-1] - min(reset), 1)

    @unittest.skipUnless(shutil.which("promtool"), "local promtool required")
    def test_model_alarms(self):
        result = render("--set", "scrapeSearchApi=true")
        data = chart_files(list(kubernetes_yaml.objects(result.stdout)))
        group = yaml.safe_load(data["model-alerts.yaml"])["groups"][0]
        series = {
            "answer": {
                "call_elapsed_seconds": "0 20 21 0x23",
                "limit_seconds": "0 5 5 0x23",
                "unconfirmed_total": "0 0 0 1 1 1x20",
                "failed_total": "0 0 0 0 1 1x20",
                "off_gpu": "0 1 0 1 1 0x20",
            },
            # The last healthy sample is still in the window when the
            # next scrape expects a GPU sample but doesn't have one.
            "missing": {
                "gpu_expected": "1x24",
                "off_gpu": "0 stale 0x22",
            },
            # An earlier release of the API, and an API that started again.
            "scope": {
                "age_seconds": "0 20 0x22",
                "unconfirmed_total": "0 1 2 2x22",
            },
            "rerank": {
                "call_elapsed_seconds": "0x24",
                "unconfirmed_total": "0x24",
                "failed_total": "5 0 1 1x22",
            },
        }
        for role in ("scope", "rerank"):
            series[role]["limit_seconds"] = "0x24"
        checks = []
        for rule in group["rules"]:
            firing = {
                "depositar-model-stalled": {
                    "answer": [2, *range(4, 23)],
                    "scope": range(1, 21),
                    "rerank": [],
                },
                "depositar-model-off-gpu": {"answer": [4], "missing": [1]},
            }[rule["uid"]]
            checks.extend(
                {
                    "expr": rule["data"][0]["model"]["expr"],
                    "eval_time": f"{15 * i}s",
                    "exp_samples": [
                        {
                            "labels": (
                                '{__name__="depositar_model_gpu_expected",'
                                'role="missing"}'
                                if role == "missing" and i == 1
                                else f'{{role="{role}"}}'
                            ),
                            "value": int(i in on),
                        }
                        for role, on in firing.items()
                    ],
                }
                for i in range(25)
            )
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "rules.yaml"
        fixture = {
            "interval": "15s",
            "input_series": [
                {
                    "series": f'depositar_model_{key}{{role="{role}"}}',
                    "values": values,
                }
                for role, samples in series.items()
                for key, values in samples.items()
            ],
            "promql_expr_test": checks,
        }
        path.write_text(yaml.safe_dump({"tests": [fixture]}))
        test = command("promtool", "test", "rules", str(path))
        self.assertEqual(test.returncode, 0, test.stdout + test.stderr)

    def test_grafana_accepts_the_interval_of_each_rule_group(self):
        # Grafana doesn't start with an interval that isn't a multiple of
        # 10 seconds.
        intervals = {
            group["name"]: group["interval"]
            for path in (CHART / "files").glob("*.yaml")
            if path.name != "loki.yaml"
            for group in yaml.safe_load(path.read_text())["groups"]
        }
        self.assertIn("depositar-models", intervals)
        for name, interval in intervals.items():
            with self.subTest(name):
                self.assertRegex(interval, r"\A[1-9]\d*(?:0s|m)\Z")

    def test_old_image_claim_is_refused(self):
        for claim in ("fixture-imagefs", ""):
            result = render("--set", f"imageFilesystem.claimName={claim}")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("imageFilesystem", result.stderr)
        result = render("--set", "imageFilesystem=null")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_grafana_deletes_the_old_rules_from_its_database(self):
        result = render(*self.ALL_ALERTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        items = list(kubernetes_yaml.objects(result.stdout))
        _, grafana = workload(items, "grafana")
        folder = "/etc/grafana/provisioning/alerting/"
        (mount,) = (
            m
            for m in grafana["volumeMounts"]
            if m["mountPath"] == folder + "retired-rules.yaml"
        )
        retired = yaml.safe_load(chart_files(items)[mount["subPath"]])
        self.assertEqual(
            retired["deleteRules"],
            [
                {"orgId": 1, "uid": "depositar-image-filesystem-warning"},
                {"orgId": 1, "uid": "depositar-image-filesystem-critical"},
            ],
        )
        self.assertNotIn("k3s-image-filesystem", result.stdout)
        self.assertNotIn("image-filesystem.py", result.stdout)

    def test_disabled_rules_leave_the_persistent_grafana_database(self):
        def rules(*options):
            result = render(*options)
            self.assertEqual(result.returncode, 0, result.stderr)
            items = list(kubernetes_yaml.objects(result.stdout))
            files = chart_files(items)
            _, grafana = workload(items, "grafana")
            active = set()
            for mount in grafana["volumeMounts"]:
                key = mount.get("subPath")
                if key in files and key.endswith(".yaml"):
                    groups = yaml.safe_load(files[key]).get("groups", [])
                    for group in groups:
                        active.update(rule["uid"] for rule in group["rules"])
            retired = yaml.safe_load(files["retired-rules.yaml"])
            deleted = {rule["uid"] for rule in retired["deleteRules"]}
            self.assertFalse(active & deleted)
            return active, deleted

        previous, _ = rules(*self.ALL_ALERTS)
        for options in ((), ("--set", "collectLogs=false")):
            active, deleted = rules(*options)
            self.assertTrue(previous - active)
            self.assertLessEqual(previous - active, deleted)

    def test_only_a_count_of_countries_needs_their_table(self):
        def items(*options):
            result = render(*options, namespace="fixture-observability")
            self.assertEqual(result.returncode, 0, result.stderr)
            entries = {
                (entry["kind"], entry["metadata"]["name"]): entry
                for entry in kubernetes_yaml.objects(result.stdout)
            }
            for entry in entries.values():
                # Each Pod starts again when the shared file changes.
                template = entry.get("spec", {}).get("template", {})
                if notes := template.get("metadata", {}).get("annotations"):
                    del notes["checksum/config"]
            return entries

        # A site without countries has no volume and no digest to name.
        before = items(
            "--set-string",
            "productNamespace=fixture-product,"
            "geoip.claimName=,geoip.edition=,geoip.sha256=",
        )
        pipeline = chart_files(before.values())["config.alloy"]
        for part in (pipeline, str(before["Deployment", "fixture-obs-alloy"])):
            self.assertNotIn("geoip", part)
        self.assertNotIn("collectCountry", pipeline)
        after = items(
            "--set", "productNamespace=fixture-product,collectCountry=true"
        )
        pod, collector = workload(after.values(), "alloy")
        (check,) = pod["initContainers"]
        for container in (check, collector):
            self.assertIn(
                {"name": "geoip", "mountPath": "/geoip", "readOnly": True},
                container["volumeMounts"],
            )
        changes = {key for key in before if before[key] != after[key]}
        self.assertEqual(
            changes,
            {
                ("Deployment", "fixture-obs-alloy"),
                ("ConfigMap", "fixture-obs-config"),
                # The website of the site reads that there are country counts.
                ("ConfigMap", "monitoring-records"),
            },
        )
        self.assertEqual(
            after.keys() - before.keys(),
            {
                ("ConfigMap", "fixture-obs-country"),
                ("Service", "fixture-obs-country"),
                ("NetworkPolicy", "fixture-obs-country"),
            },
        )
        policy = after["NetworkPolicy", "fixture-obs-country"]["spec"][
            "ingress"
        ][0]
        self.assertEqual(policy["ports"], [{"port": 1514, "protocol": "UDP"}])
        (peer,) = policy["from"]
        self.assertEqual(
            peer["namespaceSelector"]["matchLabels"],
            {"kubernetes.io/metadata.name": "fixture-product"},
        )
        self.assertEqual(
            peer["podSelector"],
            {
                "matchLabels": {COMPONENT: "public-edge"},
                "matchExpressions": [
                    {
                        "key": "app.kubernetes.io/name",
                        "operator": "In",
                        "values": ["depositarai", "depositarai-shadow"],
                    }
                ],
            },
        )

    @classmethod
    def setUpClass(cls):
        result = render()
        if result.returncode:
            raise AssertionError(result.stderr)
        cls.manifest = result.stdout
        cls.items = list(kubernetes_yaml.objects(result.stdout))
        cls.files = chart_files(cls.items)

    def test_ingress_is_private_to_this_release(self):
        (policy,) = (
            item["spec"]
            for item in self.items
            if item["kind"] == "NetworkPolicy" and item["spec"].get("ingress")
        )
        selector = {"matchLabels": observer_selector("alloy")["matchLabels"]}
        del selector["matchLabels"][COMPONENT]
        self.assertEqual(policy["podSelector"], selector)
        self.assertEqual(policy["policyTypes"], ["Ingress"])
        self.assertEqual(
            policy["ingress"], [{"from": [{"podSelector": selector}]}]
        )

    def test_only_the_collector_mounts_its_projected_token(self):
        pod, collector = workload(self.items, "alloy")
        [identity] = [
            volume
            for volume in pod["volumes"]
            if any(
                "serviceAccountToken" in source
                for source in volume.get("projected", {}).get("sources", [])
            )
        ]
        self.assertEqual(
            identity["projected"]["sources"],
            [
                {
                    "serviceAccountToken": {
                        "path": "token",
                        "expirationSeconds": 3600,
                    }
                },
                {
                    "configMap": {
                        "name": "kube-root-ca.crt",
                        "items": [{"key": "ca.crt", "path": "ca.crt"}],
                    }
                },
                {
                    "downwardAPI": {
                        "items": [
                            {
                                "path": "namespace",
                                "fieldRef": {
                                    "fieldPath": "metadata.namespace"
                                },
                            }
                        ]
                    }
                },
            ],
        )
        mount = {
            "name": identity["name"],
            "mountPath": "/var/run/secrets/kubernetes.io/serviceaccount",
            "readOnly": True,
        }
        self.assertIn(mount, collector["volumeMounts"])
        for init in pod.get("initContainers", []):
            self.assertNotIn(
                identity["name"], {m["name"] for m in init["volumeMounts"]}
            )
        for account in self.items:
            if account["kind"] == "ServiceAccount":
                self.assertIs(account["automountServiceAccountToken"], False)

    def test_workloads_disable_automatic_tokens(self):
        for role, path in (
            ("alloy", "/-/ready"),
            ("metrics", "/-/ready"),
            ("qa", "/ready"),
            ("access", "/ready"),
            ("grafana", "/api/health"),
        ):
            with self.subTest(role=role):
                pod, container = workload(self.items, role)
                assert_restricted(self, pod)
                self.assertIs(pod["automountServiceAccountToken"], False)
                self.assertEqual(
                    container["readinessProbe"],
                    {
                        "httpGet": {"path": path, "port": "http"},
                        "periodSeconds": 10,
                    },
                )

    def test_grafana_cutover_removes_existing_rows(self):
        guide = CHART.parents[2] / "docs/guide/operations/visitor-data.md"
        sql = guide.read_text().split("<<'SQL'\n", 1)[1].split("\nSQL", 1)[0]
        tables = (
            "query_history_details",
            "query_history_star",
            "query_history",
            "dashboard_snapshot",
            "dashboard",
        )
        with closing(sqlite3.connect(":memory:")) as database:
            for table in tables:
                database.execute(f"CREATE TABLE {table} (id INTEGER)")
                database.execute(
                    # The table names are the fixed ones above.
                    f"INSERT INTO {table} VALUES (1)"  # noqa: S608
                )
            database.executescript(sql)
            counts = [
                database.execute(
                    # The table names are the fixed ones above.
                    f"SELECT count(*) FROM {table}"  # noqa: S608
                ).fetchone()[0]
                for table in tables
            ]
        self.assertEqual(counts, [0, 0, 0, 0, 1])

    def test_strict_vendored_schemas(self):
        schema = CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"
        result = command(
            KUBECONFORM,
            "-strict",
            "-summary",
            "-schema-location",
            str(schema),
            input=self.manifest,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped: 0", result.stdout)

    def test_local_volumes_match_the_four_monitoring_claims(self):
        # The guide of this chart gives the four sizes for the page's commands.
        (sizes,) = re.findall(
            r"`(metrics=\S+ qa=\S+ access=\S+ grafana=\S+)`",
            (CHART / "README.md").read_text(),
        )
        page = commands_under(
            "monitoring.md", "3. Give each program a disk of its own"
        )
        # Kubernetes prints its node, or gets a volume.
        stand_ins = Path(__file__).with_name("fixtures") / "one_node.sh"
        result = command(
            "bash",
            "-c",
            f"source {stand_ins}\n"
            + page.replace("metrics=4 grafana=2", sizes),
            env={
                **os.environ,
                "OBS_RELEASE": "fixture",
                "OBS_NAMESPACE": "monitoring",
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        volumes = {
            row["spec"]["claimRef"]["name"]: row["spec"]
            for row in yaml.safe_load_all(result.stdout)
        }
        self.assertEqual(len(volumes), 4)
        for item in self.items:
            if item["kind"] != "StatefulSet":
                continue
            (claim,) = item["spec"]["volumeClaimTemplates"]
            name = item["metadata"]["name"]
            volume = volumes[f"data-{name}-0"]
            self.assertEqual(
                volume["capacity"], claim["spec"]["resources"]["requests"]
            )
            self.assertEqual(
                volume["storageClassName"], claim["spec"]["storageClassName"]
            )
            self.assertEqual(volume["claimRef"]["namespace"], "monitoring")

    def test_layers_retention_pins_and_volume_caps(self):
        claims = {}
        for item in self.items:
            if item["kind"] != "StatefulSet":
                continue
            state = item["spec"]
            role = state["template"]["metadata"]["labels"][
                "app.kubernetes.io/component"
            ]
            claim = state["volumeClaimTemplates"][0]["spec"]
            claims[role] = claim["resources"]["requests"]["storage"]
            self.assertEqual(
                state["persistentVolumeClaimRetentionPolicy"],
                {"whenDeleted": "Retain", "whenScaled": "Retain"},
            )
            args = state["template"]["spec"]["initContainers"][0]["args"]
            self.assertEqual(args[2] + "Gi", claims[role])
        self.assertEqual(
            claims,
            {
                "metrics": "16Gi",
                "qa": "24Gi",
                "access": "16Gi",
                "grafana": "2Gi",
            },
        )
        self.assertIn("imagePullPolicy: Never", self.manifest)

    def test_effective_prometheus_retention(self):
        assert_prometheus_retention(self, self.items, "13926MB")

    def test_effective_loki_retention_for_each_tenant(self):
        for layer in ("qa", "access"):
            with self.subTest(layer=layer):
                assert_loki_retention(self, self.items, layer)

    def test_effective_grafana_retention(self):
        assert_grafana_retention(self, self.items)

    def test_grafana_annotation_age_respects_shorter_access_retention(self):
        result = render("--set", "access.retentionDays=3")
        self.assertEqual(result.returncode, 0, result.stderr)
        assert_grafana_retention(
            self, list(kubernetes_yaml.objects(result.stdout)), "3d"
        )

    def test_retention_gate_rejects_runtime_flag_mutations(self):
        items = deepcopy(self.items)
        _, access = workload(items, "access")
        access["args"].append("-compactor.retention-enabled=false")
        with self.assertRaisesRegex(AssertionError, "unexpected runtime args"):
            assert_loki_retention(self, items, "access")

        _, metrics = workload(items, "metrics")
        metrics["args"].append("--storage.tsdb.retention.time=0s")
        with self.assertRaisesRegex(AssertionError, "unexpected runtime args"):
            assert_prometheus_retention(self, items, "13926MB")

    def test_retention_gate_reads_selected_config(self):
        items = deepcopy(self.items)
        _, access = workload(items, "access")
        access["args"][0] = "-config.file=/etc/obs/qa.yaml"
        with self.assertRaisesRegex(AssertionError, "8760h.*4320h"):
            assert_loki_retention(self, items, "access")

    def test_retention_gate_rejects_disabled_tenant_retention(self):
        with patch.object(disk, "current_policy", return_value=0):
            with self.assertRaisesRegex(AssertionError, "0h.*4320h"):
                assert_loki_retention(self, self.items, "access")

    def test_retention_gate_rejects_stream_retention_overrides(self):
        stream = [
            {"selector": '{job="public-edge"}', "priority": 1, "period": "0s"}
        ]

        items = deepcopy(self.items)
        files = chart_files(items)
        config = yaml.safe_load(files["access.yaml"])
        config["limits_config"]["retention_stream"] = stream
        files["access.yaml"] = yaml.safe_dump(config)
        with self.assertRaisesRegex(AssertionError, "global stream retention"):
            assert_loki_retention(self, items, "access")

        policy = disk.policy

        def write_stream_override(file, hours):
            policy(file, hours)
            config = yaml.safe_load(file.read_text())
            config["overrides"]["fake"]["retention_stream"] = stream
            file.write_text(yaml.safe_dump(config))

        with patch.object(disk, "policy", side_effect=write_stream_override):
            with self.assertRaisesRegex(
                AssertionError, "tenant stream retention"
            ):
                assert_loki_retention(self, self.items, "access")

    def test_policy_values_override_and_invalid_inputs_fail(self):
        result = render(
            "--set",
            "questionLogs.retentionDays=91,access.retentionDays=45,"
            "metrics.retentionDays=30",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("retention_period: 2184h", result.stdout)
        self.assertIn("retention_period: 1080h", result.stdout)
        self.assertIn("time: 30d", result.stdout)
        for layer, days in POLICY.items():
            if layer == "qa":
                layer = "questionLogs"
            for invalid in (0, days + 1):
                with self.subTest(layer=layer, days=invalid):
                    result = render(
                        "--set", f"{layer}.retentionDays={invalid}"
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"{layer}.retentionDays", result.stderr)
        for option in (
            "collectCountry=true,geoip.claimName=",
            "collectCountry=true,geoip.sha256=bad",
            "collectCountry=true,geoip.edition=bad",
            "questionLogs.ingestionMiBPerSecond=4",
            "access.quotaGiB=2",
        ):
            with self.subTest(option=option):
                self.assertNotEqual(render("--set", option).returncode, 0)

    def test_defense_events_and_model_deadlines_are_visible(self):
        collector = self.files["config.alloy"]
        self.assertIn("Cumulative count by defense event", collector)
        defenses = json.loads(self.files["defenses.json"])
        self.assertIn("passed", defenses["description"])
        product = json.loads(self.files["product.json"])
        (calls,) = (
            panel
            for panel in product["panels"]
            if "depositar_model_call_elapsed_seconds" in str(panel["targets"])
        )
        self.assertIn("deadline", calls["title"])
        self.assertIn("depositar_model_limit_seconds", str(calls["targets"]))
        (replies,) = product["panels"][-1]["targets"]
        self.assertIn("depositar_model_replies_total", replies["expr"])
        self.assertIn("sum by (stage, outcome)", replies["expr"])
        self.assertEqual("{{stage}} {{outcome}}", replies["legendFormat"])

    def test_dashboard_json_and_private_data_paths(self):
        for file in ("product.json", "country.json", "defenses.json"):
            dashboard = json.loads(self.files[file])
            panels = dashboard["panels"]
            self.assertEqual(len({p["id"] for p in panels}), len(panels))
            for panel in panels:
                for target in panel["targets"]:
                    self.assertEqual(
                        target["datasource"]["uid"], "observability-metrics"
                    )
                    self.assertNotRegex(
                        target["expr"], r"client_ip|question_raw|session_id"
                    )
        self.assertIn(
            "depositar_country_requests_total", self.files["country.json"]
        )
        self.assertIn("observability-access", self.files["datasources.yaml"])
        collector = self.with_countries()["config.alloy"]
        self.assertIn('db = "/geoip/country.mmdb"', collector)
        access = collector.split('loki.process "access"')[1].split(
            'loki.process "quality_metrics"'
        )[0]
        for labels in (
            "event",
            "country_requests_total",
            "access_events_total",
        ):
            self.assertIn(labels, access)
        self.assertEqual(
            set(
                re.findall(r"stage.label_keep\s*{\s*values = (\[.*\])", access)
            ),
            {'["job", "event", "country"]'},
        )
        self.assertNotIn("stage.output", collector)

    def test_searches_include_changed_conditions_and_plain_results(self):
        panel = json.loads(self.files["product.json"])["panels"][0]
        total, _, split = panel["targets"]
        self.assertIn(
            'search_kind=~"text|condition_edit|plain"', total["expr"]
        )
        self.assertNotIn("quality", total["expr"])
        self.assertEqual(
            total["expr"].replace("sum(", "sum by (search_kind) ("),
            split["expr"],
        )
        collector = self.files["config.alloy"]
        self.assertIn('has_search = "to_string(has_search)"', collector)
        self.assertIn('search_kind = "search_kind"', collector)

    def test_crowded_hour_uses_four_distinct_counts(self):
        panels = json.loads(self.files["product.json"])["panels"]
        panel = next(p for p in panels if p["id"] == 12)
        selectors = (
            'depositar_defense_requests_count{defense="quota_network"}',
            'depositar_defense_requests_count{defense="quota_global"}',
            'depositar_app_defense_requests_total{defense="busy"}',
            'depositar_turns_total{search_kind="plain"}',
        )
        for target, selector in zip(panel["targets"], selectors, strict=True):
            expr = target["expr"]
            self.assertIn(f"increase({selector}[1h])", expr)
            self.assertNotIn("fair_queue_rate", expr)
            if "_total" in selector:
                self.assertIn(f"unless {selector} offset 1h", expr)
        self.assertEqual(len({t["refId"] for t in panel["targets"]}), 4)

    def test_quality_shares_exclude_old_samples_and_unmeasured_searches(self):
        panels = json.loads(self.files["product.json"])["panels"]
        panel = next(p for p in panels if p["id"] == 4)
        for target in panel["targets"]:
            expr = target["expr"]
            self.assertEqual(
                2, expr.count('search_kind=~"text|condition_edit|plain"')
            )
            self.assertIn('quality!="na"', expr)

    def test_summaries_reach_qa_and_only_outcomes_reach_metrics(self):
        collector = self.files["config.alloy"].replace(r"\"", '"')
        qa = collector.split('loki.process "access"', 1)[0]
        self.assertIn("turn|turn_refused|overview|feedback|result_click", qa)
        overview = collector.split('source="bff",event="overview"', 1)[1]
        overview = overview.split('source="bff",event="turn"', 1)[0]
        self.assertIn('values = ["outcome"]', overview)
        self.assertIn(
            'outcome=~"' + "|".join(get_args(OverviewOutcome)) + '"',
            overview,
        )
        self.assertNotIn("session_id", overview)
        self.assertNotIn("request_id", overview)
        self.assertIn("depositar_overviews_total", self.files["product.json"])

    def test_planner_metrics_use_only_api_turns_and_fixed_reasons(self):
        collector = self.files["config.alloy"].replace(r"\"", '"')
        turns = collector.split('source="api",event="turn"', 1)[1]
        turns = turns.split('source="bff",event="turn"', 1)[0]
        for field in ("queue_ms", "service_ms"):
            self.assertIn("model_calls.planner." + field, turns)
            self.assertIn(
                "depositar_planner_" + field, self.files["product.json"]
            )
        self.assertIn('values = ["retry"]', turns)
        self.assertIn('retry=~"' + "|".join(PlannerRetry) + '"', turns)
        self.assertNotIn("request_id", turns)
        self.assertNotIn("session_id", turns)

    def test_edge_abuse_signal_reaches_the_access_counter(self):
        access = (
            self.files["config.alloy"]
            .split('loki.process "access"', 1)[1]
            .split('loki.process "quality_metrics"', 1)[0]
        )
        before_counter = access.split('name = "access_events_total"', 1)[0]
        selectors = before_counter.replace(r"\"", '"')
        (allowed,) = re.findall(
            r'job="public-edge",event!~"([^"]+)"}', selectors
        )
        (counted,) = re.findall(r'\{event=~"([^"]+)"}', selectors)
        self.assertIn("abuse_signal", allowed.split("|"))
        self.assertIn("abuse_signal", counted.split("|"))

    def test_defense_dashboard_totals_use_the_selected_window(self):
        dashboard = json.loads(self.files["defenses.json"])
        (window,) = dashboard["templating"]["list"]
        self.assertEqual(window["query"].split(","), ["1h", "24h", "7d"])
        self.assertEqual(window["name"], "window")
        self.assertEqual(len(dashboard["panels"]), 5)
        for panel in dashboard["panels"]:
            self.assertIn(
                panel["fieldConfig"]["defaults"]["unit"],
                {"suffix: requests", "suffix: events"},
            )
            for target in panel["targets"]:
                self.assertTrue(target["instant"])
                self.assertFalse(target["range"])
                self.assertIn("[${window}]", target["expr"])

    def with_countries(self):
        result = render("--set", "collectCountry=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        return chart_files(kubernetes_yaml.objects(result.stdout))

    def test_optional_offline_configuration_validators(self):
        environ = {**os.environ, "PRODUCT_NAMESPACE": "fixture-product"}
        countries = self.with_countries()["config.alloy"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = self.files | {"countries.alloy": countries}
            for name, content in files.items():
                (root / name).write_text(content, encoding="utf-8")
            tools = (
                ("promtool", "check", "config", str(root / "prometheus.yaml")),
                ("alloy", "validate", str(root / "config.alloy")),
                ("alloy", "validate", str(root / "countries.alloy")),
                ("loki", "-verify-config", f"-config.file={root / 'qa.yaml'}"),
                (
                    "loki",
                    "-verify-config",
                    f"-config.file={root / 'access.yaml'}",
                ),
            )
            for tool, *argv in tools:
                executable = shutil.which(tool)
                if executable:
                    with self.subTest(validator=tool, argv=argv):
                        result = command(executable, *argv, env=environ)
                        self.assertEqual(
                            result.returncode, 0, result.stderr + result.stdout
                        )


def test_question_logs_keep_the_old_volume_and_retention():
    options = "retentionDays=91,questionLogs.quotaGiB=32"
    result = render("--set", f"questionLogs.{options}")
    assert result.returncode == 0, result.stderr
    rows = list(kubernetes_yaml.objects(result.stdout))
    assert "retention_period: 2184h" in chart_files(rows)["qa.yaml"]
    assert "32Gi" in result.stdout
    old = render("--set", "qa.retentionDays=91,qa.quotaGiB=32")
    assert old.stdout == result.stdout
    conflict = render(
        "--set", "qa.retentionDays=91,questionLogs.retentionDays=90"
    )
    assert conflict.returncode != 0
    assert "qa.retentionDays and questionLogs.retentionDays disagree" in (
        conflict.stderr
    )


def test_a_misspelled_name_stops_instead_of_keeping_the_default():
    for option, name in (
        ("questionLog.retentionDays=30", "questionLog"),
        ("questionLogs.retentionDay=30", "retentionDay"),
        ("access.retentionDay=30", "retentionDay"),
        ("metrics.ingestionMiBPerSecond=1", "ingestionMiBPerSecond"),
        ("grafana.healthchecks.secrets=ping", "secrets"),
        ("productHealth.edgeTargets[0].servername=example.org", "servername"),
    ):
        result = render("--set", option)
        assert result.returncode != 0, option
        assert f"additional properties '{name}' not allowed" in result.stderr


class DiskTests(unittest.TestCase):
    def test_digest_and_hard_volume_limit(self):
        fixture = b"synthetic db for verification only"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "country.mmdb"
            path.write_bytes(fixture)
            disk.verify_database(path, sha256(fixture).hexdigest())
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                disk.verify_database(path, "a" * 64)
            stats = SimpleNamespace(f_frsize=4096, f_blocks=1024, f_bavail=512)
            with patch.object(disk.os, "statvfs", return_value=stats):
                self.assertEqual(disk.usage(path, 4096 * 1024), 0.5)
                with self.assertRaisesRegex(ValueError, "storage budget"):
                    disk.usage(path, 4096 * 1023)

    def test_pressure_compaction_cutoffs_are_bounded_and_recover(self):
        self.assertEqual(disk.next_retention(8760, 8760, 0.75), 4380)
        self.assertEqual(disk.next_retention(8760, 4380, 0.65), 4380)
        self.assertEqual(disk.next_retention(8760, 24, 0.99), 24)
        self.assertEqual(disk.next_retention(8760, 4380, 0.45), 8760)
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "overrides.yaml"
            disk.policy(file, 4380)
            value = yaml.safe_load(file.read_text())
            self.assertEqual(
                value["overrides"]["fake"]["retention_period"], "4380h"
            )
            self.assertEqual(disk.current_policy(file, 2160), 2160)


@unittest.skipUnless(HELM and KUBECONFORM, "offline Helm tools required")
@pytest.mark.parametrize("name", ["scrapeEligibility", "scrapeWithdrawals"])
def test_monitoring_accepts_the_old_names_of_the_search_switch(name):
    old = render("--set", f"{name}=true")
    new = render("--set", "scrapeSearchApi=true")
    assert new.returncode == 0, new.stderr
    assert "conversation-eligibility" in new.stdout
    assert old.stdout == new.stdout
    conflict = render("--set", f"{name}=true,scrapeSearchApi=false")
    assert conflict.returncode != 0
    assert f"{name} and scrapeSearchApi disagree" in conflict.stderr
    cleared = render("--set", f"{name}=null,scrapeSearchApi=false")
    assert cleared.stdout == render().stdout


class MetricsOnlyTests(unittest.TestCase):
    def render_metrics(self, *args):
        return render(
            "-f",
            str(METRICS_VALUES),
            *args,
            kube_version="v1.36.7+k3s1",
            namespace="depositarai-metrics",
        )

    def test_requires_external_grafana_secret_and_rejects_log_alerts(self):
        for option in (
            "grafana.credentialsSecret=",
            "grafana.alertRulesConfigMap=fixture",
            "grafana.provisionAbuseAlerts=true",
        ):
            with self.subTest(option=option):
                self.assertNotEqual(
                    self.render_metrics("--set", option).returncode, 0
                )

    def test_metrics_only_egress_has_no_log_or_product_destinations(self):
        result = self.render_metrics("--set", "apiServer.address=")
        self.assertEqual(result.returncode, 0, result.stderr)
        assert_egress(
            self,
            list(kubernetes_yaml.objects(result.stdout)),
            {
                "dns-egress": (("grafana", "metrics"), [DNS_EGRESS]),
                "grafana-egress": (
                    ("grafana",),
                    [local_egress(9090, "metrics")],
                ),
                "metrics-egress": (
                    ("metrics",),
                    [
                        local_egress(3000, "grafana"),
                        local_egress(9090, "metrics"),
                    ],
                ),
            },
        )

    def test_only_metrics_and_grafana_are_rendered(self):
        result = self.render_metrics()
        self.assertEqual(result.returncode, 0, result.stderr)
        schema = CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"
        checked = command(
            KUBECONFORM,
            "-strict",
            "-schema-location",
            str(schema),
            input=result.stdout,
        )
        self.assertEqual(
            checked.returncode, 0, checked.stdout + checked.stderr
        )
        objects = list(kubernetes_yaml.objects(result.stdout))
        self.assertNotIn("log-collection-alerts.yaml", result.stdout)
        self.assertEqual(
            {obj["kind"] for obj in objects},
            {"ConfigMap", "Service", "StatefulSet", "NetworkPolicy"},
        )
        states = {
            obj["metadata"]["name"]: obj["spec"]
            for obj in objects
            if obj["kind"] == "StatefulSet"
        }
        expected = {"fixture-obs-metrics": "4Gi", "fixture-obs-grafana": "2Gi"}
        self.assertEqual(states.keys(), expected.keys())
        for name, state in states.items():
            (claim,) = state["volumeClaimTemplates"]
            self.assertEqual(
                claim["spec"]["storageClassName"], "observability-quota"
            )
            self.assertEqual(
                claim["spec"]["resources"]["requests"]["storage"],
                expected[name],
            )
            pod = state["template"]["spec"]
            self.assertFalse(pod["automountServiceAccountToken"])
            for container in pod["containers"] + pod["initContainers"]:
                self.assertRegex(container["image"], "@sha256:[a-f0-9]{64}$")
                self.assertEqual(container["imagePullPolicy"], "Never")
        assert_prometheus_retention(self, objects, "3481MB")
        assert_grafana_retention(self, objects)
        self.assertIn(
            'secretKeyRef: {name: "depositarai-metrics-grafana", '
            "key: admin-password}",
            result.stdout,
        )

    def test_no_log_inputs_or_targets(self):
        result = self.render_metrics()
        self.assertEqual(result.returncode, 0, result.stderr)
        (files,) = (
            obj["data"]
            for obj in kubernetes_yaml.objects(result.stdout)
            if obj["kind"] == "ConfigMap"
        )
        self.assertEqual(
            set(files),
            {
                "disk.py",
                "prometheus.yaml",
                "datasources.yaml",
                "retired-rules.yaml",
            },
        )
        self.assertEqual(
            {
                job["job_name"]
                for job in yaml.safe_load(files["prometheus.yaml"])[
                    "scrape_configs"
                ]
            },
            {"prometheus", "grafana"},
        )
        datasources = yaml.safe_load(files["datasources.yaml"])["datasources"]
        self.assertEqual(
            [source["type"] for source in datasources], ["prometheus"]
        )


@unittest.skipUnless(HELM and KUBECONFORM, "offline Helm tools required")
class ProductProfileTests(unittest.TestCase):
    def render_product(self, *args):
        return render(
            "-f",
            str(PRODUCT_VALUES),
            "--set-string",
            "productNamespace=fixture-product",
            *args,
            kube_version="v1.36.7+k3s1",
            namespace="2027",  # A number in YAML, unless a template quotes it
        )

    def product_objects(self, *args):
        result = self.render_product(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return list(kubernetes_yaml.objects(result.stdout))

    def test_strict_vendored_schemas(self):
        result = self.render_product()
        self.assertEqual(result.returncode, 0, result.stderr)
        schema = CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"
        checked = command(
            KUBECONFORM,
            "-strict",
            "-schema-location",
            str(schema),
            input=result.stdout,
        )
        self.assertEqual(
            checked.returncode, 0, checked.stdout + checked.stderr
        )

    # The profile turns these two on, and a site can turn them off.
    ONLY_LOGS = (
        "--set",
        "scrapeSearchApi=false,scrapeK3sCertificates=false",
    )

    def test_only_an_alarm_opens_a_way_out_for_prometheus(self):
        for options, ways in ((self.ONLY_LOGS, 1), ((), 2)):
            (policy,) = (
                item["spec"]
                for item in self.product_objects(*options)
                if item["kind"] == "NetworkPolicy"
                and item["metadata"]["name"] == "fixture-obs-metrics-egress"
            )
            self.assertEqual(len(policy["egress"]), ways)
            self.assertEqual(policy["egress"][0], local_egress(12345, "alloy"))

    def test_only_the_dates_of_k3s_need_a_right_in_the_whole_cluster(self):
        (role,) = (
            item
            for item in self.product_objects()
            if item["kind"] == "ClusterRole"
        )
        self.assertEqual(
            role["rules"],
            [{"nonResourceURLs": ["/metrics"], "verbs": ["get"]}],
        )

    def test_collector_can_only_read_logs_in_product_namespace(self):
        objects = self.product_objects(*self.ONLY_LOGS)
        self.assertFalse(
            any(obj["kind"].startswith("ClusterRole") for obj in objects)
        )
        by_kind = {obj["kind"]: obj for obj in objects}
        account = by_kind["ServiceAccount"]["metadata"]
        role = by_kind["Role"]
        binding = by_kind["RoleBinding"]
        self.assertNotIn("namespace", account)
        for obj in (role, binding):
            self.assertEqual(obj["metadata"]["namespace"], "fixture-product")
        self.assertEqual(
            binding["subjects"],
            [
                {
                    "kind": "ServiceAccount",
                    "name": account["name"],
                    "namespace": "2027",
                }
            ],
        )
        self.assertEqual(binding["roleRef"]["name"], role["metadata"]["name"])
        self.assertEqual(
            role["rules"],
            [
                {
                    "apiGroups": [""],
                    "resources": ["pods"],
                    "verbs": ["get", "list", "watch"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["pods/log"],
                    "verbs": ["get"],
                },
            ],
        )
        collector = by_kind["Deployment"]["spec"]["template"]["spec"]
        self.assertEqual(collector["serviceAccountName"], account["name"])
        self.assertEqual(
            collector["containers"][0]["env"],
            [{"name": "PRODUCT_NAMESPACE", "value": "fixture-product"}],
        )
        files = chart_files(objects)
        self.assertIn(
            'names = [sys.env("PRODUCT_NAMESPACE")]', files["config.alloy"]
        )

    def test_dashboard_retention_and_bundled_alerts_are_mounted(self):
        objects = self.product_objects()
        files = next(
            obj["data"] for obj in objects if obj["kind"] == "ConfigMap"
        )
        pod, grafana = workload(objects, "grafana")
        mounts = {
            mount.get("subPath"): mount for mount in grafana["volumeMounts"]
        }
        source = next(
            v["configMap"] for v in pod["volumes"] if v["name"] == "config"
        )
        self.assertEqual(source["name"], "fixture-obs-config")
        for name in (
            "product.json",
            "country.json",
            "defenses.json",
            "abuse-alerts.yaml",
        ):
            self.assertIn(name, files)
            self.assertEqual(mounts[name]["name"], "config")
            self.assertTrue(mounts[name]["readOnly"])
        self.assertEqual(
            mounts["abuse-alerts.yaml"]["mountPath"],
            "/etc/grafana/provisioning/alerting/abuse-alerts.yaml",
        )
        rules = yaml.safe_load(files["abuse-alerts.yaml"])["groups"][0][
            "rules"
        ]
        block = next(r for r in rules if r["uid"] == "depositar-edge-block")
        expr = block["data"][0]["model"]["expr"]
        self.assertIn('event="abuse_block_started"', expr)
        self.assertNotIn("abuse_signal", expr)
        sources = yaml.safe_load(files["datasources.yaml"])["datasources"]
        self.assertIn(
            "observability-access", {source["uid"] for source in sources}
        )
        self.assertEqual(
            {rule["uid"]: rule["data"][0]["datasourceUid"] for rule in rules},
            {
                "depositar-edge-block": "observability-access",
                "depositar-edge-burst": "observability-access",
            },
        )
        assert_prometheus_retention(self, objects, "13926MB")
        for layer in ("qa", "access"):
            assert_loki_retention(self, objects, layer)

    def test_rejects_invalid_namespace_and_conflicting_alert_sources(self):
        for value in (
            "productNamespace=other.ns",
            "grafana.alertRulesConfigMap=ext",
        ):
            with self.subTest(value=value):
                self.assertNotEqual(
                    self.render_product("--set-string", value).returncode, 0
                )
