"""The values that deploy/k3s gives the monitoring of a site."""

import unittest

import yaml

from depositarai.operations.shared import kubernetes_yaml

from .chart import (
    CHART,
    HELM,
    KUBECONFORM,
    PRODUCT_VALUES,
    chart_files,
    command,
    render,
)
from .mounts import workload
from .network_policy import (
    local_egress,
)
from .retention import (
    assert_loki_retention,
    assert_prometheus_retention,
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
