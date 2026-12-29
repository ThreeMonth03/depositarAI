"""Kubernetes gives Pods only the GPUs that the operator named."""

import subprocess
import unittest

import yaml

from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.k3s.chart.render import (
    DEPLOY,
)


class GPUPluginTests(unittest.TestCase):
    def test_gpu_namespace_denies_all_egress(self):
        root = DEPLOY / "k3s/gpu"
        daemon = yaml.safe_load((root / "device-plugin.yaml").read_text())
        policy = yaml.safe_load((root / "network.yaml").read_text())
        self.assertEqual(policy["kind"], "NetworkPolicy")
        self.assertEqual(
            policy["metadata"]["namespace"], daemon["metadata"]["namespace"]
        )
        self.assertEqual(
            policy["spec"],
            {"podSelector": {}, "policyTypes": ["Egress"], "egress": []},
        )
        pod = daemon["spec"]["template"]["spec"]
        self.assertFalse(pod.get("hostNetwork"))
        self.assertIs(pod["automountServiceAccountToken"], False)

    def test_gpu_admission_keeps_the_unlabeled_node_in_scope(self):
        manifest = DEPLOY / "k3s/gpu/admission.yaml"
        policy, binding = kubernetes_yaml.objects(manifest.read_text())
        self.assertEqual("ValidatingAdmissionPolicy", policy["kind"])
        self.assertEqual("ValidatingAdmissionPolicyBinding", binding["kind"])
        spec = policy["spec"]
        self.assertEqual("Fail", spec["failurePolicy"])
        self.assertEqual(
            {"apiVersion": "v1", "kind": "Node"}, spec["paramKind"]
        )
        constraints = spec["matchConstraints"]
        self.assertNotIn("namespaceSelector", constraints)
        (rule,) = constraints["resourceRules"]
        self.assertEqual({"CREATE", "UPDATE"}, set(rule["operations"]))
        self.assertIn("pods", rule["resources"])
        self.assertIn("pods/ephemeralcontainers", rule["resources"])
        self.assertNotIn("matchResources", binding["spec"])
        self.assertEqual(
            policy["metadata"]["name"], binding["spec"]["policyName"]
        )
        self.assertEqual(["Deny"], binding["spec"]["validationActions"])
        self.assertEqual(
            {
                "selector": {},
                "parameterNotFoundAction": "Deny",
            },
            binding["spec"]["paramRef"],
        )

    def test_gpu_admission_checks_host_network_and_added_capabilities(self):
        manifest = DEPLOY / "k3s/gpu/admission.yaml"
        policy, _ = kubernetes_yaml.objects(manifest.read_text())
        (condition,) = policy["spec"]["matchConditions"]
        expression = " ".join(condition["expression"].split())
        baseline = (
            "'AUDIT_WRITE', 'CHOWN', 'DAC_OVERRIDE', 'FOWNER', 'FSETID', "
            "'KILL', 'MKNOD', 'NET_BIND_SERVICE', 'SETFCAP', 'SETGID', "
            "'SETPCAP', 'SETUID', 'SYS_CHROOT'"
        )
        capability_check = (
            "c.?securityContext.?capabilities.?add.orValue([]).exists(cap, "
            f"!(cap.upperAscii() in [{baseline}]))"
        )
        self.assertIn("object.spec.?hostNetwork.orValue(false) ||", expression)
        self.assertEqual(expression.count(capability_check), 2)
        self.assertNotIn("hostPort", expression)

    def test_plugin_needs_the_label_and_explicit_uuid(self):
        root = DEPLOY / "k3s/gpu"
        runtime = yaml.safe_load((root / "runtime-class.yaml").read_text())
        daemon = yaml.safe_load((root / "device-plugin.yaml").read_text())
        self.assertEqual(
            "depositarai-gpu-plugin", daemon["metadata"]["namespace"]
        )
        pod = daemon["spec"]["template"]["spec"]
        self.assertEqual(runtime["metadata"]["name"], pod["runtimeClassName"])
        self.assertEqual(runtime["handler"], "nvidia")
        self.assertEqual(
            runtime["scheduling"]["nodeSelector"], pod["nodeSelector"]
        )
        self.assertEqual(
            pod["nodeSelector"], {"depositarai-gpu-handoff": "approved"}
        )
        (plugin,) = pod["containers"]
        self.assertRegex(plugin["image"], r"@sha256:[a-f0-9]{64}$")
        self.assertEqual(plugin["imagePullPolicy"], "Never")
        self.assertFalse(plugin["securityContext"]["privileged"])
        env = {var["name"]: var for var in plugin["env"]}
        for name in (
            "NVIDIA_VISIBLE_DEVICES",
            "DEPOSITARAI_APPROVED_GPU_UUIDS",
        ):
            self.assertEqual(
                env[name]["valueFrom"]["configMapKeyRef"],
                {"name": "depositarai-gpu-handoff", "key": "uuid"},
            )

    def test_plugin_refuses_to_register_an_unapproved_visible_set(self):
        root = DEPLOY / "k3s/gpu/device-plugin.yaml"
        daemon = yaml.safe_load(root.read_text())
        (plugin,) = daemon["spec"]["template"]["spec"]["containers"]
        shell, flag, start = plugin["command"]
        probe = 'fixture_smi() { printf "%s\\n" "$SEEN"; }\n'
        script = probe + start.replace("nvidia-smi ", "fixture_smi ").replace(
            "exec /usr/bin/nvidia-device-plugin", "exit 0"
        )
        uuid = "GPU-12345678-1234-1234-1234-123456789abc"
        four = [uuid.replace("12345678", f"{i:08d}") for i in range(4)]
        for allowed, seen, expected in (
            ("all", uuid, 1),
            ("", "", 1),
            (uuid, "", 1),
            (uuid, f"{uuid}\nGPU-foreign", 1),
            (uuid, uuid, 0),
            (",".join(four), "\n".join(reversed(four)), 0),
            (",".join(four), "\n".join(four[:-1]), 1),
            (",".join(four[:2]), "\n".join(four[:2]), 1),
            (",".join([uuid] * 4), uuid, 1),
        ):
            with self.subTest(allowed=allowed, seen=seen):
                result = subprocess.run(
                    [shell, flag, script],
                    env={
                        "NVIDIA_VISIBLE_DEVICES": "void",
                        "DEPOSITARAI_APPROVED_GPU_UUIDS": allowed,
                        "SEEN": seen,
                    },
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(expected, result.returncode, result.stderr)
