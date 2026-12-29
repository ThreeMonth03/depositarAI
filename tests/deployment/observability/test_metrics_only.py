"""A site without logs gets only the metrics and Grafana."""

import unittest

import yaml

from depositarai.operations.shared import kubernetes_yaml

from .chart import (
    CHART,
    KUBECONFORM,
    METRICS_VALUES,
    command,
    render,
)
from .network_policy import (
    DNS_EGRESS,
    assert_egress,
    local_egress,
)
from .retention import (
    assert_grafana_retention,
    assert_prometheus_retention,
)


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
