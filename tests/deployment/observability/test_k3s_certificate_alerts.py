"""Check who may read the end dates of k3s's certificates, and the alarms."""

import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.observability.test_chart import (
    API_ADDRESS,
    API_PORT,
    HELM,
    command,
    observer_selector,
    render,
    workload,
)

PROMTOOL = shutil.which("promtool")
METRIC = "k3s_certificate_expiration_seconds"
NAME = "fixture-obs-k3s-certificates"
DAY = 24 * 60 * 60


@unittest.skipUnless(HELM, "local Helm required")
class K3sCertificateAlertTests(unittest.TestCase):
    def render(self):
        result = render("--set", "scrapeK3sCertificates=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        return list(kubernetes_yaml.objects(result.stdout))

    def config(self, items, name):
        (data,) = (
            item["data"][name]
            for item in items
            if item["kind"] == "ConfigMap" and name in item["data"]
        )
        return yaml.safe_load(data)

    def test_prometheus_may_read_only_the_metrics_of_k3s(self):
        items = self.render()
        (role,) = (item for item in items if item["kind"] == "ClusterRole")
        (binding,) = (
            item for item in items if item["kind"] == "ClusterRoleBinding"
        )
        self.assertEqual(
            role["rules"],
            [{"nonResourceURLs": ["/metrics"], "verbs": ["get"]}],
        )
        self.assertEqual(binding["roleRef"]["name"], role["metadata"]["name"])
        self.assertEqual(
            binding["subjects"],
            [
                {
                    "kind": "ServiceAccount",
                    "name": NAME,
                    "namespace": "depositarai-shadow",
                }
            ],
        )
        users = [
            item["metadata"]["name"]
            for item in items
            if item["kind"] in ("Deployment", "StatefulSet")
            and item["spec"]["template"]["spec"].get("serviceAccountName")
            == NAME
        ]
        self.assertEqual(users, ["fixture-obs-metrics"])
        (policy,) = (
            item["spec"]
            for item in items
            if item["metadata"]["name"] == f"{NAME}-egress"
        )
        self.assertEqual(policy["podSelector"], observer_selector("metrics"))
        self.assertEqual(
            policy["egress"],
            [
                {
                    "to": [{"ipBlock": {"cidr": f"{API_ADDRESS}/32"}}],
                    "ports": [{"port": API_PORT, "protocol": "TCP"}],
                }
            ],
        )

    def test_prometheus_checks_k3s_and_keeps_only_the_end_dates(self):
        items = self.render()
        (job,) = (
            job
            for job in self.config(items, "prometheus.yaml")["scrape_configs"]
            if job["job_name"] == "k3s-certificates"
        )
        self.assertEqual(job["scheme"], "https")
        self.assertNotIn("insecure_skip_verify", job["tls_config"])
        self.assertEqual(
            job["metric_relabel_configs"],
            [
                {
                    "source_labels": ["__name__"],
                    "regex": METRIC,
                    "action": "keep",
                }
            ],
        )
        _, metrics = workload(items, "metrics")
        folder = str(Path(job["tls_config"]["ca_file"]).parent)
        self.assertIn(
            folder, [mount["mountPath"] for mount in metrics["volumeMounts"]]
        )

    def test_alarms_identify_the_certificate_and_distinguish_the_ca(self):
        (group,) = self.config(self.render(), "k3s-certificate-alerts.yaml")[
            "groups"
        ]
        for rule in group["rules"]:
            expr = rule["data"][0]["model"]["expr"]
            self.assertIn("bottomk(1, min by (subject, usage)", expr)
            message = rule["annotations"]["summary"]
            self.assertIn("$labels.subject", message)
            self.assertIn("$labels.usage", message)
            self.assertIn("{{ if match", message)
            ca, leaf = message.split("{{ else }}")
            self.assertIn("rotate-ca", ca)
            self.assertNotIn("restart", ca)
            self.assertIn("restart", leaf)

    @unittest.skipUnless(PROMTOOL, "local promtool required")
    def test_alarms_follow_the_certificate_that_ends_first(self):
        items = self.render()
        _, grafana = workload(items, "grafana")
        name = "k3s-certificate-alerts.yaml"
        self.assertIn(
            name, [mount.get("subPath") for mount in grafana["volumeMounts"]]
        )
        (group,) = self.config(items, name)["groups"]
        expected = {
            "warning": [0, 1, 1, 1],
            "critical": [0, 0, 0, 1],
        }
        checks = []
        for rule in group["rules"]:
            # Without a measurement, the alarm must come too.
            self.assertEqual(rule["noDataState"], "NoData")
            expr = rule["data"][0]["model"]["expr"]
            values = expected.pop(rule["labels"]["severity"])
            checks += [
                {
                    "expr": expr,
                    "eval_time": f"{minute}m",
                    "exp_samples": [
                        {
                            "labels": '{subject="CN=api", usage="ServerAuth"}',
                            "value": value,
                        }
                    ],
                }
                for minute, value in enumerate(values)
            ]
            checks.append({"expr": expr, "eval_time": "4m", "exp_samples": []})
        self.assertEqual(expected, {})
        path = Path(self.enterContext(TemporaryDirectory())) / "rules.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "tests": [
                        {
                            "interval": "1m",
                            "input_series": [
                                {
                                    "series": METRIC
                                    + '{subject="CN=ca",usage="CertSign"}',
                                    "values": f"{3650 * DAY}x3 stale",
                                },
                                {
                                    "series": METRIC
                                    + '{subject="CN=api",usage="ServerAuth"}',
                                    "values": f"{91 * DAY} {90 * DAY} "
                                    f"{15 * DAY} {14 * DAY} stale",
                                },
                            ],
                            "promql_expr_test": checks,
                        }
                    ]
                }
            )
        )
        test = command(PROMTOOL, "test", "rules", str(path))
        self.assertEqual(test.returncode, 0, test.stdout + test.stderr)
