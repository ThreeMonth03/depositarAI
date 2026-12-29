"""Render the product chart offline and check the Kubernetes objects."""

import subprocess
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

DEPLOY = repository_root() / "deploy"
CHART = DEPLOY / "k3s/chart"
SCHEMAS = DEPLOY / "k3s/schemas"
FIXTURE = Path(__file__).parents[1] / "values.yaml"
NAMESPACE = "2027"  # A number in YAML, unless a template quotes it
LISTENER = ("-f", str(FIXTURE.with_name("values-listener.yaml")))
KUBERNETES_VERSION = "1.36.0"
GPU_MODELS = {"answer-model", "reranker", "scope-model"}


def cpu_millicores(quantity):
    return (
        int(quantity[:-1]) if quantity.endswith("m") else 1000 * int(quantity)
    )


def helm(
    *args, namespace=NAMESPACE, fixture=True, kube_version=KUBERNETES_VERSION
):
    values = ["--values", str(FIXTURE)] if fixture else []
    return subprocess.run(
        [
            "helm",
            "template",
            "shadow",
            str(CHART),
            "--namespace",
            namespace,
            "--kube-version",
            kube_version,
            *values,
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def validate(manifests, extra_schemas=None):
    extra = (
        []
        if extra_schemas is None
        else [
            "-schema-location",
            str(Path(extra_schemas) / "{{.ResourceKind}}{{.KindSuffix}}.json"),
        ]
    )
    return subprocess.run(
        [
            "kubeconform",
            "-strict",
            "-summary",
            "-kubernetes-version",
            KUBERNETES_VERSION,
            "-schema-location",
            str(SCHEMAS / "{{.ResourceKind}}{{.KindSuffix}}.json"),
            *extra,
        ],
        input=manifests,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def assert_restricted(case, pod):
    """Refuse root and extra privileges in every container of the Pod."""
    case.assertEqual(
        "Strict", pod["securityContext"]["supplementalGroupsPolicy"]
    )
    case.assertTrue(pod["securityContext"]["runAsNonRoot"])
    case.assertGreater(pod["securityContext"]["runAsUser"], 0)
    case.assertGreater(pod["securityContext"]["runAsGroup"], 0)
    case.assertEqual(
        {"type": "RuntimeDefault"}, pod["securityContext"]["seccompProfile"]
    )
    for volume in pod["volumes"]:
        if "secret" in volume and volume["name"] != "trace-notice":
            case.assertEqual(0o440, volume["secret"]["defaultMode"])
    for container in pod.get("initContainers", []) + pod["containers"]:
        case.assertEqual(
            {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
            container["securityContext"],
            container["name"],
        )
