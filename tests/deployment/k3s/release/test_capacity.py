"""Exercise release scheduler admission with synthetic node and Pod JSON."""

import unittest

from depositarai.operations.deployment.release.capacity import (
    evaluate_capacity,
)

NON_SURGING_STRATEGIES = (
    {"type": "Recreate"},
    {"rollingUpdate": {"maxSurge": 0}},
    {"rollingUpdate": {"maxSurge": "0%"}},
)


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


def scheduled_pod(requests, owner):
    return {
        "metadata": {
            "namespace": "fixture",
            "ownerReferences": [
                {"kind": "ReplicaSet", "uid": owner, "controller": True}
            ],
        },
        "spec": {
            **deployment_spec(requests)["template"]["spec"],
            "nodeName": "fixture",
        },
        "status": {"phase": "Running"},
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
        self.live = {
            name: {"spec": dict(spec)}
            for name, spec in self.deployments.items()
        }

    def evaluate(self, *pods, owners=None, scale_down_only=()):
        return evaluate_capacity(
            self.nodes,
            {"items": [self.pod, *pods]},
            "fixture",
            self.deployments,
            self.live,
            replica_set_deployments=owners,
            scale_down_only=scale_down_only,
        )

    def test_capacity_at_threshold(self):
        result = self.evaluate()
        self.assertEqual("ok", result["capacity_preflight"])
        self.assertEqual(2100, result["free_cpu_m"])
        self.assertEqual(2048, result["free_memory_mi"])
        self.assertEqual(2100, result["required_cpu_m"])
        self.assertEqual(2048, result["required_memory_mi"])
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

    def test_live_pod_overhead_and_allocations_consume_headroom(self):
        self.pod["spec"]["overhead"] = {"memory": "1Mi"}
        self.pod["status"]["containerStatuses"] = [
            {"name": "api", "allocatedResources": {"cpu": "1901m"}}
        ]
        self.assertEqual(["cpu", "memory"], self.evaluate()["reasons"])

    def test_low_memory(self):
        self.nodes["items"][0]["status"]["allocatable"]["memory"] = "8191Mi"
        self.assertEqual(["memory"], self.evaluate()["reasons"])

    def test_routine_release_uses_largest_surge(self):
        self.nodes["items"][0]["status"]["allocatable"]["cpu"] = "4825m"
        spec = deployment_spec({"cpu": "250m", "memory": "64Mi"})
        self.deployments["web-nginx"] = spec
        self.live["web-nginx"] = {"spec": spec}
        result = self.evaluate()
        self.assertEqual("ok", result["capacity_preflight"])
        self.assertEqual(2925, result["free_cpu_m"])
        self.assertEqual(2100, result["required_cpu_m"])

    def test_growing_non_surging_rollouts_require_the_request_delta(self):
        old = {"cpu": "1", "memory": "1Gi"}
        incumbent = scheduled_pod(old, "api")
        self.live = {"api": {"spec": deployment_spec(old)}}
        for strategy in NON_SURGING_STRATEGIES:
            with self.subTest(strategy=strategy):
                self.deployments = {
                    "api": deployment_spec(
                        {"cpu": "2200m", "memory": "2304Mi"}, strategy=strategy
                    )
                }
                allocatable = self.nodes["items"][0]["status"]["allocatable"]
                allocatable.update(cpu="4", memory="8Gi")
                result = self.evaluate(incumbent)
                self.assertEqual("refused", result["capacity_preflight"])
                self.assertEqual(["cpu", "memory"], result["reasons"])
                self.assertEqual(
                    {"deployment": "api", "cpu_m": 1200, "memory_mi": 1280},
                    result["largest_cpu_surge"],
                )
                allocatable.update(cpu="4200m", memory="8448Mi")
                self.assertEqual(
                    "ok", self.evaluate(incumbent)["capacity_preflight"]
                )

    def test_two_recreate_replacements_must_fit_together(self):
        old = {"cpu": "1", "memory": "1Gi"}
        new = {"cpu": "2", "memory": "2Gi"}
        names = ("api", "web")
        self.live = {name: {"spec": deployment_spec(old)} for name in names}
        desired = {
            name: deployment_spec(new, strategy={"type": "Recreate"})
            for name in names
        }
        pods = [scheduled_pod(old, name) for name in names]
        self.nodes["items"][0]["status"]["allocatable"].update(
            cpu="5", memory="9Gi"
        )
        for name in names:
            with self.subTest(name=name):
                self.deployments = {name: desired[name]}
                self.assertEqual(
                    "ok", self.evaluate(*pods)["capacity_preflight"]
                )

        self.deployments = desired
        result = self.evaluate(*pods)
        self.assertEqual(["cpu", "memory"], result["reasons"])
        self.assertEqual(2100, result["required_cpu_m"])
        self.assertEqual(2048, result["required_memory_mi"])

    def test_final_requests_must_fit_after_credited_scale_down(self):
        old = {"cpu": "1", "memory": "1Gi"}
        new = {"cpu": "3", "memory": "3Gi"}
        retired = {"cpu": "500m", "memory": "512Mi"}
        names = ("api", "web")
        self.live = {name: {"spec": deployment_spec(old)} for name in names}
        self.live["retired"] = {"spec": deployment_spec(retired)}
        pods = [scheduled_pod(old, name) for name in names]
        pods.append(scheduled_pod(retired, "retired-rs"))
        allocatable = self.nodes["items"][0]["status"]["allocatable"]
        # The two desired Pods and the unrelated Pod need 7900m and 12Gi.
        for strategy in ({"type": "Recreate"}, {"type": "RollingUpdate"}):
            self.deployments = {
                name: deployment_spec(new, strategy=strategy) for name in names
            }
            self.deployments["retired"] = deployment_spec(retired, replicas=0)
            for cpu, memory, reasons in (
                ("7899m", "12Gi", ["cpu"]),
                ("8", "12287Mi", ["memory"]),
                ("8", "12Gi", []),
            ):
                with self.subTest(strategy=strategy, cpu=cpu, memory=memory):
                    allocatable.update(cpu=cpu, memory=memory)
                    result = self.evaluate(
                        *pods, owners={"retired-rs": "retired"}
                    )
                    self.assertEqual(reasons, result["reasons"])
                    self.assertEqual(4100, result["required_cpu_m"])
                    self.assertEqual(4096, result["required_memory_mi"])
                    self.assertEqual(500, result["scale_down_credit_cpu_m"])
                    self.assertEqual(
                        512, result["scale_down_credit_memory_mi"]
                    )

    def test_equal_and_shrinking_recreate_rollouts_need_no_headroom(self):
        old = {"cpu": "1", "memory": "1Gi"}
        incumbent = scheduled_pod(old, "api")
        self.live = {"api": {"spec": deployment_spec(old)}}
        self.nodes["items"][0]["status"]["allocatable"].update(
            cpu="2900m", memory="7Gi"
        )
        for requests in (old, {"cpu": "500m", "memory": "512Mi"}):
            with self.subTest(requests=requests):
                self.deployments = {
                    "api": deployment_spec(
                        requests, strategy={"type": "Recreate"}
                    )
                }
                result = self.evaluate(incumbent)
                self.assertEqual([], result["reasons"])
                self.assertIsNone(result["largest_cpu_surge"])
                self.assertIsNone(result["largest_memory_surge"])

    def test_growth_counts_each_added_replica_with_or_without_incumbents(self):
        self.nodes["items"][0]["status"]["allocatable"].update(
            cpu="4", memory="8Gi"
        )
        for incumbents, old_request, total in (
            (0, 1200, 2400),
            (1, 1200, 2400),
            (2, 800, 3200),
        ):
            with self.subTest(incumbents=incumbents, old_request=old_request):
                requests = {"cpu": "1200m", "memory": "1200Mi"}
                self.live = {
                    "api": {
                        "spec": deployment_spec(
                            {
                                "cpu": f"{old_request}m",
                                "memory": f"{old_request}Mi",
                            },
                            replicas=incumbents,
                        )
                    }
                }
                self.deployments = {
                    "api": deployment_spec(
                        requests,
                        replicas=incumbents + 2,
                        strategy={"type": "Recreate"},
                    )
                }
                result = self.evaluate()
                self.assertEqual(["cpu", "memory"], result["reasons"])
                self.assertEqual(
                    {"deployment": "api", "cpu_m": total, "memory_mi": total},
                    result["largest_cpu_surge"],
                )

    def test_partial_scale_down_credits_minimum_actual_pod_requests(self):
        self.nodes["items"][0]["status"]["allocatable"].update(
            cpu="4", memory="8Gi"
        )
        self.deployments["conversation-api"]["replicas"] = 1
        self.live["conversation-api"]["spec"]["replicas"] = 3
        pods = [
            scheduled_pod({"cpu": cpu, "memory": memory}, owner)
            for cpu, memory, owner in (
                ("200m", "1024Mi", "api-old"),
                ("500m", "256Mi", "api-new"),
                ("750m", "512Mi", "api-new"),
            )
        ]
        result = self.evaluate(
            *pods,
            owners=dict.fromkeys(("api-old", "api-new"), "conversation-api"),
            scale_down_only={"conversation-api"},
        )
        self.assertEqual([], result["reasons"])
        self.assertEqual(650, result["free_cpu_m"])
        self.assertEqual(256, result["free_memory_mi"])
        self.assertEqual(700, result["scale_down_credit_cpu_m"])
        self.assertEqual(768, result["scale_down_credit_memory_mi"])

    def test_scale_down_credit_excludes_unrelated_and_unscheduled_pods(self):
        self.deployments["conversation-api"]["replicas"] = 0
        self.live["unplanned"] = {"spec": deployment_spec({})}
        requests = {"cpu": "50m", "memory": "80Mi"}
        other_namespace = scheduled_pod(requests, "api")
        other_namespace["metadata"]["namespace"] = "other"
        other_node = scheduled_pod(requests, "api")
        other_node["spec"]["nodeName"] = "elsewhere"
        terminal = scheduled_pod(requests, "api")
        terminal["status"]["phase"] = "Succeeded"
        terminating = scheduled_pod(requests, "api")
        terminating["metadata"]["deletionTimestamp"] = "2026-12-21T00:00:00Z"
        unrelated = scheduled_pod(requests, "api")
        unrelated["metadata"]["ownerReferences"][0]["controller"] = False
        result = self.evaluate(
            unrelated,
            scheduled_pod(requests, "api"),
            scheduled_pod(requests, "standby"),
            scheduled_pod(requests, "orphan"),
            other_namespace,
            other_node,
            terminal,
            terminating,
            owners={"api": "conversation-api", "standby": "unplanned"},
        )
        self.assertEqual(50, result["scale_down_credit_cpu_m"])
        self.assertEqual(80, result["scale_down_credit_memory_mi"])

    def test_memory_dominant_deployment(self):
        self.nodes["items"][0]["status"]["allocatable"].update(
            cpu="6", memory="12Gi"
        )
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
        requests = {"nvidia.com/gpu": "1"}
        self.live["reranker"] = {"spec": deployment_spec(requests)}
        for strategy, reasons in (
            ({}, ["gpu_surge"]),
            ({"type": "Recreate"}, []),
            ({"rollingUpdate": {"maxSurge": "0%"}}, []),
        ):
            with self.subTest(strategy=strategy):
                self.deployments["reranker"] = deployment_spec(
                    requests, strategy=strategy
                )
                self.assertEqual(reasons, self.evaluate()["reasons"])

    def test_recreate_gpu_growth_requires_only_the_gpu_delta(self):
        old = {"nvidia.com/gpu": "1"}
        incumbent = scheduled_pod(old, "reranker")
        self.live = {"reranker": {"spec": deployment_spec(old)}}
        self.deployments = {
            "reranker": deployment_spec(
                {"nvidia.com/gpu": "2"}, strategy={"type": "Recreate"}
            )
        }
        allocatable = self.nodes["items"][0]["status"]["allocatable"]
        allocatable.update({"cpu": "1900m", "nvidia.com/gpu": "1"})
        result = self.evaluate(incumbent)
        self.assertEqual(["gpu_capacity"], result["reasons"])
        self.assertEqual(1, result["additional_gpu"])
        self.assertEqual([], result["gpu_surge_deployments"])
        allocatable["nvidia.com/gpu"] = "2"
        self.assertEqual([], self.evaluate(incumbent)["reasons"])

    def test_largest_explicit_or_percent_surge_at_target_replica_count(self):
        self.deployments = {
            name: deployment_spec(
                {"cpu": "500m", "memory": "128Mi"},
                replicas=5,
                strategy={"rollingUpdate": {"maxSurge": surge}},
            )
            for name, surge in (("edge", 3), ("web", "25%"))
        }
        self.live = {
            name: {"spec": spec} for name, spec in self.deployments.items()
        }
        result = self.evaluate()
        self.assertEqual(1600, result["required_cpu_m"])
        self.assertEqual(384, result["required_memory_mi"])

    def test_recreate_gpu_scale_from_zero_needs_a_free_gpu(self):
        self.live["reranker"] = {"spec": deployment_spec({}, replicas=0)}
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

    def test_scale_down_does_not_credit_gpu_capacity(self):
        self.deployments["conversation-api"]["replicas"] = 0
        requests = {"nvidia.com/gpu": "1"}
        self.deployments["candidate"] = deployment_spec(requests)
        self.nodes["items"][0]["status"]["allocatable"].update(requests)
        result = self.evaluate(
            scheduled_pod(requests, "api"), owners={"api": "conversation-api"}
        )
        self.assertEqual(["gpu_capacity"], result["reasons"])
