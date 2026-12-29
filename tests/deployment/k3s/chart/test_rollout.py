"""Pods end their work before they stop, and only changed ones restart."""

import json
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from unittest.mock import Mock, patch

import yaml

from depositarai.operations.deployment.release import commands, preflight
from depositarai.operations.deployment.release import run as release
from depositarai.operations.shared import kubernetes_yaml

from .drain import (
    SERVING,
    assert_pod_drains,
    assert_rolling_deployment,
    drained_deployments,
)
from .render import (
    GPU_MODELS,
    LISTENER,
    NAMESPACE,
    RenderedChart,
    helm,
    render,
    validate,
)


class RestartTests(RenderedChart):
    def test_only_rolling_serving_deployments_drain(self):
        rolling, recreated = drained_deployments(self, self.objects)
        self.assertEqual(SERVING, rolling)
        self.assertEqual(GPU_MODELS | {"public-edge"}, recreated)

    def test_helm_restart_nonce_changes_only_the_target_pod_template(self):
        for nonce in ("001", "002"):
            with self.subTest(nonce=nonce):
                render = helm("--set-string", f"restartNonce.web={nonce}")
                self.assertEqual(0, render.returncode, render.stderr)
                validated = validate(render.stdout)
                self.assertEqual(0, validated.returncode, validated.stderr)
                objects = list(kubernetes_yaml.objects(render.stdout))
                [web] = [
                    obj
                    for obj in objects
                    if obj["kind"] == "Deployment"
                    and obj["metadata"]["name"] == "web"
                ]
                metadata = web["spec"]["template"]["metadata"]
                self.assertEqual(
                    {"io.depositar.ai/restart-nonce": nonce},
                    metadata.pop("annotations"),
                )
                self.assertEqual(self.objects, objects)

    def test_restart_nonce_rejects_non_deployments(self):
        for name in (
            "opensearch-search",
            "missing-deployment",
            "frontMachineListener",  # Without a listener, there is none.
        ):
            with self.subTest(name=name):
                result = helm("--set-string", f"restartNonce.{name}=fixture")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(
                    "The listener is called frontMachineListener here.",
                    result.stderr,
                )


class RolloutTests(unittest.TestCase):
    def test_serving_deployments_and_refresh_slots_have_time_to_drain(self):
        from depositarai.operations.deployment.refresh import candidate

        result = helm("--set-string", "refresh.slot=0123456789abcdef")
        self.assertEqual(0, result.returncode, result.stderr)
        objects = list(kubernetes_yaml.objects(result.stdout))
        rolling, recreated = drained_deployments(self, objects)
        self.assertEqual(SERVING, rolling)
        self.assertEqual(GPU_MODELS | {"public-edge"}, recreated)
        seed = next(
            obj
            for obj in objects
            if obj["kind"] == "Deployment"
            and obj["metadata"]["name"] == "conversation-api"
        )
        cluster = Mock(key="fixture")
        cluster.get.return_value = seed
        active = {"slot": "first"}
        for slot in ("0123456789abcdef", "fedcba9876543210"):
            candidate.deploy(
                cluster,
                "catalog",
                active,
                {"slot": slot, "bundle_id": "a" * 64, "manifest": "b" * 64},
                {},
                "fixture",
            )
            args, fields = cluster.create.call_args
            self.assertEqual(("Deployment", f"conversation-api-{slot}"), args)
            deployment = fields["spec"]
            assert_pod_drains(self, deployment["template"]["spec"])
            cluster.get.return_value = {"spec": deployment}
            active = {"slot": slot}

    def test_refresh_slot_routes_to_one_generation_without_changing_seed(self):
        result = helm("--set-string", "refresh.slot=0123456789abcdef")
        self.assertEqual(0, result.returncode, result.stderr)
        api = {
            item["kind"]: item["spec"]
            for item in kubernetes_yaml.objects(result.stdout)
            if item and item["metadata"]["name"] == "conversation-api"
        }
        key = "depositarai-catalog-slot"
        seed = api["Deployment"]
        self.assertEqual("first", seed["selector"]["matchLabels"][key])
        self.assertEqual("first", seed["template"]["metadata"]["labels"][key])
        self.assertEqual("0123456789abcdef", api["Service"]["selector"][key])

    def test_refresh_slot_release_only_changes_seed_replicas(self):
        def api_objects(slot):
            result = helm(
                "--set-string",
                f"refresh.slot={slot}",
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return {
                row["kind"]: row
                for row in kubernetes_yaml.objects(result.stdout)
                if row and row["metadata"]["name"] == "conversation-api"
            }

        slot = "0123456789012345"
        seed = api_objects("first")
        promoted = api_objects(slot)
        key = "depositarai-catalog-slot"
        self.assertEqual(slot, promoted["Service"]["spec"]["selector"][key])
        self.assertEqual(1, seed["Deployment"]["spec"].pop("replicas"))
        self.assertEqual(0, promoted["Deployment"]["spec"].pop("replicas"))
        self.assertEqual(seed["Deployment"], promoted["Deployment"])
        spec = promoted["Deployment"]["spec"]
        self.assertEqual("first", spec["selector"]["matchLabels"][key])
        [api] = spec["template"]["spec"]["containers"]
        self.assertEqual(
            {"cpu": "2", "memory": "2Gi"}, api["resources"]["requests"]
        )

    def test_listener_and_edge_input_checksums_roll_only_the_consumer(self):
        def deployments(manifest):
            return commands._deployments(
                preflight.release_workloads(manifest, NAMESPACE)
            )

        settings = (
            "--set",
            "countryCollector.namespace=fixture,countryCollector.release=fixture,"
            "countryCollector.entrySettings=fixture-country-entry",
        )
        base = deployments(render(*LISTENER, *settings))
        runner = release.Release("fixture", NAMESPACE, "")
        versions = {}
        original = deepcopy(base)
        metadata_output = (
            'jsonpath={.metadata.uid}{" "}{.metadata.resourceVersion}'
            '{" "}{.immutable}'
        )
        with patch.object(
            runner,
            "kube",
            side_effect=lambda _action, kind, name, *_args, **_kwargs: (
                f"{kind}-{name} {versions.get((kind, name), 1)}".encode()
            ),
        ) as kube:
            options = runner.pin_input_checksums(original)
            references = {
                (args[1], args[2]) for args, _ in kube.call_args_list
            }
            self.assertIn(("configmap", "fixture-country-entry"), references)
            self.assertEqual(
                original,
                deployments(render(*LISTENER, *settings, *options)),
            )
            unchanged = deepcopy(base)
            self.assertEqual(options, runner.pin_input_checksums(unchanged))
            self.assertEqual(original, unchanged)
            switch = ("configmap", "test-entry-mode")
            self.assertIn(switch, references)
            versions[switch] = ""
            with self.assertRaisesRegex(
                commands.ReleaseError, "missing mounted input identity"
            ):
                runner.pin_input_checksums(deepcopy(base))
            versions.clear()
            for reference in references:
                with self.subTest(reference=reference):
                    changed = deepcopy(base)
                    versions[reference] = 2
                    runner.pin_input_checksums(changed)
                    versions.clear()
                    changed_names = {
                        name
                        for name in changed
                        if changed[name] != original[name]
                    }
                    consumer = {
                        "office": {"office-origin"},
                        "office-tls": {"office-origin"},
                        "test-entry-mode": set(),
                    }.get(reference[1], {"public-edge"})
                    self.assertEqual(consumer, changed_names)
            secret_outputs = {
                args[3:]
                for args, _ in kube.call_args_list
                if args[:2] == ("get", "secret")
            }
            self.assertEqual({("-o", metadata_output)}, secret_outputs)

    def test_edge_affinity_update_needs_no_extra_rollout_capacity(self):
        rows = preflight.release_workloads(render(*LISTENER), NAMESPACE)
        desired = commands._deployments(rows)
        (service,) = (
            row["spec"]
            for row in rows
            if row["kind"] == "Service"
            and row["metadata"]["name"] == "public-edge"
        )
        del service["sessionAffinity"]
        del service["sessionAffinityConfig"]
        incumbent = {"manifest": yaml.safe_dump_all(rows)}
        runner = Mock(slot="", namespace=NAMESPACE, routed="")
        runner.name = "fixture"
        runner.helm.return_value = b'[{"name": "fixture"}]'
        runner.status.return_value = runner.incumbent.return_value = incumbent
        runner.inventory.return_value = desired
        runner.kube.side_effect = [
            b'{"items":[{"metadata":{"name":"fixture"},"status":{"allocatable":{}}}]}',
            b'{"items":[]}',
        ]
        with redirect_stdout(StringIO()) as output:
            release.Release.plan(runner, desired)
        report = json.loads(output.getvalue())
        self.assertEqual("ok", report["capacity_preflight"])
        self.assertFalse(report["office_origin_template_changed"])
        self.assertIsNone(report["largest_cpu_surge"])
        self.assertEqual(0, report["required_cpu_m"])
        self.assertEqual(0, report["required_memory_mi"])

    def test_edge_image_rollout_keeps_origin_and_requires_full_surge(self):
        incumbent = render(*LISTENER)
        refreshed = render(
            *LISTENER,
            "--set-string",
            f"images.public-edge=example.test/edge@sha256:{'e' * 64}",
        )
        old = commands._deployments(
            preflight.release_workloads(incumbent, NAMESPACE)
        )
        new = commands._deployments(
            preflight.release_workloads(refreshed, NAMESPACE)
        )
        self.assertEqual(old["office-origin"], new["office-origin"])
        self.assertNotEqual(old["public-edge"], new["public-edge"])
        assert_rolling_deployment(self, new["public-edge"]["spec"])
        edge = new["public-edge"]["spec"]["template"]["spec"]
        self.assertEqual(
            {"public-edge", "public-entry", "antibot"},
            {c["name"] for c in edge["containers"]},
        )
        self.assertFalse(edge.get("hostNetwork"))
        self.assertTrue(
            all(
                {"emptyDir", "secret", "configMap"} & volume.keys()
                for volume in edge["volumes"]
            )
        )
        self.assertEqual(
            {"public-edge": "500m", "public-entry": "1", "antibot": "500m"},
            {
                c["name"]: c["resources"]["requests"]["cpu"]
                for c in edge["containers"]
            },
        )
        self.assert_edge_surge_capacity(incumbent, old, new)

    def test_separating_the_listener_reserves_space_for_both_pods(
        self,
    ):
        rendered = render(*LISTENER)
        new = commands._deployments(
            preflight.release_workloads(rendered, NAMESPACE)
        )
        old = deepcopy(new)
        origin = old.pop("office-origin")
        edge = old["public-edge"]["spec"]
        edge["strategy"] = {"type": "Recreate"}
        edge["template"]["spec"]["containers"].extend(
            origin["spec"]["template"]["spec"]["containers"]
        )
        incumbent = "\n---\n".join(map(json.dumps, old.values()))
        self.assert_edge_surge_capacity(incumbent, old, new, first=True)

    def assert_edge_surge_capacity(self, incumbent, old, new, *, first=False):
        runner = Mock(slot="", namespace=NAMESPACE, routed="")
        runner.name = "fixture"
        runner.helm.return_value = b'[{"name": "fixture"}]'
        runner.status.return_value = runner.incumbent.return_value = {
            "manifest": incumbent
        }
        runner.inventory.return_value = old
        pod = {
            "metadata": {"namespace": NAMESPACE},
            "status": {"phase": "Running"},
            "spec": {
                **old["public-edge"]["spec"]["template"]["spec"],
                "nodeName": "fixture",
            },
        }
        required = 2350 if first else 2100
        threshold = 4600 if first else 4100
        for allocatable_cpu, expected in (
            (threshold, "ok"),
            (threshold - 1, "refused"),
        ):
            with self.subTest(allocatable_cpu=allocatable_cpu):
                node = {
                    "metadata": {"name": "fixture"},
                    "status": {
                        "allocatable": {
                            "cpu": f"{allocatable_cpu}m",
                            "memory": "4Gi",
                        }
                    },
                }
                runner.kube.side_effect = iter(
                    (
                        json.dumps({"items": [node]}).encode(),
                        json.dumps({"items": [pod]}).encode(),
                    )
                )
                with redirect_stdout(StringIO()) as output:
                    if expected == "ok":
                        release.Release.plan(runner, new)
                    else:
                        with self.assertRaisesRegex(
                            ValueError, "scheduler capacity"
                        ):
                            release.Release.plan(runner, new)
                report = json.loads(output.getvalue())
                self.assertEqual(expected, report["capacity_preflight"])
                self.assertEqual(required, report["required_cpu_m"])
                self.assertEqual(
                    768 if first else 704, report["required_memory_mi"]
                )
                self.assertEqual(
                    first, report["office_origin_template_changed"]
                )
                self.assertEqual(
                    {
                        "deployment": "public-edge",
                        "cpu_m": 2000,
                        "memory_mi": 704,
                    },
                    report["largest_cpu_surge"],
                )


def test_first_catalog_selector_survives_promotion():
    for first in ("first", "seed"):
        for slot in (first, "0123456789abcdef"):
            options = ["--set-string", f"refresh.slot={slot}"]
            if first == "seed":
                options.extend(["--set-string", "refresh.firstSlot=seed"])
            result = helm(*options)
            assert result.returncode == 0, result.stderr
            api = {
                row["kind"]: row["spec"]
                for row in kubernetes_yaml.objects(result.stdout)
                if row["metadata"]["name"] == "conversation-api"
            }
            key = "depositarai-catalog-slot"
            assert api["Service"]["selector"][key] == slot
            selector = api["Deployment"]["selector"]["matchLabels"]
            assert selector[key] == first
            assert api["Deployment"]["replicas"] == int(slot == first)
