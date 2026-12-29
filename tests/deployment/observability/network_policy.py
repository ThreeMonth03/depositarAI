"""Compare the network policies of a rendered chart with the ways it needs."""

from .chart import (
    COMPONENT,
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
