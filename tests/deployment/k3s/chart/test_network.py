"""Which Pods may reach each other, and what they reach outside."""

import re
import unittest

from depositarai.operations.deployment.public_entry import redis_disk
from depositarai.operations.deployment.release import commands, preflight
from depositarai.operations.shared import kubernetes_yaml

from .render import (
    LISTENER,
    NAMESPACE,
    RenderedChart,
    assert_restricted,
    helm,
    render,
)


def selects(selector, labels):
    """Say whether a network policy with this selector covers the Pod."""
    expected = {"In": True, "NotIn": False}
    return selector.get("matchLabels", {}).items() <= labels.items() and all(
        (labels.get(rule["key"]) in rule["values"])
        is expected[rule["operator"]]
        for rule in selector.get("matchExpressions", [])
    )


class NetworkTests(RenderedChart):
    def test_eligibility_scraper_is_narrow_and_opt_in(self):
        self.assertNotIn("name: conversation-api-metrics", self.render)
        result = helm(
            "--set",
            "monitoringAccess.namespace=fixture-observability,"
            "monitoringAccess.release=fixture",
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

    def test_monitoring_needs_both_names_or_neither(self):
        for supplied, missing in (
            ("release", "namespace"),
            ("namespace", "release"),
        ):
            with self.subTest(supplied=supplied):
                result = helm(
                    "--set-string", f"monitoringAccess.{supplied}=fixture"
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"monitoringAccess.{missing}", result.stderr)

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
        with_listener = kubernetes_yaml.objects(render(*LISTENER))
        for objects in (self.objects, list(with_listener)):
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


class EntryNetworkTests(unittest.TestCase):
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

    def test_every_service_stays_inside_the_cluster(self):
        for row in kubernetes_yaml.objects(render(*LISTENER)):
            if row["kind"] == "Service":
                with self.subTest(service=row["metadata"]["name"]):
                    self.assertEqual(
                        "ClusterIP", row["spec"].get("type", "ClusterIP")
                    )

    def test_public_edge_service_pins_origin_connections(self):
        (service,) = (
            row["spec"]
            for row in kubernetes_yaml.objects(render(*LISTENER))
            if row["kind"] == "Service"
            and row["metadata"]["name"] == "public-edge"
        )
        self.assertEqual("ClientIP", service["sessionAffinity"])
        self.assertEqual(
            {"clientIP": {"timeoutSeconds": commands.HELM_WAIT_SECONDS}},
            service["sessionAffinityConfig"],
        )

    def test_public_edge_only_admits_the_listener(self):
        objects = {
            (row["kind"], row["metadata"]["name"]): row["spec"]
            for row in kubernetes_yaml.objects(render(*LISTENER))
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
        proxy_access = objects["NetworkPolicy", "office-to-origin"]
        self.assertEqual(
            ["office-origin", "public-edge"],
            proxy_access["podSelector"]["matchExpressions"][0]["values"],
        )
        self.assertEqual(
            [{"port": 8443, "protocol": "TCP"}],
            proxy_access["ingress"][0]["ports"],
        )
        self.assertNotIn(("NetworkPolicy", "shadow-traefik"), objects)

    def test_browser_checks_and_counters_share_nothing(self):
        containers = {
            container["name"]: {
                (mount["name"], mount.get("subPath"))
                for mount in container["volumeMounts"]
            }
            for row in preflight.release_workloads(
                render(*LISTENER), NAMESPACE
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
