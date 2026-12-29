"""Each program of the monitoring reaches only what it needs."""

from depositarai.operations.shared import kubernetes_yaml

from .chart import (
    API_ADDRESS,
    API_PORT,
    CHART,
    COMPONENT,
    KUBECONFORM,
    RenderedChart,
    assert_restricted,
    command,
    render,
)
from .mounts import workload
from .network_policy import (
    DNS_EGRESS,
    assert_egress,
    local_egress,
    observer_selector,
)


class NetworkPolicyTests(RenderedChart):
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
