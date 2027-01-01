"""A site whose Helm, kubectl and API answer a release from memory."""

import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import MagicMock, call, patch

from depositarai.operations.deployment.refresh import record
from depositarai.operations.deployment.refresh.record import candidate_spec
from depositarai.operations.deployment.release import (
    commands,
    rollout,
    verify,
)
from depositarai.operations.deployment.release import run as release
from depositarai.operations.deployment.release.slot import stored_slot
from tests.support.private_files import private_text

from .test_capacity import scheduled_pod

SLOT = "0123456789abcdef"
FORMER_SLOT = "fedcba9876543210"
ROUTED = f"{record.API}-{SLOT}"
STANDBY = f"{record.API}-{FORMER_SLOT}"
RESTART = "kubectl.kubernetes.io/restartedAt"
SERVICE = ["get", "service"]
OLD = "example.test/api:old"
NEW = "example.test/api:new"
REVISION = "a" * 40
MANIFEST = "b" * 64
BUNDLE = "1" * 64
VERSION = {
    "revision": REVISION,
    "catalog_manifest_sha256": MANIFEST,
    "conversation_contract_version": verify.CONVERSATION_CONTRACT_VERSION,
}
BASELINE = {**VERSION, "revision": "d" * 40}
HOURLY = "depositarai-k3s-visibility.timer"
OLD_EMBEDDING, NEW_EMBEDDING = "sha256:" + "4" * 64, "sha256:" + "5" * 64


def deployment(name, image, *, slot="seed", annotations=None, revision=None):
    labels = {commands.SLOT: slot}
    requests = {"cpu": "2", "memory": "2Gi"}
    env = {
        "SEARCH_API_BUNDLE_PATH": "/catalog/seed",
        "SEARCH_API_MANIFEST_SHA256": "c" * 64,
        "DEPOSITAR_SITE": "",
    }
    if revision:
        env["SOURCE_REVISION"] = revision
    container = {
        "name": record.API,
        "image": image,
        "resources": {"requests": requests},
        "env": [{"name": key, "value": env[key]} for key in env],
        "volumeMounts": [
            {"name": "catalog-bundle", "mountPath": "/catalog/seed"}
        ],
    }
    init = {"name": "private-files", "image": image}
    volumes = [
        {
            "name": "catalog-bundle",
            "persistentVolumeClaim": {"claimName": f"{slot}-catalog"},
        },
        {"name": "query-binding", "configMap": {"name": f"{slot}-binding"}},
        {"name": "query-credentials", "secret": {"secretName": f"{slot}-key"}},
    ]
    row = {
        "kind": "Deployment",
        "metadata": {"name": name, "uid": name, "resourceVersion": "1"},
        "spec": {
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {"labels": labels, "annotations": annotations},
                "spec": {
                    "containers": [container],
                    "initContainers": [init],
                    "volumes": volumes,
                    "terminationGracePeriodSeconds": 45,
                },
            },
        },
    }
    if slot == SLOT:
        catalog = {"slot": SLOT, "bundle_id": BUNDLE, "manifest": MANIFEST}
        candidate_spec(row["spec"], f"{SLOT}-catalog", catalog)
    return row


def stored(row):
    """Fill in a default, and drop empty values, as the cluster does."""
    row["spec"].setdefault("progressDeadlineSeconds", 600)
    for entry in commands._api_container(row)["env"]:
        if entry.get("value") == "":
            del entry["value"]
    return row


def settings(row):
    return {
        entry["name"]: entry.get("value")
        for entry in commands._api_container(row)["env"]
    }


def images(row):
    spec = row["spec"]["template"]["spec"]
    return {c["image"] for c in spec["containers"] + spec["initContainers"]}


def pod(uid, template_hash, *, ready=True, phase="Running", deleting=False):
    metadata = {"uid": uid, "labels": {"pod-template-hash": template_hash}}
    if deleting:
        metadata["deletionTimestamp"] = "2026-12-20T00:00:00Z"
    condition = {"type": "Ready", "status": str(ready)}
    return {
        "metadata": metadata,
        "status": {"phase": phase, "conditions": [condition]},
    }


def replica_set(name, revision):
    metadata = {
        "labels": {"pod-template-hash": f"{name}-hash"},
        "annotations": {verify.RS_REVISION: revision},
        "ownerReferences": [{"uid": ROUTED}],
    }
    return {"metadata": metadata}


def service(slot):
    return {
        "kind": "Service",
        "metadata": {"name": record.API, "uid": "service"},
        "spec": {"selector": {commands.SLOT: slot}},
    }


def manifest(seed, slot):
    rows = (service(slot),) if seed is None else (seed, service(slot))
    return "\n---\n".join(map(json.dumps, rows))


class FakeCommands:
    def __init__(self, mode, *, slot=SLOT, promoted=False, answers=()):
        self.mode = mode
        seed = deployment(record.API, OLD)
        self.applied = deployment(
            record.API, NEW, annotations={"fixture": "new"}, revision=REVISION
        )
        self.render_slot = (
            SLOT if mode == "rendered-non-seed" else slot or "seed"
        )
        self.live_slot = (
            "seed"
            if mode in {"rendered-non-seed", "removed-deployment"}
            else SLOT
        )
        old_slot = FORMER_SLOT if promoted else self.live_slot
        if mode == "removed-deployment":
            self.applied = None
        self.previous = self.status(6, "deployed", OLD, seed, slot=old_slot)
        self.current = self.previous
        self.history = {6: self.previous}
        seed = deployment(record.API, OLD, annotations={RESTART: "saved"})
        self.live = {
            record.API: seed,
            ROUTED: stored(deployment(ROUTED, OLD, slot=SLOT)),
        }
        routed = self.live[ROUTED]["metadata"]
        routed["annotations"] = {verify.RS_REVISION: "2"}
        if mode.startswith("resume-"):
            state = "pending-upgrade" if mode == "resume-pending" else "failed"
            self.current = self.history[7] = self.synced(7, state, SLOT)
            if mode == "resume-upgrade":
                self.current["config"]["images"][record.API] = NEW
        if promoted:
            pod = self.applied["spec"]["template"]["spec"]
            pod["terminationGracePeriodSeconds"] = 145
            pod["containers"][0]["lifecycle"] = {
                "preStop": {"sleep": {"seconds": 8}}
            }
        self.before = deepcopy(self.live[ROUTED])
        self.routed_specs = []
        self.cpu = "2099m" if mode == "low-cpu" else "5"
        self.scheduled, self.standby_sets = [], []
        self.keys = {}
        self.mutations = []
        self.calls = []
        self.order = []
        self.upgrade_started = Event()
        self.api_ready = Event()
        self.helm_finished = Event()
        self.endpoint_reads = 0
        self.clock_offset = 0
        self.slow_reads = False
        self.answers, self.responses = [BASELINE, *answers], []
        self.version = MagicMock()
        self.version.getresponse.side_effect = self.respond
        self.connect = MagicMock(return_value=self.version)
        self.after_helm = MagicMock()

    def respond(self):
        current = BASELINE if "api-restored" in self.order else VERSION
        answer = self.answers.pop(0) if self.answers else current
        if isinstance(answer, Exception):
            raise answer
        response = MagicMock(status=answer if isinstance(answer, int) else 200)
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(answer).encode()
        self.responses.append(response)
        return response

    @staticmethod
    def status(revision, state, image, seed, *, slot=SLOT):
        return {
            "version": revision,
            "info": {"status": state},
            "config": {
                "images": {record.API: image},
                "refresh": {"slot": slot},
            },
            "manifest": manifest(seed, slot),
        }

    def run(self, args, *, timeout, env, **_kwargs):
        assert "HELM_MAX_HISTORY" not in env
        tool, _, _, *args = args
        self.calls.append((args, timeout))
        if self.slow_reads and args[:2] in (["status", "fixture"], SERVICE):
            self.clock_offset += timeout
        if tool == "helm":
            data = self.helm(args)
        elif args[:2] in (["get", "deployment"], ["get", "configmap"]):
            data = self.visitor_data(args)
        else:
            data = self.kube(args)
        if data is False:
            stderr = b"x" * commands.STDERR_LIMIT + f"{tool} detail".encode()
            raise subprocess.CalledProcessError(1, args, stderr=stderr)
        output = data if isinstance(data, str) else json.dumps(data)
        return subprocess.CompletedProcess(args, 0, output.encode())

    def helm(self, args):
        if args[0] == "list":
            if self.mode == "run-deadline":
                self.clock_offset += commands.RUN_SECONDS - 600
            return [{"name": "fixture"}]
        if args[0] == "status":
            saved = deepcopy(
                self.history[int(args[-1])]
                if "--revision" in args
                else self.current
            )
            if "--revision" in args and self.mode == "guard-fails":
                saved["version"] = 4
            pod = {"metadata": {"resourceVersion": str(len(self.calls))}}
            saved["info"]["resources"] = {"v1/Pod(related)": [pod]}
            return saved
        if args[0] == "rollback":
            return self.rollback(args)
        if args[0] == "template":
            return self.render(args)
        if "--no-hooks" in args:
            return self.slot_sync(args)
        if "--dry-run=server" in args:
            return self.preview()
        try:
            return self.upgrade()
        finally:
            # A refused upgrade may never publish a revision.
            self.upgrade_started.set()

    @staticmethod
    def values(args):
        return json.loads(Path(args[args.index("-f") + 1]).read_text())

    def preview(self):
        return self.status(
            7, "pending-upgrade", NEW, self.applied, slot=self.render_slot
        )

    def render(self, args):
        assert Path(args[2]).name == "incumbent"
        slot = stored_slot(self.values(args))
        if self.mode == "sync-wrong-selector":
            slot = FORMER_SLOT
        return self.synced(0, "", slot)["manifest"]

    def synced(self, version, state, slot):
        seed = deployment(record.API, OLD)
        if slot == SLOT:
            seed["spec"]["replicas"] = 0
            if self.mode == "sync-extra-change":
                seed["spec"]["template"]["spec"]["nodeName"] = "unplanned"
        if self.mode == "sync-chart-mismatch":
            seed["spec"]["paused"] = True
        return self.status(version, state, OLD, seed, slot=slot)

    def slot_sync(self, args):
        config = self.values(args)
        self.mutations.append(("slot-sync", config))
        if self.mode == "sync-fails":
            return False
        version = 8 if self.mode == "sync-readback" else 7
        slot = self.live_slot = stored_slot(config)
        self.current = self.history[version] = self.synced(
            version, "deployed", slot
        )
        self.current["config"] = config
        return True

    def rollback(self, args):
        self.mutations.append(("helm", args[:3]))
        seconds = int(args[args.index("--timeout") + 1].removesuffix("s"))
        if self.mode == "rollback-budget":
            # Helm overruns its wait until the read-back deadline.
            self.clock_offset += seconds + commands.COMMAND_TIMEOUT_GRACE + 40
            self.slow_reads = True
        if self.applied is None:
            row = deployment(record.API, OLD)
            row["metadata"]["uid"] = "recreated"
            self.live[record.API] = row
        row = self.live[record.API]
        upgraded = self.current["config"]["images"][record.API] == NEW
        if upgraded and self.applied and release._annotations(self.applied):
            # The previous manifest has no annotations. Helm deletes the map.
            row["spec"]["template"]["metadata"].pop("annotations", None)
        row["metadata"]["resourceVersion"] = "2"
        target = self.history[int(args[2])]
        self.live_slot = stored_slot(target["config"])
        version = self.current["version"] + 1
        self.current = {**target, "version": version}
        self.current["info"] = {"status": "deployed"}
        self.history[version] = self.current
        return True

    def upgrade(self):
        self.mutations.append(("upgrade", NEW))
        if self.mode == "no-revision":
            return False
        revision = self.current["version"] + 1
        self.current = self.status(
            revision, "pending-upgrade", NEW, self.applied
        )
        self.live_slot = self.render_slot
        if self.applied is None:
            del self.live[record.API]
            return False
        self.live[record.API]["spec"]["template"]["metadata"][
            "annotations"
        ].update(release._annotations(self.applied))
        self.upgrade_started.set()
        waits = self.mode in {"api-first", "failed", "both-fail"}
        if waits and not self.api_ready.wait(4):
            return False
        failed = self.mode in {"failed", "both-fail"}
        self.current = self.status(
            revision, "failed" if failed else "deployed", NEW, self.applied
        )
        self.order.append("helm")
        self.after_helm()
        self.helm_finished.set()
        return not failed

    def visitor_data(self, args):
        match = (args[0], args[1])
        if match == ("get", "deployment"):
            assert args[2] == "web"
            row = deployment("web", NEW, revision=REVISION)
            [web] = row["spec"]["template"]["spec"]["containers"]
            web["name"] = "web"
            web["env"].extend(
                {"name": name, "value": value}
                for name, value in {
                    "WEB_SHARING": "1",
                    "WEB_TRACE_TTL_SECONDS": "259200",
                    "WEB_PUBLIC_ENTRY": "0",
                    "DEPOSITAR_APP_EVENTS_RAW_TEXT": "1",
                    "WEB_ENTRY_KEEPS_ADDRESSES": "1",
                    "WEB_OPERATOR_EMAIL": "private",
                    "WEB_ANSWER_PROVIDER": "Example Models",
                    "WEB_SCOPE_PROVIDER": "own",
                }.items()
            )
            return row
        assert (
            match == ("get", "configmap") and args[2] == "monitoring-records"
        )
        if self.mode == "no-monitoring-file":
            return ""
        return {
            "data": {
                "records.json": json.dumps(
                    {
                        "questions_days": 365,
                        "access_days": 180,
                        "metrics_days": 395,
                        "countries": False,
                        "extra": "private",
                    }
                )
            }
        }

    def kube(self, args):
        match = (args[0], args[1])
        if match == ("get", "service"):
            result = service(self.live_slot)
            result["spec"]["clusterIP"] = "192.0.2.10"
            return result
        if match == ("get", "deployments"):
            return {"items": list(self.live.values())}
        if match == ("get", "secret"):
            return self.keys.get(args[2], "c2FtZQ==")
        if match == ("get", "nodes"):
            status = {"allocatable": {"cpu": self.cpu, "memory": "8Gi"}}
            return {
                "items": [{"metadata": {"name": "fixture"}, "status": status}]
            }
        if match == ("get", "replicasets"):
            sets = [replica_set("old", "1"), replica_set("new", "2")]
            return {"items": sets + self.standby_sets}
        if match == ("get", "pods"):
            return {"items": self.pods() if "-l" in args else self.scheduled}
        if match == ("get", "endpointslices"):
            return self.endpoints()
        if args[0] == "patch":
            return self.patch_deployment(args)
        if args[2] == f"deployment/{record.API}":
            assert release._annotations(self.live[record.API]) == {
                RESTART: "saved"
            }
            self.order.append("seed-rollout")
            return self.mode != "seed-rollout-unfinished"
        return self.rollout()

    def add_standby(self):
        """Run the API of the day before, on a host with room for two."""
        self.live[STANDBY] = deployment(STANDBY, OLD, slot=FORMER_SLOT)
        self.live[STANDBY]["spec"]["replicas"] = 1
        row = replica_set("standby", "1")
        owner = {"kind": "Deployment", "uid": STANDBY, "controller": True}
        row["metadata"] |= {"uid": STANDBY, "ownerReferences": [owner]}
        self.standby_sets = [row]
        self.cpu = self.cpu if self.mode == "low-cpu" else "4600m"
        self.scheduled = [
            scheduled_pod({"cpu": cpu, "memory": "512Mi"}, name)
            for name, cpu in ((ROUTED, "2"), (STANDBY, "2"), ("web", "500m"))
        ]

    def pods(self):
        unready = self.mode == "endpoint-unready" and not self.endpoint_reads
        pods = [pod("new", "new-hash", ready=not unready)]
        if self.mode == "slow-endpoint":
            pods.append(pod("old", "old-hash", deleting=True))
        if self.mode == "old-still-running" and not self.endpoint_reads:
            pods.append(pod("old", "old-hash", ready=False))
        if self.mode == "failed-leftover":
            pods.append(pod("evicted", "old-hash", phase="Failed"))
        return pods

    def endpoints(self):
        self.endpoint_reads += 1
        ready = {"new": True}
        if self.mode == "slow-endpoint":
            # The old Pod stays ready in the first read, then terminates.
            ready["old"] = self.endpoint_reads == 1
            if self.endpoint_reads == 1:
                self.clock_offset = 145
        endpoints = [
            {"conditions": {"ready": state}, "targetRef": {"uid": uid}}
            for uid, state in ready.items()
        ]
        return {"items": [{"endpoints": endpoints}]}

    def rollout(self):
        row = self.live[ROUTED]
        if rollout._api_image(row) == OLD:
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
        if self.mode == "rollback-route":
            self.live_slot = FORMER_SLOT
        if self.mode == "rollback-identity":
            self.live[record.API]["metadata"]["uid"] = "replaced"
        return self.mode not in {
            "rollback-route",
            "rollback-identity",
            "seed-rollout-unfinished",
            "rollback-budget",
            "guard-fails",
            "late-failure",
            "patch-fails",
            "annotations-lost",
            "rollback-unready",
            "rollback-wrong-image",
        }

    def patch_deployment(self, args):
        operations = json.loads(args[args.index("-p") + 1])
        name, value = args[2], operations[-1]["value"]
        if name == ROUTED:
            self.assert_known(self.live[name], operations[:-1])
            row = stored({**self.live[name], "spec": deepcopy(value)})
            if "--dry-run=server" in args:
                return row
            self.mutations.append((name, rollout._api_image(row)))
            self.live[name] = row
            self.routed_specs.append(deepcopy(row))
        elif operations[-1]["path"] == "/spec/replicas":
            self.mutations.append((name, value))
            self.live[name]["spec"]["replicas"] = value
        else:
            self.mutations.append((name, value))
            template = self.live[name]["spec"]["template"]
            version = self.live[name]["metadata"]["resourceVersion"]
            if self.mode == "patch-fails" or operations[1]["value"] != version:
                return False
            if self.mode != "annotations-lost":
                template["metadata"]["annotations"] = value
        return True

    @staticmethod
    def assert_known(row, tests):
        observed = {
            "/metadata/uid": row["metadata"]["uid"],
            "/spec": row["spec"],
        }
        for test in tests:
            assert test == {
                **test,
                "op": "test",
                "value": observed[test["path"]],
            }


class ReleaseFixture(unittest.TestCase):
    # A test can change the refresh record between Helm and the read-back.
    after_helm = None
    # It can also change the cluster and the chart before the release.
    change = None

    def successful_release(self, mode, **options):
        """Run a release to its end. Return the cluster and the output."""
        fake, code, out, err = self.run_release(mode, **options)
        self.assertEqual(0, code, err)
        return fake, out

    def refused_release(self, mode, **options):
        """Run a release that stops before it changes the cluster."""
        fake, code, out, err = self.run_release(mode, **options)
        self.assertEqual(1, code, err)
        self.assertEqual([], fake.mutations)
        return out, err

    def change_after(self, command, change):
        """Change the cluster right after this stand-in command has run."""

        def prepare(fake):
            run = getattr(fake, command)

            def run_and_change(*args):
                result = run(*args)
                change(fake)
                return result

            setattr(fake, command, run_and_change)

        self.change = prepare

    def run_release(
        self,
        mode,
        *,
        slot=SLOT,
        options=(),
        promoted=False,
        answers=(),
        incumbent_chart=True,
        binding=None,
    ):
        fake = FakeCommands(
            mode, slot=slot, promoted=promoted, answers=answers
        )
        if self.change:
            self.change(fake)

        def advance(seconds):
            # The controller can poll 50 times before the worker runs once.
            # Only advance the clock after Helm publishes or refuses.
            fake.upgrade_started.wait()
            fake.clock_offset += seconds

        if mode == "slow-endpoint":
            fake.live[ROUTED]["spec"]["template"]["spec"][
                "terminationGracePeriodSeconds"
            ] = 145
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cache").mkdir()
            render = root / "rendered.yaml"
            render.write_text(manifest(fake.applied, fake.render_slot))
            journal = root / "refresh.json"
            active = {
                "slot": slot,
                "manifest": MANIFEST,
                "revision": BASELINE["revision"],
            }
            initial = (
                {"active": active, "day": "2026-12-21"}
                if binding is None
                else binding
            )
            private_text(journal, json.dumps(initial))
            if self.after_helm:
                fake.after_helm.side_effect = lambda: self.after_helm(journal)
            settings = root / "settings.json"
            settings.write_text('{"api_key": "/example/key"}')
            chart = root / "incumbent"
            if promoted and incumbent_chart:
                chart.mkdir()
            out, err = StringIO(), StringIO()
            with (
                journal.open() as old_journal,
                patch.object(
                    sys,
                    "argv",
                    [
                        "release",
                        "fixture",
                        "fixture",
                        str(root) if slot else "",
                        str(render),
                        *options,
                    ],
                ),
                patch.object(subprocess, "run", fake.run),
                patch.object(
                    release.source_identity,
                    "require_clean_revision",
                    return_value=REVISION,
                ),
                patch.object(verify, "HTTPConnection", fake.connect),
                patch.object(
                    verify, "installed_refresh", return_value=("", settings)
                ),
                patch.object(
                    verify, "read_secret", return_value="fixture-key"
                ) as key,
                patch.object(
                    rollout.time,
                    "monotonic",
                    side_effect=lambda: fake.clock_offset,
                ),
                patch.object(rollout.time, "sleep", side_effect=advance),
                patch.dict(
                    os.environ,
                    {
                        "K3S_RELEASE_REVISION": REVISION,
                        "K3S_INCUMBENT_REVISION": os.environ.get(
                            "K3S_INCUMBENT_REVISION", BASELINE["revision"]
                        ),
                        "K3S_INCUMBENT_CHART": str(chart),
                        "HELM_MAX_HISTORY": "1",
                    },
                ),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = release.main()
                # Each request to the API needs the key of the refresh.
                requests = fake.version.request.call_args_list
                self.assertEqual(
                    [{"Authorization": "Bearer fixture-key"}] * len(requests),
                    [request.kwargs["headers"] for request in requests],
                )
                self.assertEqual(
                    [call(Path("/example/key"))] if requests else [],
                    key.call_args_list,
                )
                fake.cache = [row.name for row in (root / "cache").iterdir()]
                if self.after_helm is None:
                    fake.binding = json.loads(journal.read_text())
                    fake.binding_replaced = (
                        os.fstat(old_journal.fileno()).st_ino
                        != journal.stat().st_ino
                    )
        return fake, code, out.getvalue(), err.getvalue()
