"""Names and switches in the values of the monitoring chart."""

import unittest

import pytest

from depositarai.operations.shared import kubernetes_yaml

from .chart import (
    COMPONENT,
    HELM,
    KUBECONFORM,
    chart_files,
    render,
)
from .mounts import workload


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


@unittest.skipUnless(HELM and KUBECONFORM, "offline Helm tools required")
class ValueTests(unittest.TestCase):
    def test_old_image_claim_is_refused(self):
        for claim in ("fixture-imagefs", ""):
            result = render("--set", f"imageFilesystem.claimName={claim}")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("imageFilesystem", result.stderr)
        result = render("--set", "imageFilesystem=null")
        self.assertEqual(result.returncode, 0, result.stderr)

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
