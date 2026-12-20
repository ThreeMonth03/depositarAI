"""Exercise release scheduler admission with synthetic node and Pod JSON."""

import unittest

from search.operations.deployment.k3s_capacity import evaluate_capacity


def deployment_spec(requests, **fields):
    return {
        "template": {
            "metadata": {},
            "spec": {
                "containers": [
                    {
                        "name": "api",
                        "resources": {
                            "requests": requests,
                        },
                    }
                ],
            },
        },
        **fields,
    }


class CapacityTests(unittest.TestCase):
    def setUp(self):
        allocatable = {"cpu": "4", "memory": "8Gi"}
        node = {
            "metadata": {"name": "fixture"},
            "status": {"allocatable": allocatable},
        }
        self.nodes = {"items": [node]}
        requests = {"cpu": "1900m", "memory": "6Gi"}
        pod = deployment_spec(requests)["template"]["spec"]
        self.pod = {
            "metadata": {"namespace": "other"},
            "spec": {**pod, "nodeName": "fixture"},
            "status": {"phase": "Running"},
        }
        self.deployments = {
            "conversation-api": deployment_spec({"cpu": "2", "memory": "2Gi"}),
            "web": deployment_spec({"cpu": "1", "memory": "512Mi"}),
        }
        self.live_replicas = dict.fromkeys(self.deployments, 1)

    def evaluate(self, *pods):
        return evaluate_capacity(
            self.nodes,
            {"items": [self.pod, *pods]},
            "fixture",
            self.deployments,
            self.live_replicas,
        )

    def test_capacity_at_threshold(self):
        result = self.evaluate()
        self.assertEqual("ok", result["capacity_preflight"])
        self.assertEqual(2100, result["free_cpu_m"])
        self.assertEqual(2048, result["free_memory_mi"])
        self.assertEqual(
            {
                "deployment": "conversation-api",
                "cpu_m": 2000,
                "memory_mi": 2048,
            },
            result["largest_cpu_surge"],
        )

    def test_low_cpu(self):
        self.nodes["items"][0]["status"]["allocatable"]["cpu"] = "3999m"
        self.assertEqual(["cpu"], self.evaluate()["reasons"])

    def test_low_memory(self):
        self.nodes["items"][0]["status"]["allocatable"]["memory"] = "8191Mi"
        self.assertEqual(["memory"], self.evaluate()["reasons"])

    def test_memory_dominant_deployment(self):
        self.nodes["items"][0]["status"]["allocatable"]["memory"] = "12Gi"
        self.deployments["embedding"] = deployment_spec(
            {"cpu": "1", "memory": "8Gi"}
        )
        result = self.evaluate()
        self.assertEqual(["memory"], result["reasons"])
        self.assertEqual(
            "conversation-api", result["largest_cpu_surge"]["deployment"]
        )
        self.assertEqual(
            {"deployment": "embedding", "cpu_m": 1000, "memory_mi": 8192},
            result["largest_memory_surge"],
        )

    def test_init_and_restartable_sidecar_requests(self):
        row = deployment_spec({"cpu": "1", "memory": "700Mi"})
        row["template"]["spec"]["initContainers"] = [
            {
                "name": "sidecar",
                "restartPolicy": "Always",
                "resources": {"requests": {"cpu": "200m", "memory": "50Mi"}},
            },
            {
                "name": "init",
                "resources": {"requests": {"cpu": "1500m", "memory": "500Mi"}},
            },
        ]
        self.deployments = {"api": row}
        result = self.evaluate()
        self.assertEqual(
            {"deployment": "api", "cpu_m": 1700, "memory_mi": 750},
            result["largest_cpu_surge"],
        )

    def test_terminal_pods_do_not_consume_requests(self):
        for phase in ("Succeeded", "Failed"):
            with self.subTest(phase=phase):
                pod = {**self.pod, "status": {"phase": phase}}
                self.assertEqual(self.evaluate(), self.evaluate(pod))

    def test_other_node_pod_does_not_consume_requests(self):
        pod = {
            **self.pod,
            "spec": {**self.pod["spec"], "nodeName": "elsewhere"},
        }
        self.assertEqual(self.evaluate(), self.evaluate(pod))

    def test_pending_in_other_namespace_does_not_block_by_phase(self):
        pending = {
            **self.pod,
            "spec": {**self.pod["spec"], "nodeName": ""},
            "status": {"phase": "Pending"},
        }
        self.assertEqual(self.evaluate(), self.evaluate(pending))
        pending["spec"]["nodeName"] = "fixture"
        result = self.evaluate(pending)
        self.assertEqual(["cpu", "memory"], result["reasons"])
        self.assertEqual(0, result["pending_pods"])

    def test_pending_in_release_namespace(self):
        pending = {
            "metadata": {"namespace": "fixture"},
            "spec": {},
            "status": {"phase": "Pending"},
        }
        self.assertEqual(["pending_pods"], self.evaluate(pending)["reasons"])

    def test_gpu_surge(self):
        self.live_replicas["reranker"] = 1
        for strategy, reasons in (
            ({}, ["gpu_surge"]),
            ({"type": "Recreate"}, []),
            ({"rollingUpdate": {"maxSurge": "0%"}}, []),
        ):
            with self.subTest(strategy=strategy):
                self.deployments["reranker"] = deployment_spec(
                    {"nvidia.com/gpu": "1"}, strategy=strategy
                )
                self.assertEqual(reasons, self.evaluate()["reasons"])

    def test_recreate_gpu_scale_from_zero_needs_a_free_gpu(self):
        self.live_replicas["reranker"] = 0
        self.deployments["reranker"] = deployment_spec(
            {"nvidia.com/gpu": "1"}, strategy={"type": "Recreate"}
        )
        allocatable = self.nodes["items"][0]["status"]["allocatable"]
        allocatable["nvidia.com/gpu"] = "1"
        self.assertEqual([], self.evaluate()["reasons"])
        self.pod["spec"]["containers"][0]["resources"]["requests"][
            "nvidia.com/gpu"
        ] = "1"
        result = self.evaluate()
        self.assertEqual(0, result["free_gpu"])
        self.assertEqual(["gpu_capacity"], result["reasons"])
