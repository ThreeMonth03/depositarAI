"""The listener for a machine in front, and the checks of the public entry."""

import unittest

from depositarai.operations.deployment import (
    certificate_check,
)
from depositarai.operations.shared import kubernetes_yaml

from .drain import (
    SERVING,
    drained_deployments,
)
from .render import (
    GPU_MODELS,
    LISTENER,
    helm,
    render,
    validate,
)


def test_entry_healthcheck_sends_the_public_host_and_port():
    result = helm("--set", "entry.origin=https://example.org:8443")
    assert result.returncode == 0, result.stderr
    (entry,) = (
        container
        for row in kubernetes_yaml.objects(result.stdout)
        if row["kind"] == "Deployment"
        for container in row["spec"]["template"]["spec"]["containers"]
        if container["name"] == "public-entry"
    )
    env = {field["name"]: field["value"] for field in entry["env"]}
    assert env["ENTRY_HEALTHCHECK_HOST"] == "example.org:8443"
    for probe in ("startupProbe", "readinessProbe"):
        command = entry[probe]["exec"]["command"][-1]
        assert '"$ENTRY_HEALTHCHECK_HOST"' in command


class ListenerTests(unittest.TestCase):
    def test_release_check_names_every_entry_certificate(self):
        required = certificate_check.references(
            kubernetes_yaml.objects(render(*LISTENER))
        )
        self.assertEqual(
            {
                "server.crt",
                "vm-ca.crt",
                "office-hop-ca.pem",
                "office-origin-hop.pem",
            },
            required["office-tls"],
        )
        self.assertEqual(
            {
                "ca.pem",
                "public-edge.pem",
                "public-edge-hop.pem",
                "public-entry.pem",
                "office-hop-ca.pem",
            },
            required["test-entry-tls"],
        )
        self.assertEqual(
            {"ca.pem", "native-gateway.pem"}, required["test-gateway-tls"]
        )

    def test_listener_precheck_has_only_the_pod_port(self):
        result = helm(
            "--set",
            "entry.proxy.precheck=true,entry.proxy.settings=office,entry.proxy.tls=office-tls",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        schema = validate(result.stdout)
        self.assertEqual(0, schema.returncode, schema.stdout + schema.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
        row = next(
            x for x in objects if x["metadata"]["name"] == "office-origin"
        )
        (origin,) = row["spec"]["template"]["spec"]["containers"]
        self.assertEqual(
            [{"name": "service", "containerPort": 8443}], origin["ports"]
        )
        self.assertNotIn("hostPort", result.stdout)
        self.assertNotIn("office-to-origin", result.stdout)

    def test_listener_is_single_and_gpu_uses_approved_runtime(self):
        rendered = render(*LISTENER)
        schema = validate(rendered)
        self.assertEqual(0, schema.returncode, schema.stdout + schema.stderr)
        objects = list(kubernetes_yaml.objects(rendered))
        self.assertFalse(any(x["kind"] == "Ingress" for x in objects))
        rolling, recreated = drained_deployments(
            self, objects, with_listener=True
        )
        self.assertEqual(SERVING | {"public-edge"}, rolling)
        self.assertEqual(GPU_MODELS | {"office-origin"}, recreated)
        deploy = {
            x["metadata"]["name"]: x["spec"]
            for x in objects
            if x["kind"] == "Deployment"
        }
        for name, count in (
            ("scope-model", 1),
            ("answer-model", 2),
            ("reranker", 1),
        ):
            spec = deploy[name]["template"]["spec"]
            self.assertEqual("depositarai-nvidia", spec["runtimeClassName"])
            self.assertEqual(
                {
                    "depositarai-gpu-handoff": "approved",
                    "depositarai-gpu-product": "approved",
                },
                spec["nodeSelector"],
            )
            self.assertEqual(
                count,
                spec["containers"][0]["resources"]["limits"]["nvidia.com/gpu"],
            )
        (origin,) = deploy["office-origin"]["template"]["spec"]["containers"]
        self.assertEqual("office-origin", origin["name"])
        (listener,) = origin["ports"]
        for probe in ("startupProbe", "readinessProbe"):
            self.assertEqual(
                origin[probe]["tcpSocket"], {"port": listener["containerPort"]}
            )
        self.assertEqual("192.0.2.7", listener["hostIP"])
        self.assertEqual(9443, listener["hostPort"])
        (policy,) = (
            x["spec"]
            for x in objects
            if x["metadata"]["name"] == "office-to-origin"
        )
        self.assertEqual(
            {"cidr": "192.0.2.8/32"},
            policy["ingress"][0]["from"][0]["ipBlock"],
        )

    def test_the_listener_refuses_what_would_open_it_wrongly(self):
        for setting, message in (
            ("precheck=true", "precheck and enabled can't both be true"),
            ("bindAddress=0.0.0.0", "entry.proxy.bindAddress"),
            ("frontMachineCIDR=192.0.2.0/24", "entry.proxy.frontMachineCIDR"),
        ):
            with self.subTest(setting=setting):
                result = helm(*LISTENER, "--set", f"entry.proxy.{setting}")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(message, result.stderr)
                if setting.startswith("frontMachineCIDR"):
                    self.assertIn("with /32", result.stderr)
