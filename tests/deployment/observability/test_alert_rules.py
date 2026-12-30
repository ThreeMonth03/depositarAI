"""The alarms of Grafana, their data, and the rules that a site turned off."""

import re
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from depositarai.operations.shared import kubernetes_yaml

from .chart import (
    CHART,
    RenderedChart,
    chart_files,
    command,
    render,
)
from .mounts import workload


class AlertRuleTests(RenderedChart):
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

    def test_two_failed_checks_of_a_card_are_always_seen(self):
        result = render("--set", "scrapeSearchApi=true")
        data = chart_files(list(kubernetes_yaml.objects(result.stdout)))
        config = yaml.safe_load(data["prometheus.yaml"])["global"]
        group = yaml.safe_load(data["model-alerts.yaml"])["groups"][0]
        # The alarm lasts from the second check until the next good one.
        self.assertLess(
            int(group["interval"].removesuffix("s")),
            int(config["scrape_interval"].removesuffix("s")),
        )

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
        # Two failed checks are still in the window after the card has
        # become empty.
        expr = group["rules"][1]["data"][0]["model"]["expr"]
        card = {
            "interval": "10s",
            "input_series": [
                {"series": f"depositar_model_{key}", "values": values}
                for key, values in (
                    ("off_gpu", "1 1 stale"),
                    ("gpu_expected", "1 1 0"),
                )
            ],
            "promql_expr_test": [
                {"expr": expr, "eval_time": at, "exp_samples": samples}
                for at, samples in (
                    ("10s", [{"labels": "{}", "value": 1}]),
                    ("20s", []),
                )
            ],
        }
        # promtool loads samples only up to the last evaluation, and
        # evaluates once a minute unless told otherwise.
        rules = {"evaluation_interval": "10s", "tests": [fixture, card]}
        path.write_text(yaml.safe_dump(rules))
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
