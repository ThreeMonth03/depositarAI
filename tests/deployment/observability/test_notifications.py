"""Check where the alarms go, and what they tell others."""

import re
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.observability.test_chart import (
    CHART,
    HELM,
    KUBE_VERSION,
    KUBECONFORM,
    ROOT,
    command,
    render,
    workload,
)

PING = "https://hc-ping.com/"
SECRET = "fixture-healthchecks"
GUIDE = ROOT / "docs/guide/operations/alarms.md"
EVERY_RULE = (
    "--set",
    "productNamespace=fixture-product,scrapeWithdrawals=true,"
    "grafana.provisionAbuseAlerts=true,"
    "productHealth.secretNames={fixture-tls},scrapeK3sCertificates=true",
)
WITH_SECRET = ("--set-string", f"grafana.healthchecks.secret={SECRET}")


@unittest.skipUnless(HELM and KUBECONFORM, "offline Helm tools required")
class NotificationTests(unittest.TestCase):
    def objects(self, *options):
        result = render(*EVERY_RULE, *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return list(kubernetes_yaml.objects(result.stdout))

    def provisioned(self, items):
        """Return the alerting files that Grafana reads, by name."""
        _, grafana = workload(items, "grafana")
        folder = "/etc/grafana/provisioning/alerting/"
        (files,) = (
            item["data"]
            for item in items
            if item["kind"] == "ConfigMap"
            and item["metadata"]["name"] == "fixture-obs-config"
        )
        return {
            mount["subPath"]: yaml.safe_load(files[mount["subPath"]])
            for mount in grafana["volumeMounts"]
            if mount["mountPath"].startswith(folder)
        }

    def test_only_grafana_gets_one_more_way_out(self):
        def policies(items):
            return {
                item["metadata"]["name"]: item["spec"]
                for item in items
                if item["kind"] == "NetworkPolicy"
            }

        before = policies(self.objects())
        after = policies(self.objects(*WITH_SECRET))
        *rules, added = after["fixture-obs-grafana-egress"].pop("egress")
        self.assertEqual(
            before["fixture-obs-grafana-egress"].pop("egress"), rules
        )
        self.assertEqual(after, before)
        self.assertEqual(added["ports"], [{"port": 443, "protocol": "TCP"}])
        self.assertTrue(added["to"])
        for peer in added["to"]:
            self.assertEqual(list(peer), ["ipBlock"])
            self.assertRegex(peer["ipBlock"]["cidr"], r"^[\d.]+/32$")

    def test_grafana_reads_the_ping_key_from_a_mounted_secret(self):
        items = self.objects(*WITH_SECRET)
        self.assertNotIn("Secret", {item["kind"] for item in items})
        pod, grafana = workload(items, "grafana")
        (volume,) = (v for v in pod["volumes"] if "secret" in v)
        self.assertEqual(volume["secret"]["secretName"], SECRET)
        (mount,) = (
            m for m in grafana["volumeMounts"] if m["name"] == volume["name"]
        )
        self.assertTrue(mount["readOnly"])
        (item,) = volume["secret"]["items"]
        key = f"$__file{{{mount['mountPath']}/{item['path']}}}/"
        points = self.provisioned(items)["notifications.yaml"]["contactPoints"]
        for point in points:
            (receiver,) = point["receivers"]
            url = receiver["settings"]["url"]
            self.assertTrue(url.startswith(PING + key), url)

    def test_log_alarm_follows_log_collection(self):
        result = render()
        self.assertEqual(result.returncode, 0, result.stderr)
        files = self.provisioned(list(kubernetes_yaml.objects(result.stdout)))
        group = files["log-collection-alerts.yaml"]["groups"][0]
        (rule,) = group["rules"]
        self.assertEqual(rule["for"], "5m")
        self.assertEqual(rule["uid"], "depositar-log-collection")
        (query,) = rule["data"]
        self.assertEqual(query["datasourceUid"], "observability-metrics")
        self.assertIn("or vector(0)", query["model"]["expr"])

    def test_plain_results_message_accepts_only_fixed_causes(self):
        files = self.provisioned(self.objects(*WITH_SECRET))
        rules = files["product-health-alerts.yaml"]["groups"][0]["rules"]
        rule = next(r for r in rules if r["uid"] == "depositar-plain-results")
        expr = rule["data"][0]["model"]["expr"]
        self.assertIn("sum by (cause)", expr)
        self.assertIn("and on()", expr)
        point = files["notifications.yaml"]["contactPoints"][0]
        payload = point["receivers"][0]["settings"]["payload"]["template"]
        self.assertIn('eq .Name "cause"', payload)
        self.assertIn('eq .Value "queue"', payload)
        self.assertIn('eq .Value "planner"', payload)
        self.assertNotIn("reason", payload)

    def test_only_the_certificate_source_rule_can_send_the_name(self):
        files = self.provisioned(self.objects(*WITH_SECRET))
        point = files["notifications.yaml"]["contactPoints"][0]
        payload = point["receivers"][0]["settings"]["payload"]["template"]
        self.assertIn('eq .RuleUID "depositar-certificate-source"', payload)
        self.assertIn("{{ .Labels.source }}: {{ .Labels.name }}", payload)
        self.assertNotIn("|name|", payload)

    def test_only_k3s_certificate_rules_send_the_renewal_advice(self):
        files = self.provisioned(self.objects(*WITH_SECRET))
        point = files["notifications.yaml"]["contactPoints"][0]
        payload = point["receivers"][0]["settings"]["payload"]["template"]
        self.assertIn(
            'eq .RuleUID "depositar-k3s-certificate-warning"', payload
        )
        self.assertIn(
            'eq .RuleUID "depositar-k3s-certificate-critical"', payload
        )
        self.assertEqual(payload.count("{{ .Annotations.summary }}"), 1)

    def test_each_rule_is_a_check_that_the_guide_explains(self):
        items = self.objects(*WITH_SECRET)
        rules = [
            rule
            for file in self.provisioned(items).values()
            for group in file.get("groups", [])
            for rule in group["rules"]
            if rule["uid"] != "depositar-grafana"
        ]
        # Every shipped file is on, so a new one must be added here.
        shipped = "".join(p.read_text() for p in CHART.glob("files/*alert*"))
        self.assertEqual(
            sorted(rule["uid"] for rule in rules),
            sorted(re.findall(r"- uid: (depositar-\S+)", shipped)),
        )
        for rule in rules:
            with self.subTest(rule=rule["uid"]):
                # The address of a check takes nothing else.
                self.assertRegex(rule["uid"], r"^[a-z0-9-]+$")
                self.assertIn("runbook_url", rule["annotations"])

    def test_healthchecks_fits_a_free_account(self):
        files = self.provisioned(self.objects(*WITH_SECRET))
        rules = sum(
            len(group["rules"])
            for file in files.values()
            for group in file.get("groups", [])
        )
        # The sign of life is a rule. Grafana's Test button has no rule.
        outside = GUIDE.with_name("open-to-visitors.md").read_text()
        checks = re.findall(r"^\| `depositar-[\w-]+` \|", outside, re.M)
        self.assertTrue(checks)
        self.assertLessEqual(
            rules + 1 + len(checks),
            20,
            "Retire a check or require a larger plan. Update both pages "
            "of alarms-by-e-mail.md.",
        )

    def test_each_rule_runs_again_before_its_message_goes_out(self):
        # After a restart of Prometheus, the first run of a rule can fail.
        # The next one must come before Grafana writes about it.
        def seconds(text):
            return int(text[:-1]) * {"s": 1, "m": 60}[text[-1]]

        files = self.provisioned(self.objects(*WITH_SECRET)).values()
        (policy,) = (p for file in files for p in file.get("policies", []))
        for group in (g for file in files for g in file.get("groups", [])):
            with self.subTest(group=group["name"]):
                self.assertLess(
                    seconds(group["interval"]), seconds(policy["group_wait"])
                )

    def test_each_link_to_the_guide_finds_its_section(self):
        headings = {
            title.lower().replace(" ", "-")
            for title in re.findall(
                r"^#+ (.+)$", GUIDE.read_text(), re.MULTILINE
            )
        }
        page = re.escape(str(GUIDE.relative_to(ROOT)))
        links = {
            link
            for file in [
                *CHART.glob("files/*.yaml"),
                CHART / "templates/NOTES.txt",
            ]
            for link in re.findall(page + r"#([\w-]+)", file.read_text())
        }
        self.assertIn("grafana", links)
        self.assertEqual(links - headings, set())

    def test_the_sign_of_life_comes_from_a_rule_that_is_always_active(self):
        file = self.provisioned(self.objects(*WITH_SECRET))[
            "notifications.yaml"
        ]
        (policy,) = file["policies"]
        (route,) = policy["routes"]
        ((_, _, uid),) = route["object_matchers"]
        (rule,) = file["groups"][0]["rules"]
        self.assertEqual(rule["uid"], uid)
        (query,) = rule["data"]
        # It needs no data source, so it doesn't stop with one.
        self.assertEqual(query["datasourceUid"], "__expr__")
        self.assertEqual(query["model"]["expression"], "1 == 1")
        point = next(
            point
            for point in file["contactPoints"]
            if point["name"] == route["receiver"]
        )
        self.assertNotIn("/fail", point["receivers"][0]["settings"]["url"])

    def test_the_chart_installs_without_a_secret_and_says_so(self):
        items = self.objects()
        self.assertNotIn("notifications.yaml", self.provisioned(items))
        self.assertNotIn(PING, yaml.safe_dump_all(items))
        self.assertIn("Alarms reach nobody.", self.notes())
        self.assertNotIn("nobody", self.notes(*WITH_SECRET))

    def notes(self, *options):
        """Let a copy of the chart render its notes, without a cluster."""
        chart = Path(self.enterContext(tempfile.TemporaryDirectory())) / "c"
        shutil.copytree(CHART, chart)
        (chart / "templates/shown.yaml").write_text(
            'notes: {{ include (print .Template.BasePath "/NOTES.txt") .'
            " | quote }}\n"
        )
        values = ROOT / "tests/deployment/observability/values.yaml"
        result = command(
            HELM,
            "template",
            "fixture",
            str(chart),
            "--kube-version",
            KUBE_VERSION,
            "--values",
            str(values),
            *("--show-only", "templates/shown.yaml", *options),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return " ".join(yaml.safe_load(result.stdout)["notes"].split())

    def test_an_open_or_unused_way_out_is_refused(self):
        for option in (
            "grafana.healthchecks.addresses=null",
            "grafana.healthchecks.addresses={}",
            "grafana.healthchecks.addresses={0.0.0.0/0}",
            "grafana.healthchecks.addresses={hc-ping.com}",
            "grafana.alertRulesConfigMap=fixture",
        ):
            with self.subTest(option=option):
                result = render(*WITH_SECRET, "--set", option)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("grafana.healthchecks", result.stderr)

    def test_strict_vendored_schemas(self):
        result = render(*EVERY_RULE, *WITH_SECRET)
        checked = command(
            KUBECONFORM,
            "-strict",
            "-schema-location",
            str(CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"),
            input=result.stdout,
        )
        self.assertEqual(
            checked.returncode, 0, checked.stdout + checked.stderr
        )


if __name__ == "__main__":
    unittest.main()
