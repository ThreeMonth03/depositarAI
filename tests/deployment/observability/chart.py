"""Render the monitoring chart offline."""

import functools
import importlib.util
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

from depositarai.operations.shared import kubernetes_yaml
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
CHART = ROOT / "deploy/charts/observability"
METRICS_VALUES = ROOT / "deploy/k3s/values-metrics.yaml"
PRODUCT_VALUES = ROOT / "deploy/k3s/values-observability.yaml"
POLICY = {"metrics": 395, "qa": 365, "access": 180}
FIXTURE_VALUES = Path(__file__).with_name("values.yaml")
API_SERVER = yaml.safe_load(FIXTURE_VALUES.read_text())["apiServer"]
API_ADDRESS = API_SERVER["address"]
API_PORT = API_SERVER["port"]
COMPONENT = "app.kubernetes.io/component"
KUBE_VERSION = "1.34.0"
HELM = shutil.which("helm")
KUBECONFORM = shutil.which("kubeconform")
spec = importlib.util.spec_from_file_location(
    "observability_disk", CHART / "files/disk.py"
)
disk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(disk)


def command(*argv, **kwargs):
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=45, **kwargs
    )


@functools.cache
def render(
    *options,
    kube_version=KUBE_VERSION,
    namespace="depositarai-shadow",
    release="fixture",
):
    """Render the chart, once for the same options.

    A file that changes needs a new name, or the first text comes back.
    """
    return command(
        HELM,
        "template",
        release,
        str(CHART),
        "--kube-version",
        kube_version,
        "--namespace",
        namespace,
        "--values",
        str(FIXTURE_VALUES),
        *options,
    )


def chart_files(items):
    """Return the files that the containers of the chart mount."""
    (files,) = (
        item["data"]
        for item in items
        if item["kind"] == "ConfigMap"
        and item["metadata"]["name"] == "fixture-obs-config"
    )
    return files


def assert_valid(test, result):
    """Check all objects of a render against the schemas of the chart."""
    test.assertEqual(result.returncode, 0, result.stderr)
    checked = command(
        KUBECONFORM,
        "-strict",
        "-summary",
        "-schema-location",
        str(CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"),
        input=result.stdout,
    )
    test.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
    test.assertIn("Skipped: 0", checked.stdout)


def assert_restricted(test, pod):
    security = pod["securityContext"]
    test.assertTrue(security["runAsNonRoot"])
    test.assertGreater(security["runAsUser"], 0)
    test.assertEqual(security["seccompProfile"], {"type": "RuntimeDefault"})
    for container in pod.get("initContainers", []) + pod["containers"]:
        test.assertEqual(
            container["securityContext"],
            {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
        )


@unittest.skipUnless(HELM and KUBECONFORM, "offline Helm tools required")
class RenderedChart(unittest.TestCase):
    """The chart with the values of the fixture, and the files in it."""

    @classmethod
    def setUpClass(cls):
        result = render()
        if result.returncode:
            raise AssertionError(result.stderr)
        cls.result = result
        cls.items = list(kubernetes_yaml.objects(result.stdout))
        cls.files = chart_files(cls.items)

    def with_countries(self):
        result = render("--set", "collectCountry=true")
        self.assertEqual(result.returncode, 0, result.stderr)
        return chart_files(kubernetes_yaml.objects(result.stdout))
