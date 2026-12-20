"""Exercise the repository release entry point with fake Helm and kubectl."""

import json
import subprocess
import sys
import unittest
from concurrent.futures import Future
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from search.operations.deployment import k3s_release as release

SLOT = "0123456789abcdef"
ROUTED = f"{release.API}-{SLOT}"
RESTART = "kubectl.kubernetes.io/restartedAt"
OLD = "example.test/api:old"
NEW = "example.test/api:new"


def deployment(name, image, *, slot="seed", annotations=None):
    labels = {release.SLOT: slot}
    requests = {"cpu": "2", "memory": "2Gi"}
    container = {
        "name": release.API,
        "image": image,
        "resources": {"requests": requests},
    }
    init = {"name": "private-files", "image": image}
    return {
        "kind": "Deployment",
        "metadata": {"name": name, "uid": name, "resourceVersion": "1"},
        "spec": {
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {"labels": labels, "annotations": annotations},
                "spec": {"containers": [container], "initContainers": [init]},
            },
        },
    }


class FakeCommands:
    def __init__(self, mode):
        self.mode = mode
        seed = deployment(release.API, OLD)
        self.applied = deployment(
            release.API, NEW, annotations={"fixture": "new"}
        )
        self.previous = self.status(6, "deployed", OLD, seed)
        self.current = self.previous
        seed = deployment(release.API, OLD, annotations={RESTART: "saved"})
        self.live = {
            release.API: seed,
            ROUTED: deployment(ROUTED, OLD, slot=SLOT),
        }
        self.mutations = []
        self.order = []
        self.api_ready = Event()
        self.helm_finished = Event()

    @staticmethod
    def status(revision, state, image, seed):
        return {
            "version": revision,
            "info": {"status": state},
            "config": {"images": {release.API: image}},
            "manifest": json.dumps(seed),
        }

    def run(self, args, **_kwargs):
        tool, _, _, *args = args
        data = self.helm(args) if tool == "helm" else self.kube(args)
        if data is False:
            stderr = b"x" * release.STDERR_LIMIT + f"{tool} detail".encode()
            raise subprocess.CalledProcessError(1, args, stderr=stderr)
        return subprocess.CompletedProcess(args, 0, json.dumps(data).encode())

    def helm(self, args):
        if args[0] == "list":
            return [{"name": "fixture"}]
        if args[0] == "status":
            if "--revision" not in args:
                return self.current
            saved = deepcopy(self.previous)
            if self.mode == "guard-fails":
                saved["version"] = 4
            return saved
        if args[0] == "rollback":
            return self.rollback(args)
        if "--dry-run=server" in args:
            return self.status(7, "pending-upgrade", NEW, self.applied)
        return self.upgrade()

    def rollback(self, args):
        self.mutations.append(("helm", args[:3]))
        row = self.live[release.API]
        if release._annotations(self.applied):
            # The previous manifest has no annotations. Helm deletes the map.
            row["spec"]["template"]["metadata"].pop("annotations", None)
        row["metadata"]["resourceVersion"] = "2"
        self.current = {**self.previous, "version": 8}
        return True

    def upgrade(self):
        self.mutations.append(("upgrade", NEW))
        if self.mode == "no-revision":
            return False
        self.current = self.status(7, "pending-upgrade", NEW, self.applied)
        self.live[release.API]["spec"]["template"]["metadata"][
            "annotations"
        ].update(release._annotations(self.applied))
        waits = self.mode in {"api-first", "failed", "both-fail"}
        if waits and not self.api_ready.wait(4):
            return False
        failed = self.mode in {"failed", "both-fail"}
        self.current = self.status(
            7, "failed" if failed else "deployed", NEW, self.applied
        )
        self.order.append("helm")
        self.helm_finished.set()
        return not failed

    def kube(self, args):
        match = (args[0], args[1])
        if match == ("get", "service"):
            slot = "seed" if self.mode == "rendered-non-seed" else SLOT
            spec = {"selector": {release.SLOT: slot}}
            return {"metadata": {"uid": "service"}, "spec": spec}
        if match == ("get", "deployments"):
            return {"items": list(self.live.values())}
        if match == ("get", "nodes"):
            cpu = "2099m" if self.mode == "low-cpu" else "4"
            status = {"allocatable": {"cpu": cpu, "memory": "8Gi"}}
            return {
                "items": [{"metadata": {"name": "fixture"}, "status": status}]
            }
        if match == ("get", "pods"):
            return {"items": []}
        if args[0] == "patch":
            return self.patch_deployment(args)
        return self.rollout()

    def rollout(self):
        row = self.live[ROUTED]
        if release._api_image(row) == OLD:
            self.order.append("api-restored")
            row["status"] = {
                "readyReplicas": int(self.mode != "rollback-unready")
            }
            if self.mode == "rollback-wrong-image":
                row["spec"]["template"]["spec"]["initContainers"][0][
                    "image"
                ] = NEW
            return True
        if self.mode in {"api-first", "failed", "both-fail"}:
            self.order.append("api")
            self.api_ready.set()
            return self.mode != "both-fail"
        if not self.helm_finished.wait(4):
            return False
        self.order.append("api")
        return self.mode == "helm-first"

    def patch_deployment(self, args):
        operations = json.loads(args[-1])
        name, value = args[2], operations[-1]["value"]
        template = self.live[name]["spec"]["template"]
        self.mutations.append((name, value))
        if name == ROUTED:
            for change in operations:
                if change["op"] == "replace":
                    group, index, _ = change["path"].split("/")[-3:]
                    template["spec"][group][int(index)]["image"] = value
        else:
            version = self.live[name]["metadata"]["resourceVersion"]
            if self.mode == "patch-fails" or operations[1]["value"] != version:
                return False
            if self.mode != "annotations-lost":
                template["metadata"]["annotations"] = value
        return True


class ReleaseTests(unittest.TestCase):
    def run_release(self, mode, *, slot=SLOT, options=()):
        fake = FakeCommands(mode)
        with TemporaryDirectory() as directory:
            manifest = Path(directory) / "rendered.yaml"
            document = json.dumps(fake.applied)
            if mode == "rendered-non-seed":
                document += "\n---\n" + json.dumps(
                    {
                        "kind": "Service",
                        "metadata": {"name": release.API},
                        "spec": {"selector": {release.SLOT: SLOT}},
                    }
                )
            manifest.write_text(document)
            out, err = StringIO(), StringIO()
            with (
                patch.object(
                    sys,
                    "argv",
                    [
                        "release",
                        "fixture",
                        "fixture",
                        slot,
                        str(manifest),
                        *options,
                    ],
                ),
                patch.object(subprocess, "run", fake.run),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = release.main()
        return fake, code, out.getvalue(), err.getvalue()

    def test_capacity_refusal_precedes_upgrade(self):
        fake, code, out, _ = self.run_release("low-cpu")
        self.assertEqual(1, code)
        self.assertEqual([], fake.mutations)
        self.assertIn('"reasons": ["cpu"]', out)

    def test_helm_finishes_first(self):
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual(["helm", "api"], fake.order)
        self.assertEqual(
            {NEW},
            {
                img
                for _, img in release._image_fields(fake.live[ROUTED]).values()
            },
        )

    def test_api_finishes_first(self):
        fake, code, _, err = self.run_release("api-first")
        self.assertEqual(0, code, err)
        self.assertEqual(["api", "helm"], fake.order)

    def test_helm_failed_rolls_back(self):
        self.assert_full_rollback("failed")

    def test_a_failed_rollback_guard_performs_zero_rollback_mutations(self):
        fake, code, _, err = self.run_release("guard-fails")
        self.assertEqual(1, code)
        self.assertIn("release_rollback=refused (rollback Helm history)", err)
        self.assertEqual([("upgrade", NEW), (ROUTED, NEW)], fake.mutations)

    def test_rollback_restores_annotations_after_helm_deletes_them(self):
        fake = self.assert_full_rollback("late-failure")
        self.assertEqual(["helm", "api", "api-restored"], fake.order)
        self.assertEqual(
            {RESTART: "saved"}, release._annotations(fake.live[release.API])
        )

    def test_annotation_write_failure_reports_failed_rollback(self):
        self.assert_full_rollback("patch-fails", result="failed")

    def test_annotations_read_back_after_patch(self):
        self.assert_full_rollback("annotations-lost", result="failed")

    def test_rollback_reads_back_routed_images_and_ready_replicas(self):
        for mode in ("rollback-unready", "rollback-wrong-image"):
            with self.subTest(mode=mode):
                fake = self.assert_full_rollback(mode, result="failed")
                self.assertIn("api-restored", fake.order)

    def test_main_and_helm_failures_retain_bounded_stderr(self):
        _, code, _, err = self.run_release("both-fail")
        self.assertEqual(1, code)
        self.assertIn("kubectl detail", err)
        self.assertIn("helm detail", err)
        self.assertIn("release_helm=failed", err)
        self.assertNotIn("x" * release.STDERR_LIMIT, err)

    def test_routed_rollout_uses_remaining_helm_wait(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        images = {release.API: NEW}
        with (
            patch.object(transaction, "helm"),
            patch.object(transaction, "wait_started"),
            patch.object(transaction, "check_route"),
            patch.object(transaction, "kube") as kube,
            patch.object(
                transaction,
                "status",
                return_value={
                    "version": 7,
                    "info": {"status": "deployed"},
                    "config": {"images": images},
                },
            ),
            patch.object(release.time, "monotonic", side_effect=[20, 80, 90]),
        ):
            transaction.forward(
                ("upgrade",), 7, ("patch",), images, timeout=360
            )
        kube.assert_called_with(
            "rollout",
            "status",
            f"deployment/{ROUTED}",
            "--timeout=195s",
            timeout=195,
        )

    def test_helm_may_finish_during_a_status_read(self):
        job = Future()
        fake = FakeCommands("helm-first")
        deployed = fake.status(7, "deployed", NEW, fake.applied)

        def read_status():
            if job.done():
                return deployed
            job.set_result(b"")
            return fake.previous

        transaction = release.Release("fixture", "fixture", SLOT)
        with (
            patch.object(
                transaction, "status", side_effect=read_status
            ) as status,
            patch.object(release.time, "sleep"),
        ):
            transaction.wait_started(job, 7, {release.API: NEW})
        self.assertEqual(2, status.call_count)

    def test_passthrough_rejects_helm_transaction_flags(self):
        flags = (
            "--atomic --rollback-on-failure --wait --wait=false "
            "--wait-for-jobs --timeout --timeout=1s --force --force-replace "
            "--reset-values --reuse-values --reset-then-reuse-values "
            "--cleanup-on-fail"
        )
        for flag in flags.split():
            with self.subTest(flag=flag):
                fake, code, _, err = self.run_release(
                    "helm-first", options=(flag,)
                )
                self.assertEqual(1, code)
                self.assertEqual([], fake.mutations)
                self.assertIn("Helm transaction option", err)

    def test_helm_only_release_refuses_non_seed_service_selector(self):
        for mode in ("helm-first", "rendered-non-seed"):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode, slot="")
                self.assertEqual(1, code)
                self.assertEqual([], fake.mutations)
                self.assertIn("non-seed Service selector requires a slot", err)

    def test_helm_failure_before_revision_skips_api_patch_and_refuses_rollback(
        self,
    ):
        fake, code, _, err = self.run_release("no-revision")
        self.assertEqual(1, code)
        self.assertEqual([("upgrade", NEW)], fake.mutations)
        self.assertIn("release_rollback=refused (rollback Helm revision)", err)

    def assert_full_rollback(self, mode, *, result="ok"):
        fake, code, _, err = self.run_release(mode)
        self.assertEqual(1, code)
        self.assertIn(f"release_rollback={result}", err)
        self.assertEqual(
            [
                ("upgrade", NEW),
                (ROUTED, NEW),
                (ROUTED, OLD),
                ("helm", ["rollback", "fixture", "6"]),
                (release.API, {RESTART: "saved"}),
            ],
            fake.mutations,
        )
        if result == "ok":
            self.assertEqual(
                {OLD},
                {
                    img
                    for _, img in release._image_fields(
                        fake.live[ROUTED]
                    ).values()
                },
            )
        return fake
