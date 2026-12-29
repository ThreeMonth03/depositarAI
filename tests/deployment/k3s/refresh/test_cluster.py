"""Exercise the cluster calls and the checks of the routed API."""

import json
import os
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from depositarai import eligibility
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import record
from depositarai.transport.http import HTTPResponse, UrllibTransport
from tests.support.private_files import private_text

POD_IP = "10.91.0.11"
KEY = "a" * 64


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.cluster = object.__new__(refresh_cluster.Cluster)
        self.cluster.deadline = float("inf")
        self.release = {"slot": "new", "revision": "a", "manifest": "b"}
        self.service = {
            "metadata": {"uid": "one", "resourceVersion": "4"},
            "spec": {"selector": {record.SLOT: "new"}, "clusterIP": POD_IP},
        }

    def test_only_ready_endpoints_and_pods_count(self):
        endpoints = [
            {
                "conditions": {"ready": ready, "terminating": leaving},
                "targetRef": {"uid": "one"},
                "addresses": [POD_IP],
            }
            for ready, leaving in ((False, False), (True, True), (True, False))
        ]
        self.cluster.get = Mock(
            return_value={"items": [{"endpoints": endpoints}]}
        )
        self.assertEqual([("one", POD_IP)], self.cluster.endpoints(record.API))
        self.cluster.pods = Mock(
            return_value=[ClusterCallTests.pod("one", POD_IP)]
        )
        pod = self.cluster.pods.return_value[0]
        for kind, status in (("Ready", "False"), ("Scheduled", "True")):
            pod["status"]["conditions"] = [{"type": kind, "status": status}]
            with self.assertRaises(ValueError):
                self.cluster.target(self.release)
        pod["status"]["conditions"] = [{"type": "Ready", "status": "True"}]
        self.cluster.pods.return_value.append(pod)
        with self.assertRaises(ValueError):
            self.cluster.target(self.release)

    def test_the_service_must_still_be_the_one_we_checked(self):
        self.cluster.get = Mock(return_value=self.service)
        with self.assertRaises(ValueError):
            self.cluster.service("another")
        self.cluster.call = Mock()
        self.cluster.switch(self.service, "new", "old")
        first, second, third, change, _ = json.loads(
            self.cluster.call.call_args.args[-1]
        )
        self.assertEqual(
            ["one", "4", "new", "old"],
            [op["value"] for op in (first, second, third, change)],
        )

    def test_a_switch_fences_the_old_route_and_keeps_other_annotations(self):
        self.service["metadata"]["annotations"] = {"note": "keep"}
        self.cluster.call = Mock()
        with self.assertRaises(ValueError):
            self.cluster.switch(self.service, "other", "old")
        self.cluster.call.assert_not_called()
        first = self.cluster.switch(self.service, "new", "old")
        second = self.cluster.switch(self.service, "new", "old")
        self.assertNotEqual(first, second)
        *checks, change, fence = json.loads(
            self.cluster.call.call_args.args[-1]
        )
        self.assertEqual(["test"] * 3, [op["op"] for op in checks])
        self.assertEqual("replace", change["op"])
        self.assertEqual(
            {"note": "keep", record.SWITCH: second}, fence["value"]
        )

    def test_both_slots_need_the_same_live_withdrawal_list(self):
        def slot(name, **options):
            mount = {
                "name": "eligibility",
                "mountPath": str(eligibility.CONTAINER_ROOT),
                "readOnly": True,
                **options,
            }
            pod = {
                "containers": [{"volumeMounts": [mount]}],
                "volumes": [
                    {"name": "eligibility", "configMap": {"name": name}}
                ],
            }
            return {"template": {"spec": pod}}

        active = slot("live")
        refresh_cluster.check_withdrawals(active, slot("live"))
        for changed in (
            slot("old"),
            slot("live", readOnly=False),
            slot("live", mountPath="/other"),
            slot("live", subPath="file"),
            slot("live", subPathExpr="file"),
        ):
            with self.assertRaises(ValueError):
                refresh_cluster.check_withdrawals(active, changed)

    def test_an_extra_address_on_either_slice_prevents_confirmation(self):
        endpoint = {
            "conditions": {"ready": True},
            "targetRef": {"uid": "one"},
            "addresses": [POD_IP],
        }
        self.cluster.get = Mock(
            return_value={
                "items": [
                    {"endpoints": [endpoint]},
                    {"endpoints": [{**endpoint, "conditions": {"ready": 1}}]},
                ]
            }
        )
        self.assertEqual(POD_IP, self.cluster.peer(record.API))
        extra = self.cluster.get.return_value["items"][1]["endpoints"][0]
        extra["conditions"]["ready"] = True
        with self.assertRaises(ValueError):
            self.cluster.peer(record.API)
        extra["conditions"]["ready"] = False
        endpoint["addresses"].append("192.0.2.1")
        with self.assertRaises(ValueError):
            self.cluster.peer(record.API)

    def test_a_stale_route_is_retried_only_after_the_old_pod_leaves(self):
        target = ("one", POD_IP)
        self.cluster.target = Mock(return_value=target)
        self.cluster.service = Mock(return_value=self.service)
        self.cluster.endpoints = Mock(
            side_effect=[
                [target, ("old", "192.0.2.1")],
                [target],
                [target],
            ]
        )
        self.cluster.probe_routed = Mock(side_effect=[ValueError, None])
        with patch.object(refresh_cluster.time, "sleep"):
            self.cluster.verify_route(self.release, "one")
        self.assertEqual(3, self.cluster.endpoints.call_count)
        self.assertEqual(2, self.cluster.probe_routed.call_count)

    def test_a_routed_version_needs_readiness_too(self):
        self.cluster.key = KEY
        self.cluster.api_get = Mock(return_value={})
        self.cluster.verify_ready = Mock(side_effect=ValueError)
        with (
            patch.object(
                refresh_cluster,
                "read_routed_version",
                return_value=refresh_cluster.version_fields(self.release),
            ),
            self.assertRaises(ValueError),
        ):
            self.cluster.probe_routed(POD_IP, self.release)

    def test_only_a_busy_api_can_retry_a_failed_readiness_check(self):
        self.cluster.version = Mock(
            return_value=refresh_cluster.version_fields(self.release)
        )
        self.cluster.verify_ready = Mock()
        self.cluster.api_get = Mock(
            side_effect=[refresh_cluster.APIStatusError(503), {}]
        )
        with patch.object(refresh_cluster.time, "sleep"):
            self.cluster.probe(POD_IP, self.release)
        self.cluster.verify_ready.assert_called_once_with({}, self.release)

    def test_a_ready_answer_cannot_confirm_a_changed_route(self):
        self.cluster.target = Mock(return_value=("one", POD_IP))
        self.cluster.endpoints = Mock(return_value=[("one", POD_IP)])
        self.cluster.probe_routed = Mock()
        other = {
            "spec": {"selector": {record.SLOT: "old"}, "clusterIP": POD_IP}
        }
        for before, after in ((other, self.service), (self.service, other)):
            self.cluster.service = Mock(side_effect=[before, after])
            with self.assertRaises(ValueError):
                self.cluster.verify_route(self.release, "one")

    def test_a_route_needs_the_target_pod_and_time_to_commit(self):
        self.cluster.target = Mock(return_value=("one", POD_IP))
        self.cluster.service = Mock(return_value=self.service)
        self.cluster.probe_routed = Mock()
        self.cluster.endpoints = Mock(side_effect=[[], [("one", POD_IP)]])
        self.cluster.deadline = float("inf")
        with patch.object(
            refresh_cluster.time, "sleep", side_effect=[None, AssertionError]
        ):
            self.cluster.verify_route(self.release, "one")
        self.assertEqual(2, self.cluster.endpoints.call_count)
        self.cluster.probe_routed.assert_called_once()
        self.cluster.deadline = 0
        self.cluster.endpoints.side_effect = None
        self.cluster.endpoints.return_value = [("one", POD_IP)]
        with self.assertRaises(TimeoutError):
            self.cluster.verify_route(self.release, "one")

    def test_the_service_must_answer_for_the_selected_manifest(self):
        self.cluster.key = "fixture"
        self.cluster.api_get = Mock(return_value={})
        self.cluster.verify_ready = Mock()
        with (
            patch.object(
                refresh_cluster, "read_routed_version", return_value={}
            ),
            self.assertRaises(ValueError),
        ):
            self.cluster.probe_routed(POD_IP, self.release)
        self.cluster.api_get.assert_not_called()

    def test_a_probe_needs_the_right_version_and_a_ready_reply(self):
        self.cluster.version = Mock(return_value={})
        self.cluster.api_get = Mock(return_value={})
        self.cluster.verify_ready = Mock(side_effect=ValueError)
        with self.assertRaises(ValueError):
            self.cluster.probe(POD_IP, self.release)
        self.cluster.api_get.assert_not_called()
        self.cluster.version.return_value = refresh_cluster.version_fields(
            self.release
        )
        with self.assertRaises(ValueError):
            self.cluster.probe(POD_IP, self.release)
        self.cluster.verify_ready.side_effect = None
        self.cluster.api_get.side_effect = [
            refresh_cluster.APIStatusError(503),
            {},
        ]
        with self.assertRaises(refresh_cluster.APIStatusError):
            self.cluster.probe(POD_IP, self.release, retry=False)
        self.cluster.api_get.side_effect = None
        self.cluster.deadline = 0
        with self.assertRaises(TimeoutError):
            self.cluster.probe(POD_IP, self.release)


class ClusterCallTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        key = private_text(root / "key", KEY)
        self.pods_path = root / "pods.json"
        kubectl = root / "kubectl"
        fixture = Path(__file__).parents[1] / "fixtures/refresh_kubectl.sh"
        shutil.copyfile(fixture, kubectl)
        kubectl.chmod(0o700)
        self.enterContext(patch.dict(os.environ, PATH=f"{root}:{os.defpath}"))
        config = {"api_key": str(key), "kubeconfig": "fixture"}
        self.cluster = refresh_cluster.Cluster(config, time.monotonic() + 10)

    def test_reads_and_writes_json(self):
        body = {"name": "目錄"}
        self.assertEqual(self.cluster.get("service", "fixture"), body)
        self.assertEqual(
            self.cluster.call("create", "-f", "-", "-o", "json", body=body),
            body,
        )
        self.assertIsNone(self.cluster.call("rollout", "status"))

    def test_preserves_subprocess_failure(self):
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.cluster.call("delete", "service", "fixture")
        self.assertEqual(error.exception.returncode, 1)
        self.assertEqual(error.exception.stderr, b"kubectl failed")
        self.assertEqual(error.exception.kubectl_subcommand, "delete")

    def test_only_optional_objects_can_return_no_json(self):
        with patch.object(refresh_cluster.subprocess, "run") as run:
            run.return_value.stdout = b""
            self.assertIsNone(
                self.cluster.call(
                    "get", "deployment", "--ignore-not-found", "-o", "json"
                )
            )
            with self.assertRaises(ValueError):
                self.cluster.call("get", "deployment", "-o", "json")

    def test_rollout_reserves_time_for_kubectl_and_identifies_failure(self):
        failed = subprocess.CalledProcessError(1, "fixture")
        with (
            patch.object(
                refresh_cluster.subprocess, "run", side_effect=failed
            ) as run,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            self.cluster.deadline = float("inf")
            self.cluster.call(
                "rollout",
                "status",
                "deployment/fixture",
                timeout=30,
                kubectl_timeout_margin=5,
            )
        self.assertIn("--timeout=25s", run.call_args.args[0])
        self.assertEqual(vars(failed)["kubectl_subcommand"], "rollout status")

    def test_a_deployment_is_created_under_its_slot_name(self):
        with patch.object(self.cluster, "call") as call:
            self.cluster.create("Deployment", "new", spec={})
        body = call.call_args.kwargs["body"]
        self.assertEqual("apps/v1", body["apiVersion"])
        self.assertEqual("new", body["metadata"]["name"])

    def test_only_a_successful_authenticated_api_reply_counts(self):
        url = f"http://{POD_IP}:8000/readyz"
        reply = HTTPResponse(403, (), b"{}", url)
        with (
            patch.object(UrllibTransport, "send", return_value=reply) as send,
            self.assertRaises(refresh_cluster.APIStatusError),
        ):
            self.cluster.api_get(POD_IP, "/readyz")
        request = send.call_args.args[0]
        self.assertIn(("Authorization", "Bearer " + KEY), request.headers)
        self.assertEqual(2 * 1024**2, send.call_args.kwargs["max_bytes"])

    def test_a_search_has_a_larger_request_budget_than_a_probe(self):
        self.cluster.deadline = float("inf")
        with (
            patch.object(
                self.cluster,
                "get",
                return_value={"spec": {"clusterIP": POD_IP}},
            ),
            patch.object(UrllibTransport, "send") as send,
        ):
            send.side_effect = [
                HTTPResponse(200, (), b"{}", f"http://{POD_IP}:8000/readyz"),
                HTTPResponse(
                    200, (), b"{}", f"http://{POD_IP}:8000/v1/explain-search"
                ),
            ]
            self.cluster.api_get(POD_IP, "/readyz")
            self.cluster.explain_search({})
        probe, search = send.call_args_list
        self.assertLess(probe.kwargs["timeout"], search.kwargs["timeout"])

    def test_expired_deadline_stops_before_kubectl(self):
        self.cluster.deadline = time.monotonic()
        with patch.object(refresh_cluster.subprocess, "run") as run:
            with self.assertRaisesRegex(
                TimeoutError, "^k3s_refresh_deadline$"
            ):
                self.cluster.call(
                    "rollout",
                    "status",
                    "deployment/fixture",
                    kubectl_timeout_margin=5,
                )
        run.assert_not_called()

    @staticmethod
    def pod(uid, address, *, terminating=False):
        metadata = {"name": f"conversation-api-{uid}", "uid": uid}
        if terminating:
            metadata["deletionTimestamp"] = "2026-12-16T00:00:00Z"
        return {
            "metadata": metadata,
            "status": {
                "podIP": address,
                "conditions": [{"type": "Ready", "status": "True"}],
            },
        }

    def set_pods(self, *pods):
        self.pods_path.write_text(json.dumps({"items": pods}))

    def test_target_ignores_terminating_pod(self):
        self.set_pods(
            self.pod("old", "192.0.2.10", terminating=True),
            self.pod("new", "192.0.2.11"),
        )
        self.assertEqual(
            self.cluster.target({"slot": "seed"}), ("new", "192.0.2.11")
        )

    def test_terminating_endpoints_are_not_routable(self):
        endpoint = {
            "targetRef": {"uid": "old"},
            "addresses": ["192.0.2.10"],
            "conditions": {"ready": True, "terminating": True},
        }
        with patch.object(
            self.cluster,
            "get",
            return_value={"items": [{"endpoints": [endpoint]}]},
        ):
            self.assertEqual([], self.cluster.endpoints(record.API))

    def test_a_reply_from_another_address_cannot_prove_readiness(self):
        reply = HTTPResponse(200, (), b"{}", "http://example.test/readyz")
        with (
            patch.object(UrllibTransport, "send", return_value=reply),
            self.assertRaisesRegex(ValueError, "verification_failed"),
        ):
            self.cluster.api_get("192.0.2.10", "/readyz")

    def test_get_rejects_non_object_output(self):
        for raw in ("null", "[]", '"unexpected"'):
            with self.subTest(raw=raw):
                self.pods_path.write_text(raw)
                with self.assertRaisesRegex(
                    ValueError, "^k3s_refresh_resource_response_invalid$"
                ):
                    self.cluster.get("pods")

    def test_only_a_reranker_that_is_off_can_be_missing(self):
        for value, missing in (("1", False), ("0", True)):
            env = [{"name": "SEARCH_API_RERANK_ENABLED", "value": value}]
            pod = {"spec": {"containers": [{"name": "api", "env": env}]}}
            answers = {"ready": True, "documents": 5}, {"reranker_ready": True}
            good, wrong = answers[0], answers[0] | answers[1]
            if not missing:
                good, wrong = wrong, good
            with (
                self.subTest(value=value),
                patch.object(
                    self.cluster,
                    "get",
                    return_value={"spec": {"template": pod}},
                ),
            ):
                release = {"slot": "seed", "documents": 5}
                self.cluster.verify_ready(good, release)
                with self.assertRaisesRegex(ValueError, "readiness"):
                    self.cluster.verify_ready(wrong, release)

    def test_target_rejects_two_live_pods(self):
        self.set_pods(
            self.pod("first", "192.0.2.10"),
            self.pod("second", "192.0.2.11"),
        )
        with self.assertRaisesRegex(
            ValueError, "^k3s_refresh_verification_failed$"
        ):
            self.cluster.target({"slot": "seed"})

    def test_target_rejects_zero_live_pods(self):
        terminating = self.pod("old", "192.0.2.10", terminating=True)
        for pods in ((), (terminating,)):
            with self.subTest(pod_count=len(pods)):
                self.set_pods(*pods)
                with self.assertRaisesRegex(
                    ValueError, "^k3s_refresh_verification_failed$"
                ):
                    self.cluster.target({"slot": "seed"})
