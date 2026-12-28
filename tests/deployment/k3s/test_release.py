"""Exercise the repository release entry point with fake Helm and kubectl."""

import base64
import json
import os
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import Future
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import MagicMock, call, patch

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.policy import recipe_source_identity
from depositarai.operations import cli
from depositarai.operations.deployment.refresh.record import (
    START,
    candidate_spec,
    start_on,
)
from depositarai.operations.deployment.release import (
    commands,
    refresh_binding,
    units,
    verify,
)
from depositarai.operations.deployment.release import run as release
from depositarai.operations.deployment.release.slot import stored_slot
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared import kubernetes_yaml
from depositarai.operations.shared.paths import repository_root
from tests.deployment.k3s.test_capacity import scheduled_pod

from .chart import helm

SLOT = "0123456789abcdef"
FORMER_SLOT = "fedcba9876543210"
ROUTED = f"{release.API}-{SLOT}"
STANDBY = f"{release.API}-{FORMER_SLOT}"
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
    }
    if revision:
        env["SOURCE_REVISION"] = revision
    container = {
        "name": release.API,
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
                },
            },
        },
    }
    if slot == SLOT:
        catalog = {"slot": SLOT, "bundle_id": BUNDLE, "manifest": MANIFEST}
        candidate_spec(row["spec"], f"{SLOT}-catalog", catalog)
    return row


def settings(row):
    return {
        entry["name"]: entry["value"]
        for entry in release._api_container(row)["env"]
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
        "metadata": {"name": release.API, "uid": "service"},
        "spec": {"selector": {commands.SLOT: slot}},
    }


def manifest(seed, slot):
    rows = (service(slot),) if seed is None else (seed, service(slot))
    return "\n---\n".join(map(json.dumps, rows))


class FakeCommands:
    def __init__(self, mode, *, slot=SLOT, promoted=False, answers=()):
        self.mode = mode
        seed = deployment(release.API, OLD)
        self.applied = deployment(
            release.API, NEW, annotations={"fixture": "new"}, revision=REVISION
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
        seed = deployment(release.API, OLD, annotations={RESTART: "saved"})
        self.live = {
            release.API: seed,
            ROUTED: deployment(ROUTED, OLD, slot=SLOT),
        }
        routed = self.live[ROUTED]["metadata"]
        routed["annotations"] = {verify.RS_REVISION: "2"}
        if mode.startswith("resume-"):
            state = "pending-upgrade" if mode == "resume-pending" else "failed"
            self.current = self.history[7] = self.synced(7, state, SLOT)
            if mode == "resume-upgrade":
                self.current["config"]["images"][release.API] = NEW
        if promoted:
            pod = self.applied["spec"]["template"]["spec"]
            pod["terminationGracePeriodSeconds"] = 145
            pod["containers"][0]["lifecycle"] = {
                "preStop": {"sleep": {"seconds": 8}}
            }
            self.live[ROUTED]["spec"]["template"]["spec"][
                "terminationGracePeriodSeconds"
            ] = 45
        # The cluster has filled in a default that the chart doesn't name.
        self.live[ROUTED]["spec"]["progressDeadlineSeconds"] = 600
        self.before = deepcopy(self.live[ROUTED])
        self.routed_specs = []
        self.cpu = "2099m" if mode == "low-cpu" else "5"
        self.scheduled, self.standby_sets = [], []
        self.keys = {}
        self.mutations = []
        self.calls = []
        self.order = []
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
                "images": {release.API: image},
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
                self.clock_offset += release.RUN_SECONDS - 600
            return [{"name": "fixture"}]
        if args[0] == "status":
            if "--revision" not in args:
                return self.current
            saved = deepcopy(self.history[int(args[-1])])
            if self.mode == "guard-fails":
                saved["version"] = 4
            return saved
        if args[0] == "rollback":
            return self.rollback(args)
        if args[0] == "template":
            return self.render(args)
        if "--no-hooks" in args:
            return self.slot_sync(args)
        if "--dry-run=server" in args:
            return self.preview()
        return self.upgrade()

    @staticmethod
    def values(args):
        return json.loads(Path(args[args.index("-f") + 1]).read_text())

    def preview(self):
        if self.mode.startswith("resume-") and self.current["version"] == 7:
            return False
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
        seed = deployment(release.API, OLD)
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
            self.clock_offset += seconds + release.COMMAND_TIMEOUT_GRACE + 40
            self.slow_reads = True
        if self.applied is None:
            row = deployment(release.API, OLD)
            row["metadata"]["uid"] = "recreated"
            self.live[release.API] = row
        row = self.live[release.API]
        upgraded = self.current["config"]["images"][release.API] == NEW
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
            del self.live[release.API]
            return False
        self.live[release.API]["spec"]["template"]["metadata"][
            "annotations"
        ].update(release._annotations(self.applied))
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
        if args[2] == f"deployment/{release.API}":
            assert release._annotations(self.live[release.API]) == {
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
        if self.mode == "rollback-route":
            self.live_slot = FORMER_SLOT
        if self.mode == "rollback-identity":
            self.live[release.API]["metadata"]["uid"] = "replaced"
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
            row = {**self.live[name], "spec": deepcopy(value)}
            row["spec"].setdefault("progressDeadlineSeconds", 600)
            if "--dry-run=server" in args:
                return row
            self.mutations.append((name, release._api_image(row)))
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


class RefreshUnitReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.unit_dir = self.root / "systemd/user"
        self.config = self.root / "refresh config.json"
        self.settings = {
            "root": str(self.root),
            "seed": {"revision": REVISION, "bundle_path": "/bundle"},
            "kubeconfig": "/own",
            "ca": "/ca.pem",
        }
        self.config.write_text(json.dumps(self.settings))
        self.embedding = OLD_EMBEDDING
        self.compared = self.root / "compared-embedding-digest"
        self.compared.write_text(OLD_EMBEDDING)
        self.journal = self.root / "refresh.json"
        self.write_binding(REVISION)
        self.checkout = repository_root()
        self.rendered = units.render_units(
            self.checkout, Path(sys.executable), self.config
        )
        self.next_elapse = f"Tue 2026-12-22 {START} UTC"
        self.active = False
        self.reachable = True
        self.can_disable = True
        self.show_overrides = {}
        launcher = str(self.checkout / "scripts/depositarai.py")
        self.argv = {
            f"{command}.service": [
                *(sys.executable, "-I", "-B", launcher),
                action,
                str(self.config),
                option,
            ]
            for command, action, option in (
                (
                    "depositarai-k3s-refresh",
                    "k3s-refresh",
                    "--record-scheduled-result",
                ),
                ("depositarai-k3s-visibility", "withdrawals", "check"),
            )
        }
        self.live_argv = dict(self.argv)

    def write_binding(self, revision):
        active = {"slot": SLOT, "revision": revision}
        self.journal.write_text(json.dumps({"active": active}))
        self.journal.chmod(0o600)

    def run_units(self, mode="--refresh-units", *comparison, paths=None):
        out, err = StringIO(), StringIO()
        if mode == "--check-refresh-units":
            paths = (str(self.root),)
        elif paths is None:
            paths = (sys.executable, str(self.config))
        with (
            patch.object(
                sys,
                "argv",
                [
                    "release",
                    mode,
                    *paths,
                    *map(str, comparison),
                ],
            ),
            patch.object(release.Path, "cwd", return_value=self.checkout),
            patch.dict(
                os.environ,
                {"XDG_CONFIG_HOME": str(self.root), "XDG_RUNTIME_DIR": ""},
            ),
            patch.object(units, "datetime") as clock,
            patch.object(
                release.source_identity,
                "require_clean_revision",
                return_value=REVISION,
            ),
            patch.object(units, "_run", side_effect=self.systemctl) as ctl,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            started = start_on(date(2026, 12, 21))
            clock.now.return_value = started + timedelta(minutes=30)
            code = release.main()
        return code, out.getvalue().splitlines(), err.getvalue(), ctl

    def unit_properties(self, name):
        hour, limit = (
            (START, "1h 16min") if "refresh" in name else ("*:05:00", "21min")
        )
        command = " ".join(self.argv[name.replace(".timer", ".service")])
        return {
            "FragmentPath": str(self.unit_dir / name),
            "DropInPaths": "",
            "ActiveState": "inactive",
            "UnitFileState": "disabled",
            "ExecStart": (
                f"{{ path={sys.executable} ; argv[]={command} ; "
                "ignore_errors=no }"
            ),
            "WorkingDirectory": str(self.checkout),
            "TimeoutStartUSec": limit,
            "TimersCalendar": (
                f"{{ OnCalendar=*-*-* {hour} UTC ; next_elapse=n/a }}"
            ),
            "NextElapseUSecRealtime": self.next_elapse if self.active else "",
            **self.show_overrides.get(name, {}),
        }

    def systemctl(self, tool, scope, action, args, *, timeout, env_extra=None):
        self.assertEqual(20, timeout)
        if tool == "kubectl":
            self.assertEqual(("--kubeconfig", "/own"), scope[:2])
            self.assertEqual(("deployment", "filtered-embedding"), args[:2])
            image = f"embedding@{self.embedding}"
            row = {"template": {"spec": {"containers": [{"image": image}]}}}
            return json.dumps({"spec": row}).encode()
        self.assertEqual(
            f"/run/user/{os.getuid()}", env_extra["XDG_RUNTIME_DIR"]
        )
        if tool == "busctl":
            unit = args[1].rpartition("/")[2]
            argv = self.live_argv[unit.replace("_2d", "-").replace("_2e", ".")]
            return json.dumps(
                {"data": [[sys.executable, argv, False]]}
            ).encode()
        if tool == "systemd-analyze":
            human = {"76min": "1h 16min", "21min": "21min"}[args[0]]
            return f"Original: {args[0]}\n   Human: {human}\n".encode()
        self.assertIn("--user", scope)
        if action == "show-environment" and not self.reachable:
            raise release.ReleaseError("systemctl show-environment failed")
        if action == "daemon-reload":
            for name, desired in self.rendered.items():
                self.assertEqual(desired, (self.unit_dir / name).read_bytes())
        if action in {"enable", "disable"}:
            if action == "disable" and not self.can_disable:
                raise release.ReleaseError("systemctl disable failed")
            self.active = action == "enable"
        if action == "show":
            selector, name = args
            properties = self.unit_properties(name)
            return "".join(
                f"{field}={properties[field]}\n"
                for field in selector.removeprefix("--property=").split(",")
            ).encode()
        return b""

    def write_installed(self, service, timer):
        self.unit_dir.mkdir(parents=True)
        installed = {units.SERVICE: service, units.TIMER: timer}
        for name, content in {**self.rendered, **installed}.items():
            (self.unit_dir / name).write_bytes(content)

    def assert_receipt(self, out, status):
        self.assertEqual(f"refresh_units={status}", out[0])
        receipt = json.loads(out[1])["release_receipt"]
        self.assertEqual(
            {
                "refresh_source_revision": REVISION,
                "refresh_units": status,
                "refresh_next_elapse": self.next_elapse,
            },
            receipt,
        )

    def assert_systemctl(self, ctl, *, hourly=False):
        self.assertEqual(
            [
                "show-environment",
                "show",
                *["stop"] * hourly,
                "daemon-reload",
                *["show"] * 4,
                *["start"] * hourly,
                "enable",
                "show",
            ],
            [
                call.args[2]
                for call in ctl.call_args_list
                if call.args[0] == "systemctl"
            ],
        )
        self.assertTrue(self.active)

    def test_drift_installs_target_units_and_records_next_elapse(self):
        command = f'{sys.executable} /previous/refresh.py "{self.config}" -s'
        service = (
            "[Service]\nWorkingDirectory=/previous\n"
            f"ExecStart={command}\nTimeoutStartSec=35min\n"
        ).encode()
        timer = b"[Timer]\nOnCalendar=*-*-* 20:10:00 UTC\n"
        self.write_installed(service, timer)
        code, out, err, ctl = self.run_units("--check-refresh-units")
        self.assertEqual(0, code, err)
        self.assertEqual(
            {
                units.SERVICE: [
                    "TimeoutStartSec",
                    "WorkingDirectory",
                    "ExecStart",
                    "bytes",
                ],
                units.TIMER: ["OnCalendar", "bytes"],
            },
            json.loads(out[0])["refresh_unit_drift"],
        )
        self.assertEqual({"show"}, {c.args[2] for c in ctl.call_args_list})
        service_path = self.unit_dir / units.SERVICE
        with service_path.open("rb") as previous:
            code, out, err, ctl = self.run_units()
            self.assertEqual(service, previous.read())
        self.assertEqual(0, code, err)
        installed = service_path.read_text()
        self.assertIn(f"WorkingDirectory={self.checkout}\n", installed)
        self.assertIn(f'"{sys.executable}" -I -B ', installed)
        self.assertIn(
            f'"{self.config}" --record-scheduled-result\n', installed
        )
        self.assert_systemctl(ctl)
        self.assert_receipt(out, "installed")

    def test_missing_refresh_settings_stop_both_unit_commands(self):
        self.write_installed(*list(self.rendered.values())[:2])
        self.config.unlink()
        for mode in ("--check-refresh-units", "--refresh-units"):
            with self.subTest(mode=mode):
                code, out, err, ctl = self.run_units(mode)
                self.assertEqual((1, []), (code, out))
                self.assertIn("refresh settings file is missing", err)
                self.assertIn("REFRESH_CONFIG", err)
                self.assertNotIn(str(self.config), err)
                ctl.assert_not_called()

    def test_release_requires_the_root_of_the_installed_refresh(self):
        self.write_installed(*list(self.rendered.values())[:2])
        other = self.root / "another"
        other.mkdir()
        self.config.write_text(
            json.dumps({**self.settings, "root": str(other)})
        )
        code, out, err, ctl = self.run_units("--check-refresh-units")
        self.assertEqual((1, []), (code, out))
        self.assertIn("refresh root", err)
        self.assertNotIn(str(other), err)
        ctl.assert_not_called()

    def test_the_units_need_absolute_paths_in_the_settings(self):
        self.write_installed(*list(self.rendered.values())[:2])
        seed = {**self.settings["seed"], "bundle_path": "~/bundle"}
        for setting, change in (
            ("ca", {"ca": "certificates/ca.pem"}),
            ("seed.bundle_path", {"seed": seed}),
        ):
            self.config.write_text(json.dumps({**self.settings, **change}))
            for mode in ("--check-refresh-units", "--refresh-units"):
                with self.subTest(setting=setting, mode=mode):
                    code, out, err, ctl = self.run_units(mode)
                    self.assertEqual((1, []), (code, out))
                    self.assertIn(f"need an absolute path: {setting})", err)
                    ctl.assert_not_called()

    def test_a_release_waits_until_the_refresh_is_stopped(self):
        self.write_installed(*list(self.rendered.values())[:2])
        for name, field, value in (
            (units.SERVICE, "ActiveState", "activating"),
            (units.TIMER, "ActiveState", "active"),
            (units.TIMER, "UnitFileState", "enabled-runtime"),
        ):
            with self.subTest(name=name, field=field):
                self.show_overrides = {name: {field: value}}
                code, out, err, _ = self.run_units("--check-refresh-units")
                self.assertEqual((1, []), (code, out))
                self.assertIn(f"disable --now {units.TIMER}", err)
        # An answer in another format says nothing about the refresh.
        for value in ("inactive\nActiveState=failed", "inactive\nOther=1"):
            with self.subTest(value=value):
                self.show_overrides = {units.TIMER: {"ActiveState": value}}
                code, out, err, _ = self.run_units("--check-refresh-units")
                self.assertEqual((1, []), (code, out))
                self.assertIn("read-back mismatch", err)
        # A refresh that failed last night has ended too.
        self.show_overrides = {units.SERVICE: {"ActiveState": "failed"}}
        self.assertEqual(0, self.run_units("--check-refresh-units")[0])

    def test_the_image_check_uses_the_namespace_of_the_refresh(self):
        self.settings["environment"] = {
            "SITE_NAMESPACE": "library",
            "DEPOSITAR_SITE": "",
        }
        self.config.write_text(json.dumps(self.settings))
        code, _, err, ctl = self.run_units()
        self.assertEqual(0, code, err)
        [scope] = [
            call.args[1]
            for call in ctl.call_args_list
            if call.args[0] == "kubectl"
        ]
        self.assertEqual(
            scope, ("--kubeconfig", "/own", "--namespace", "library")
        )

    def test_a_new_embedding_image_needs_a_comparison_result(self):
        result = self.root / "comparison.txt"
        self.embedding = NEW_EMBEDDING
        for text in ("", OLD_EMBEDDING, NEW_EMBEDDING):
            with self.subTest(text=text):
                result.write_text(text)
                paths = [result] if text else []
                code, out, err, _ = self.run_units("--refresh-units", *paths)
                self.assertEqual((1, [], False), (code, out, self.active))
                self.assertIn(f"{OLD_EMBEDDING} and {NEW_EMBEDDING}", err)
        result.write_text(f"{OLD_EMBEDDING} equals {NEW_EMBEDDING}")
        self.assertEqual(0, self.run_units("--refresh-units", result)[0])
        self.assertEqual(0, self.run_units()[0])
        # The way back needs a result too, and the service names the paths.
        self.embedding = OLD_EMBEDDING
        self.assertEqual(1, self.run_units(paths=())[0])
        run = self.run_units("--refresh-units", result, paths=())
        self.assertEqual(0, run[0])

    def test_an_unknown_old_embedding_image_keeps_the_timer_off(self):
        self.compared.unlink()
        result = self.root / "comparison.txt"
        result.write_text(OLD_EMBEDDING)
        code, _, err, _ = self.run_units("--refresh-units", result)
        self.assertIn("first record the embedding image", err)
        self.assertEqual((1, False), (code, self.active))

    def test_a_disabled_but_active_timer_can_still_refresh(self):
        self.show_overrides[units.TIMER] = {"ActiveState": "active"}
        with patch.object(units, "_run", side_effect=self.systemctl):
            self.assertTrue(units.is_on())

    def test_matching_units_are_unchanged_and_timer_is_restored(self):
        self.write_installed(*list(self.rendered.values())[:2])
        # Without paths, the command uses those of the installed service.
        code, out, err, ctl = self.run_units(paths=())
        self.assertEqual(0, code, err)
        self.assert_systemctl(ctl)
        self.assert_receipt(out, "unchanged")

    def test_a_release_moves_the_visibility_unit_to_its_own_checkout(self):
        self.write_installed(*list(self.rendered.values())[:2])
        service = self.unit_dir / units.VISIBILITY
        service.write_bytes(
            service.read_bytes().replace(b"depositarai.py", b"visibility.py")
        )
        drift = json.loads(self.run_units("--check-refresh-units")[1][0])
        self.assertEqual(
            {units.VISIBILITY: ["ExecStart", "bytes"]},
            drift["refresh_unit_drift"],
        )
        # An enabled timer pauses during the change. Another one stays off.
        self.show_overrides = {HOURLY: {"UnitFileState": "enabled"}}
        code, out, err, ctl = self.run_units()
        self.assertEqual(0, code, err)
        self.assert_receipt(out, "installed")
        self.assert_systemctl(ctl, hourly=True)
        self.assertEqual(
            [HOURLY, HOURLY],
            [
                call.args[3][0]
                for call in ctl.call_args_list
                if call.args[2] in {"stop", "start"}
            ],
        )
        self.assertEqual(self.rendered[units.VISIBILITY], service.read_bytes())

    def test_only_a_machine_like_ours_pins_the_units_to_its_cpus(self):
        for count, pinned in ((4, False), (None, False), (32, True)):
            with (
                self.subTest(count=count),
                patch.object(os, "cpu_count", return_value=count),
            ):
                units_ = units.render_units(
                    self.checkout, Path(sys.executable), self.config
                )
                for name in (units.SERVICE, units.VISIBILITY):
                    self.assertEqual(pinned, b"\nCPUAffinity=" in units_[name])
                    self.assertIn(b"\nNice=19\n", units_[name])

    def test_bootstrap_installs_missing_units_from_seed_binding(self):
        self.journal.unlink()
        with self.assertRaises(FileNotFoundError):
            refresh_binding.served_by_refresh(self.root)
        code, out, err, ctl = self.run_units()
        self.assertEqual(0, code, err)
        self.assert_systemctl(ctl)
        self.assert_receipt(out, "installed")

    def test_incumbent_binding_cannot_install_target_units(self):
        self.write_binding(BASELINE["revision"])
        code, out, err, ctl = self.run_units()
        self.assertEqual(1, code)
        self.assertIn("refresh binding revision", err)
        self.assertEqual([], out)
        self.assertFalse(self.unit_dir.exists())
        ctl.assert_not_called()

    def test_wrong_next_elapse_refuses_receipt_and_disables_timer(self):
        for value in (
            "n/a",
            "Tue 2026-12-22 20:10:00 UTC",
            f"Wed 2026-12-23 {START} UTC",
        ):
            with self.subTest(value=value):
                self.next_elapse = value
                code, out, err, ctl = self.run_units()
                self.assertEqual(1, code)
                self.assertIn("NextElapseUSecRealtime", err)
                self.assertEqual([], out)
                self.assertEqual("disable", ctl.call_args.args[2])
                self.assertFalse(self.active)

    def test_live_unit_override_refuses_before_enabling(self):
        for name, field, value in (
            (
                units.SERVICE,
                "DropInPaths",
                "/example/refresh.service.d/override.conf",
            ),
            (
                units.TIMER,
                "DropInPaths",
                "/example/refresh.timer.d/override.conf",
            ),
            (units.TIMER, "FragmentPath", "/example/refresh.timer"),
            (units.SERVICE, "WorkingDirectory", "/previous"),
            (units.SERVICE, "TimeoutStartUSec", "35min"),
            (units.SERVICE, "ExecStart", "{ path=/wrong ; argv[]=/wrong }"),
            (units.VISIBILITY, "WorkingDirectory", "/previous"),
            (
                units.TIMER,
                "TimersCalendar",
                "{ OnCalendar=*-*-* 20:10:00 UTC ; next_elapse=n/a }",
            ),
        ):
            with self.subTest(field=field, name=name):
                self.show_overrides = {
                    HOURLY: {"UnitFileState": "enabled"},
                    name: {field: value},
                }
                code, out, err, ctl = self.run_units()
                self.assertEqual(1, code)
                self.assertIn(f"{name} {field}", err)
                self.assertEqual([], out)
                # Neither timer starts a unit that failed its check.
                actions = {call.args[2] for call in ctl.call_args_list}
                self.assertIn("stop", actions)
                self.assertTrue(actions.isdisjoint({"enable", "start"}))

    def test_timer_mismatch_is_reported_even_when_disabling_fails(self):
        self.next_elapse = "n/a"
        self.can_disable = False
        code, out, err, _ = self.run_units()
        self.assertEqual(1, code)
        self.assertEqual([], out)
        self.assertIn("NextElapseUSecRealtime", err)
        self.assertIn("systemctl disable failed", err)

    def test_unreachable_manager_leaves_files_and_timer_untouched(self):
        self.write_installed(b"incumbent service", b"incumbent timer")
        self.active = True
        self.reachable = False
        code, out, err, ctl = self.run_units()
        self.assertEqual(1, code)
        self.assertIn("show-environment failed", err)
        self.assertEqual([], out)
        self.assertEqual(
            ["get", "show-environment"],
            [call.args[2] for call in ctl.call_args_list],
        )
        self.assertTrue(self.active)
        self.assertEqual(
            b"incumbent service", (self.unit_dir / units.SERVICE).read_bytes()
        )
        self.assertEqual(
            b"incumbent timer", (self.unit_dir / units.TIMER).read_bytes()
        )

    def test_live_arguments_must_preserve_config_path_as_one_argument(self):
        *command, config, option = self.argv[units.SERVICE]
        self.live_argv[units.SERVICE] = [*command, *config.split(), option]
        code, out, err, _ = self.run_units()
        self.assertEqual(1, code)
        self.assertFalse(self.active)
        self.assertEqual([], out)
        self.assertIn("ExecStart mismatch", err)


class ReleaseTests(unittest.TestCase):
    # A test can change the refresh record between Helm and the read-back.
    after_helm = None
    # It can also change the cluster and the chart before the release.
    change = None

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
            journal.write_text(json.dumps(initial))
            journal.chmod(0o600)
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
                    release.time,
                    "monotonic",
                    side_effect=lambda: fake.clock_offset,
                ),
                patch.object(release.time, "sleep", side_effect=advance),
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

    def test_release_records_only_the_page_settings(self):
        _, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        [line] = [line for line in out.splitlines() if "visitor_data" in line]
        self.assertNotIn("private", line)
        record = json.loads(line)["visitor_data"]
        self.assertEqual(REVISION, record["commit"])
        self.assertEqual(3, record["retention_days"])
        self.assertFalse(record["features"]["public_entry"])
        # Somebody can ask later who got the questions of that day.
        self.assertEqual(
            {"answer": "Example Models", "scope": None}, record["ai_services"]
        )
        self.assertEqual(
            {
                "addresses": True,
                "raw_questions": True,
                "monitoring": {
                    "questions_days": 365,
                    "access_days": 180,
                    "metrics_days": 395,
                    "countries": False,
                },
            },
            record["records"],
        )

    def test_unknown_days_are_not_a_claim_of_no_monitoring(self):
        _, code, out, err = self.run_release("no-monitoring-file")
        self.assertEqual(0, code, err)
        [line] = [line for line in out.splitlines() if "visitor_data" in line]
        self.assertNotIn(
            "monitoring", json.loads(line)["visitor_data"]["records"]
        )

    def test_monitoring_alone_can_record_a_change(self):
        fake = FakeCommands("helm-first")
        out = StringIO()
        with patch.object(subprocess, "run", fake.run), redirect_stdout(out):
            status = cli.main(["visitor-data", "--record", "fixture"])
        self.assertEqual(0, status)
        row = json.loads(out.getvalue())["visitor_data"]
        self.assertEqual(REVISION, row["commit"])
        self.assertEqual(365, row["records"]["monitoring"]["questions_days"])

    def test_broken_history_cannot_silently_reuse_the_old_days(self):
        for line in (
            "{",
            '{"visitor_data":{"at":"2027-01-19","unknown":true}}',
        ):
            with (
                patch.object(sys, "stdin", StringIO(line)),
                redirect_stdout(StringIO()),
            ):
                self.assertEqual(1, cli.main(["visitor-data", "2027-01-20"]))

    def test_history_includes_the_start_and_each_change_on_the_day(self):
        _, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        [line] = [line for line in out.splitlines() if "visitor_data" in line]
        entry = json.loads(line)["visitor_data"]
        history = StringIO()
        for day, days in [(18, 200), (19, 365), (20, 7), (20, 1), (21, 30)]:
            entry["at"] = f"2027-01-{day}T12:00:00+00:00"
            entry["records"]["monitoring"]["questions_days"] = days
            print(json.dumps({"visitor_data": entry}), file=history)
        for day, expected in [(17, []), (20, [365, 7, 1]), (22, [30])]:
            history.seek(0)
            result = StringIO()
            with patch.object(sys, "stdin", history), redirect_stdout(result):
                status = cli.main(["visitor-data", f"2027-01-{day}"])
            self.assertEqual(status, int(not expected))
            self.assertEqual(
                expected,
                [
                    json.loads(row)["records"]["monitoring"]["questions_days"]
                    for row in result.getvalue().splitlines()
                ],
            )

    def test_the_release_warns_before_helm_for_an_old_catalog(self):
        active = {
            "slot": SLOT,
            "manifest": MANIFEST,
            "revision": BASELINE["revision"],
            "bundle_path": "/example/bundle",
        }
        for version in (RECIPE_VERSION - 1, RECIPE_VERSION):
            manifest = {
                "builder": {"source_sha256": recipe_source_identity(version)}
            }
            with patch.object(
                storage,
                "bundle_manifest",
                return_value=manifest,
            ):
                _, code, out, err = self.run_release(
                    "helm-first", binding={"active": active}
                )
            self.assertEqual(0, code, err)
            warning = "update-the-site.md#after-the-first-refresh"
            self.assertEqual(
                out.count(warning), int(version != RECIPE_VERSION)
            )
            if version != RECIPE_VERSION:
                self.assertLess(
                    out.index(warning), out.index("release_revision=")
                )

    def test_first_catalog_warning_explains_the_limit_of_use_previous(self):
        manifest = {
            "builder": {
                "source_sha256": recipe_source_identity(RECIPE_VERSION - 1)
            }
        }
        for slot in ("seed", "first"):
            active = {
                "slot": slot,
                "manifest": MANIFEST,
                "bundle_path": "/example/bundle",
            }
            with (
                patch.object(
                    storage, "bundle_manifest", return_value=manifest
                ),
                redirect_stdout(StringIO()) as output,
            ):
                refresh_binding.warn_before_refresh(active)
            self.assertIn("second changed night", output.getvalue())
            self.assertIn("--use-previous", output.getvalue())
            self.assertNotIn("approval", output.getvalue())

    def test_release_moves_binding_and_retry_keeps_the_same_file(self):
        fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertTrue(fake.version.request.called)
        self.assertTrue(fake.binding_replaced)
        self.assertEqual(["download"], fake.cache)
        self.assertEqual(
            {
                "active": {
                    "slot": SLOT,
                    "manifest": MANIFEST,
                    "revision": REVISION,
                },
                "day": "2026-12-21",
            },
            fake.binding,
        )
        self.assertEqual(
            REVISION,
            json.loads(out.splitlines()[-1])["release_receipt"][
                "refresh_source_revision"
            ],
        )
        retry, code, _, err = self.run_release(
            "helm-first", binding=fake.binding
        )
        self.assertEqual(0, code, err)
        self.assertEqual(fake.binding, retry.binding)
        self.assertFalse(retry.binding_replaced)

    def test_a_retry_moves_a_binding_that_helm_left_behind(self):
        with patch.dict(os.environ, {"K3S_INCUMBENT_REVISION": REVISION}):
            fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual(REVISION, fake.binding["active"]["revision"])

    def test_a_changed_setting_reaches_the_serving_api_and_the_refresh(self):
        def change(fake):
            for row, limit in (
                (fake.live[ROUTED], "20"),
                (fake.applied, "12"),
            ):
                container = release._api_container(row)
                container["env"].append({"name": "LIMIT", "value": limit})
            container["resources"]["requests"]["memory"] = "3Gi"
            fake.applied["spec"]["strategy"] = {"type": "Recreate"}

        self.change = change
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        row = fake.live[ROUTED]
        self.assertEqual("12", settings(row)["LIMIT"])
        self.assertEqual({"type": "Recreate"}, row["spec"]["strategy"])
        requests = release._api_container(row)["resources"]["requests"]
        self.assertEqual("3Gi", requests["memory"])

        def catalog(row):
            pod = row["spec"]["template"]["spec"]
            return (
                settings(row)["SEARCH_API_BUNDLE_PATH"],
                settings(row)["SEARCH_API_MANIFEST_SHA256"],
                pod["containers"][0]["volumeMounts"],
                pod["volumes"],
            )

        # The API keeps its own catalog, and the user that may read it.
        self.assertEqual(catalog(fake.before), catalog(row))
        self.assertNotEqual(catalog(fake.applied), catalog(row))

        # The next refresh copies the template of the serving API.
        following = {
            "slot": FORMER_SLOT,
            "bundle_id": "2" * 64,
            "manifest": "",
        }
        spec = candidate_spec(deepcopy(row["spec"]), "", following)
        self.assertEqual("12", settings({"spec": spec})["LIMIT"])

    def test_a_setting_without_room_on_the_host_changes_nothing(self):
        def change(fake):
            fake.add_standby()
            container = release._api_container(fake.applied)
            container["resources"]["requests"]["cpu"] = "3"

        self.change = change
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(1, code)
        self.assertIn("scheduler capacity", err)
        self.assertEqual([], fake.mutations)

    def test_the_website_never_gets_another_key_than_the_serving_api(self):
        # The chart names "seed-key". The refresh made the other Secret.
        self.change = lambda fake: fake.keys.update({"seed-key": "bmV3"})
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(1, code)
        self.assertIn("another API key in inputs.queryCredentials", err)
        self.assertNotIn("bmV3", err)
        self.assertEqual([], fake.mutations)

    def test_a_key_from_a_file_that_ends_with_a_newline_is_the_same(self):
        with_newline = base64.b64encode(b"same\n").decode()
        self.change = lambda fake: fake.keys.update({"seed-key": with_newline})
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertIn("helm", fake.order)

    def test_the_way_back_after_a_half_finished_release_isn_t_ok(self):
        def change(fake):
            half = deployment(release.API, NEW, revision=REVISION)
            fake.current = fake.history[6] = fake.status(
                6, "deployed", NEW, half
            )

        self.change = change
        fake, code, _, err = self.run_release("failed")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn(
            "release_rollback=failed (Helm and the search API had different "
            "versions before this release)",
            err,
        )
        self.assertEqual({OLD}, images(fake.live[ROUTED]))

    def test_no_failure_of_a_half_finished_site_says_what_runs(self):
        for finished in ("Helm", "the search API"):

            def change(fake, finished=finished):
                half = deployment(release.API, NEW, revision=REVISION)
                if finished == "Helm":
                    fake.current = fake.history[6] = fake.status(
                        6, "deployed", NEW, half
                    )
                else:
                    api = release._api_container(fake.live[ROUTED])
                    api["image"] = NEW
                fake.add_standby()
                requests = release._api_container(fake.applied)["resources"]
                requests["requests"]["cpu"] = "3"

            with self.subTest(finished=finished):
                self.change = change
                fake, code, _, err = self.run_release("helm-first")
                self.assertIn("scheduler capacity", err)
                self.assertEqual([], fake.mutations)
                self.assertEqual(release.HALFWAY, code)

    def test_an_unexpected_error_during_the_change_says_that_too(self):
        for error in (BrokenPipeError(), RuntimeError()):
            with (
                self.subTest(error=error),
                patch.object(release, "record", side_effect=error),
            ):
                _, code, _, _ = self.run_release("helm-first")
                self.assertEqual(release.HALFWAY, code)

    def test_a_release_stops_the_api_of_the_day_before(self):
        self.change = FakeCommands.add_standby
        fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual(
            [(STANDBY, 0), ("upgrade", NEW), (ROUTED, NEW)], fake.mutations
        )
        self.assertIn(f"release_standby_stopped={STANDBY}", out)
        # Its catalog stays, for the way back by hand.
        self.assertIn(STANDBY, fake.live)

    def test_a_refused_release_leaves_the_api_of_the_day_before_on(self):
        self.change = FakeCommands.add_standby
        for mode in ("low-cpu", "run-deadline", "sync-extra-change"):
            with self.subTest(mode=mode):
                promoted = mode.startswith("sync")
                fake, code, _, _ = self.run_release(mode, promoted=promoted)
                self.assertEqual(1, code)
                self.assertEqual([], fake.mutations)

    @unittest.skipUnless(shutil.which("helm"), "local Helm required")
    def test_full_questions_go_off_in_the_serving_api(self):
        def chart(*options):
            rendered = helm(*options)
            self.assertEqual(0, rendered.returncode, rendered.stderr)
            [row] = (
                row
                for row in kubernetes_yaml.objects(rendered.stdout)
                if row["kind"] == "Deployment"
                and row["metadata"]["name"] == release.API
            )
            return row

        def change(fake):
            on = chart(
                "--set", "rawQuestionEvents=true,logCleanupConfirmed=true"
            )
            slot = {"slot": SLOT, "bundle_id": BUNDLE, "manifest": MANIFEST}
            spec = candidate_spec(on["spec"], "catalog", slot)
            fake.live[ROUTED]["spec"] = spec
            fake.applied["spec"] = chart()["spec"]
            pod = fake.applied["spec"]["template"]["spec"]
            for container in pod["containers"] + pod["initContainers"]:
                container["image"] = NEW

        self.change = change
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        raw = "DEPOSITAR_APP_EVENTS_RAW_TEXT"
        self.assertEqual("0", settings(fake.live[ROUTED])[raw])

    def test_a_change_from_elsewhere_stops_the_release_and_the_way_back(self):
        before = deployment(ROUTED, OLD, slot=SLOT)
        target = deployment(ROUTED, NEW, slot=SLOT)
        release._check_spec(before, before, target)
        release._check_spec(target, before, target)
        row = deepcopy(target)
        release._api_container(row)["image"] = "example.test/api:unplanned"
        for changed in (row, {**before, "metadata": {"uid": "replaced"}}):
            with self.assertRaisesRegex(commands.ReleaseError, "routed"):
                release._check_spec(changed, before, target)

    def test_unsuccessful_upgrade_preserves_incumbent_binding(self):
        for mode, answers in (("failed", ()), ("helm-first", (503,))):
            with self.subTest(mode=mode):
                fake, code, out, _ = self.run_release(mode, answers=answers)
                self.assertEqual(1, code)
                self.assertEqual(
                    BASELINE["revision"], fake.binding["active"]["revision"]
                )
                self.assertFalse(fake.binding_replaced)
                self.assertNotIn("release_receipt", out)

    def test_unexpected_record_values_block_the_release(self):
        bad_revision = {
            "slot": SLOT,
            "manifest": MANIFEST,
            "revision": "e" * 40,
        }
        bad_slot = {**bad_revision, "slot": "seed,images.web=other"}
        for binding, reason in (
            ({"active": bad_slot}, "refresh journal active slot"),
            ({"active": bad_revision}, "incumbent refresh binding revision"),
            (
                {
                    "active": {
                        **bad_revision,
                        "revision": BASELINE["revision"],
                    },
                    "pending": {},
                },
                "refresh journal active slot",
            ),
        ):
            with self.subTest(reason=reason):
                fake, code, _, err = self.run_release(
                    "helm-first", binding=binding
                )
                self.assertEqual(1, code)
                self.assertIn(reason, err)
                self.assertEqual([], fake.calls)
                self.assertEqual(binding, fake.binding)

    def assert_reports_a_changed_site(self, after_helm):
        with patch.object(self, "after_helm", after_helm):
            fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(release.HALFWAY, code)
        self.assertEqual(7, fake.current["version"])
        self.assertIn("Helm upgraded but refresh binding update failed", err)
        self.assertNotIn("release_receipt", out)

    def test_a_damaged_record_after_helm_doesn_t_hide_the_release(self):
        nested = "[" * 20_000
        for record in ("[]", "{}", '{"active": []}', '{"active', nested):
            with self.subTest(record=record[:20]):
                self.assert_reports_a_changed_site(
                    lambda journal, record=record: journal.write_text(record)
                )
        self.assert_reports_a_changed_site(Path.unlink)

    def test_a_concurrent_catalog_change_stops_the_binding_write(self):
        def changed(journal):
            record = json.loads(journal.read_text())
            record["active"]["manifest"] = "a" * 64
            journal.write_text(json.dumps(record))

        self.assert_reports_a_changed_site(changed)

    def test_a_lost_refresh_account_doesn_t_hide_the_release(self):
        for error in (KeyError("no such user ID"), PermissionError("root")):
            lost = patch.object(refresh_binding, "as_owner", side_effect=error)
            with self.subTest(error=error):
                try:
                    self.assert_reports_a_changed_site(
                        lambda _journal, lost=lost: lost.start()
                    )
                finally:
                    lost.stop()

    def test_a_record_of_another_catalog_changes_nothing(self):
        for manifest_sha256 in ("c" * 64, MANIFEST + "\n", None):
            with self.subTest(manifest=manifest_sha256):
                active = {
                    "slot": SLOT,
                    "manifest": manifest_sha256,
                    "revision": BASELINE["revision"],
                }
                binding = {"active": active}
                fake, code, _, err = self.run_release(
                    "helm-first", binding=binding
                )
                self.assertEqual(1, code)
                self.assertIn("routed API manifest", err)
                self.assertEqual(6, fake.current["version"])
                self.assertEqual(binding, fake.binding)

    def test_promotion_syncs_incumbent_values_before_upgrade(self):
        fake, code, out, err = self.run_release("helm-first", promoted=True)
        self.assertEqual(0, code, err)
        [listing] = [a for a, _ in fake.calls if a[0] == "list"]
        self.assertNotIn("--all", listing)
        self.assertIn("--pending", listing)
        self.assertIn("--failed", listing)
        renders = [a for a, _ in fake.calls if a[0] == "template"]
        self.assertEqual(2, len(renders))
        for args in renders:
            self.assertIn("--kube-version", args)
        config = deepcopy(fake.previous["config"])
        config["refresh"]["slot"] = SLOT
        self.assertEqual(
            [("slot-sync", config), ("upgrade", NEW), (ROUTED, NEW)],
            fake.mutations,
        )
        self.assertEqual(SLOT, fake.live_slot)
        self.assertIn("release_slot_sync=ok", out)
        self.assertIn("release_slot_sync_revision=7", out)
        self.assertIn("release_revision=8", out)
        upgrades = [a for a, _ in fake.calls if a[0] == "upgrade"]
        self.assertEqual(3, len(upgrades))  # preview, slot-sync and release
        for args in upgrades[1:]:
            self.assertEqual(release.WAIT, tuple(args[-len(release.WAIT) :]))

    def test_interrupted_slot_sync_rolls_forward(self):
        for mode in ("resume-failed", "resume-pending"):
            with self.subTest(mode=mode):
                fake, code, out, err = self.run_release(mode, promoted=True)
                self.assertEqual(0, code, err)
                self.assertEqual(
                    [
                        ("helm", ["rollback", "fixture", "7"]),
                        ("upgrade", NEW),
                        (ROUTED, NEW),
                    ],
                    fake.mutations,
                )
                self.assertIn("release_slot_sync=resumed", out)
                self.assertIn("release_slot_sync_revision=8", out)
                self.assertIn("release_revision=9", out)

    def test_failed_slot_sync_reports_without_rollback(self):
        for mode, guard in (
            ("sync-fails", "helm upgrade failed"),
            ("sync-readback", "slot-sync Helm read-back"),
        ):
            with self.subTest(mode=mode):
                fake, code, out, err = self.run_release(mode, promoted=True)
                self.assertEqual(release.HALFWAY, code)
                self.assertIn(guard, err)
                self.assertIn("release_slot_sync=failed", out)
                self.assertEqual(["slot-sync"], [m[0] for m in fake.mutations])

    def test_slot_sync_requires_the_incumbent_chart(self):
        fake, code, out, err = self.run_release(
            "helm-first", promoted=True, incumbent_chart=False
        )
        self.assertEqual(1, code)
        self.assertIn("incumbent chart required for slot-sync", err)
        self.assertNotIn("release_slot_sync=", out)
        self.assertEqual([], fake.mutations)

    def test_route_reads_require_a_service_read_back(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        with self.assertRaisesRegex(
            commands.ReleaseError, "missing Service read-back"
        ):
            transaction.route_selector()
        original = service(SLOT)
        replaced = deepcopy(original)
        replaced["metadata"]["uid"] = "other"
        replies = [json.dumps(row).encode() for row in (original, replaced)]
        with patch.object(transaction, "kube", side_effect=replies):
            transaction.check_route()
            with self.assertRaisesRegex(commands.ReleaseError, "identity"):
                transaction.check_route()

    def test_input_changes_restart_the_edge_except_for_the_live_switch(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        edge = deployment("public-edge", OLD, annotations={})
        volumes = edge["spec"]["template"]["spec"]["volumes"]
        volumes.append({"name": "entry-mode", "configMap": {"name": "mode"}})

        def checksum(version, mode):
            def identity(action, kind, name, *args, **options):
                return f"uid {mode if name == 'mode' else version}".encode()

            with patch.object(transaction, "kube", side_effect=identity):
                return transaction.pin_input_checksums({"public-edge": edge})

        self.assertNotEqual(checksum(1, 1), checksum(2, 1))
        self.assertEqual(checksum(1, 1), checksum(1, 2))

    def test_replacing_an_immutable_input_still_restarts_the_edge(self):
        transaction = release.Release("fixture", "fixture", SLOT)
        edge = deployment("public-edge", OLD, annotations={})
        with patch.object(
            transaction, "kube", return_value=b"uid 1 true"
        ) as lookup:
            rows = {"public-edge": edge}
            original = transaction.pin_input_checksums(rows)
            lookup.return_value = b"uid 2 true"
            self.assertEqual(original, transaction.pin_input_checksums(rows))
            lookup.return_value = b"another 2 true"
            self.assertNotEqual(
                original, transaction.pin_input_checksums(rows)
            )

    def test_an_unchanged_routed_api_needs_no_patch(self):
        def unchanged(fake):
            fake.live[ROUTED]["spec"] = deepcopy(fake.applied["spec"])
            catalog = fake.before["spec"]
            fake.live[ROUTED]["spec"] = candidate_spec(
                fake.live[ROUTED]["spec"], *release.served_catalog(catalog)
            )
            fake.live[ROUTED]["spec"]["progressDeadlineSeconds"] = 600

        self.change = unchanged
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual([], fake.routed_specs)

    def test_equal_slots_skip_sync(self):
        fake, code, out, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertNotIn(7, fake.history)
        self.assertIn("release_revision=7", out)
        conflict = {
            "refresh": {"slot": SLOT},
            "cutover": {"refreshSlot": "seed"},
        }
        with self.assertRaisesRegex(commands.ReleaseError, "disagree"):
            stored_slot(conflict)

    def test_unplanned_renders_and_failed_revisions_refuse_first(self):
        for mode, guard, promoted in (
            ("sync-extra-change", "slot-sync render diff", True),
            ("sync-chart-mismatch", "incumbent chart and values", True),
            ("sync-wrong-selector", "slot-sync Service selector", True),
            ("resume-upgrade", "slot-sync resume target", True),
            ("resume-failed", "incumbent Helm status", False),
        ):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode, promoted=promoted)
                self.assertEqual(1, code)
                self.assertIn(guard, err)
                self.assertEqual([], fake.mutations)

    def test_rollback_restores_the_old_keys_of_the_synced_chart(self):
        def previous_chart(fake):
            config = fake.previous["config"]
            config["cutover"] = {
                "refreshSlot": config.pop("refresh")["slot"],
                "publicOrigin": "https://search.example.org",
                "nodeName": "fixture",
                "office": {"precheck": True},
            }
            config["monitoring"] = False
            config["sourceLogExpiryReady"] = True
            config["entryPolicy"] = {"session_limit": 7}

        self.change = previous_chart
        fake, code, _, err = self.run_release("failed", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("release_rollback=ok", err)
        old = deepcopy(fake.previous["config"])
        old["cutover"]["refreshSlot"] = SLOT
        self.assertEqual(old, fake.history[7]["config"])
        self.assertEqual(old, fake.current["config"])
        self.assertEqual(SLOT, fake.live_slot)
        self.assertIn(("upgrade", NEW), fake.mutations)

    def test_failed_upgrade_rolls_back_to_sync_and_restores_drain(self):
        fake, code, _, err = self.run_release("failed", promoted=True)
        self.assertEqual(1, code)
        self.assertIn("release_rollback=ok", err)
        self.assertIn(("helm", ["rollback", "fixture", "7"]), fake.mutations)
        self.assertEqual(9, fake.current["version"])
        self.assertEqual(fake.history[7]["config"], fake.current["config"])
        self.assertEqual(SLOT, fake.live_slot)
        [rollback] = [a for a, _ in fake.calls if a[0] == "rollback"]
        self.assertEqual(commands.HELM_HISTORY, tuple(rollback[-2:]))
        # Incumbent, sync, upgrade and rollback revisions stay in history.
        self.assertGreaterEqual(int(commands.HELM_HISTORY[1]), 4)
        # The routed drain settings roll and are restored with the image.
        rolled, restored = fake.routed_specs
        self.assertEqual(NEW, release._api_image(rolled))
        self.assertEqual(REVISION, settings(rolled)["SOURCE_REVISION"])
        self.assertEqual(
            {"preStop": {"sleep": {"seconds": 8}}},
            release._api_container(rolled)["lifecycle"],
        )
        self.assertEqual(145, release._grace(rolled))
        self.assertEqual(OLD, release._api_image(restored))
        self.assertEqual(45, release._grace(restored))
        self.assertEqual(fake.before["spec"], restored["spec"])

    def test_capacity_refusal_precedes_upgrade(self):
        fake, code, out, _ = self.run_release("low-cpu")
        self.assertEqual(1, code)
        self.assertEqual([], fake.mutations)
        self.assertIn('"reasons": ["cpu"]', out)

    def test_one_more_replica_must_fit_without_a_template_change(self):
        runner = release.Release("fixture", "fixture", None)
        original = deployment("web", OLD)
        desired = deepcopy(original)
        desired["spec"]["replicas"] = 2
        history = {
            "info": {"status": "deployed"},
            "manifest": json.dumps(original),
        }
        inventory = {
            "service": service("seed"),
            "deployments": {"items": [original]},
            "nodes": {
                "items": [
                    {
                        "metadata": {"name": "fixture"},
                        "status": {
                            "allocatable": {"cpu": "3", "memory": "8Gi"}
                        },
                    }
                ]
            },
            "pods": {
                "items": [scheduled_pod({"cpu": "2", "memory": "2Gi"}, "web")]
            },
        }
        with (
            patch.object(runner, "helm", return_value=b'[{"name":"fixture"}]'),
            patch.object(runner, "status", return_value=history),
            patch.object(runner, "kube") as kube,
            self.assertRaisesRegex(release.ReleaseError, "scheduler capacity"),
        ):
            kube.side_effect = lambda _, kind, *args, **kw: json.dumps(
                inventory[kind]
            ).encode()
            runner.plan({"web": desired})

    def test_release_capacity_uses_seed_scale_down_to_fit_web_rollout(self):
        incumbent = {
            name: deployment(name, OLD)
            for name in (release.API, "public-edge", "web")
        }
        incumbent["public-edge"]["spec"]["strategy"] = {"type": "Recreate"}
        requests = {
            release.API: "2",
            "public-edge": "2250m",
            "web": "1",
            ROUTED: "2",
        }
        live = {**incumbent, ROUTED: deployment(ROUTED, OLD, slot=SLOT)}
        for name, row in live.items():
            release._api_container(row)["resources"]["requests"]["cpu"] = (
                requests[name]
            )
        desired = deepcopy(incumbent)
        for name in ("public-edge", "web"):
            release._api_container(desired[name])["image"] = NEW
        recorded = deepcopy(incumbent)
        # Helm history can disagree with the requests in the live template.
        release._api_container(recorded["public-edge"])["resources"][
            "requests"
        ]["cpu"] = "3"
        history = {
            "info": {"status": "deployed"},
            "manifest": "\n---\n".join(map(json.dumps, recorded.values())),
        }
        inventory = {
            "service": service(SLOT),
            "deployments": {"items": list(live.values())},
            "deployment": live[ROUTED],
            "secret": "c2FtZQ==",
            "nodes": {
                "items": [
                    {
                        "metadata": {"name": "fixture"},
                        "status": {
                            "allocatable": {"cpu": "8175m", "memory": "12Gi"}
                        },
                    }
                ]
            },
            "pods": {
                "items": [
                    scheduled_pod({"cpu": cpu, "memory": "2Gi"}, name)
                    for name, cpu in requests.items()
                ]
            },
            "replicasets": {
                "items": [
                    {
                        "metadata": {
                            "uid": name,
                            "ownerReferences": [
                                {
                                    "kind": "Deployment",
                                    "uid": row["metadata"]["uid"],
                                    "controller": True,
                                }
                            ],
                        }
                    }
                    for name, row in live.items()
                ]
            },
        }
        runner = release.Release("fixture", "fixture", SLOT)
        for replicas, edge_cpu, status, reasons, largest in (
            (0, "2250m", "ok", [], ("web", 1000, 2048)),
            (1, "2250m", "refused", ["cpu"], ("web", 1000, 2048)),
            (0, "5300m", "refused", ["cpu"], ("public-edge", 3050, 0)),
        ):
            with self.subTest(replicas=replicas, edge_cpu=edge_cpu):
                desired[release.API]["spec"]["replicas"] = replicas
                release._api_container(desired["public-edge"])["resources"][
                    "requests"
                ]["cpu"] = edge_cpu
                out = StringIO()
                with (
                    patch.object(
                        runner, "helm", return_value=b'[{"name":"fixture"}]'
                    ),
                    patch.object(runner, "status", return_value=history),
                    patch.object(
                        runner,
                        "kube",
                        side_effect=lambda _verb, kind, *_options, **_kwargs: (
                            json.dumps(inventory[kind]).encode()
                        ),
                    ) as kube,
                    redirect_stdout(out),
                ):
                    if reasons:
                        with self.assertRaisesRegex(
                            release.ReleaseError, "scheduler capacity"
                        ):
                            runner.plan(desired)
                    else:
                        runner.plan(desired)
                self.assertEqual(
                    not replicas,
                    any(
                        call.args[1] == "replicasets"
                        for call in kube.call_args_list
                    ),
                )
                report = json.loads(out.getvalue())
                self.assertEqual(status, report["capacity_preflight"])
                self.assertEqual(reasons, report["reasons"])
                self.assertEqual(925, report["free_cpu_m"])
                self.assertEqual(
                    2000 * (1 - replicas), report["scale_down_credit_cpu_m"]
                )
                self.assertEqual(
                    2048 * (1 - replicas),
                    report["scale_down_credit_memory_mi"],
                )
                self.assertEqual(100, report["cpu_reserve_m"])
                self.assertEqual(
                    dict(
                        zip(
                            ("deployment", "cpu_m", "memory_mi"),
                            largest,
                            strict=True,
                        )
                    ),
                    report["largest_cpu_surge"],
                )

    def test_waits_for_new_endpoint_under_live_grace_budget(self):
        fake, code, out, err = self.run_release("slow-endpoint")
        self.assertEqual(0, code, err)
        self.assertEqual(2, fake.endpoint_reads)
        peer, port = fake.connect.call_args.args
        self.assertEqual(("192.0.2.10", 8000), (peer, port))
        self.assertEqual(2, fake.version.request.call_count)
        fake.version.request.assert_called_with(
            "GET",
            "/v1/version",
            headers={"Authorization": "Bearer fixture-key"},
        )
        self.assertIn("routed_version_baseline=ok", out)
        self.assertIn("routed_version_attempts=1", out)

    def test_endpoint_wait_needs_the_ready_new_pod_only(self):
        for mode, reads in (
            ("endpoint-unready", 2),
            ("old-still-running", 2),
            ("failed-leftover", 1),
        ):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode)
                self.assertEqual(0, code, err)
                self.assertEqual(reads, fake.endpoint_reads)

    def test_version_retries_transport_errors_on_first_attempt(self):
        for error in (
            ConnectionRefusedError,
            ConnectionResetError,
            TimeoutError,
        ):
            with self.subTest(error=error):
                _, code, out, err = self.run_release(
                    "helm-first", answers=(error(),)
                )
                self.assertEqual(0, code, err)
                self.assertIn("routed_version_attempts=2\n", out)
                self.assertIn("routed_version_stale_answers=0\n", out)
                self.assertIn(
                    f"routed_version_first_error={error.__name__}\n", out
                )

    def test_version_fails_on_second_attempt_transport_error(self):
        for first_answer, stale, first_error in (
            (BASELINE, 1, "ConnectionResetError"),
            (TimeoutError(), 0, "TimeoutError"),
        ):
            with self.subTest(first_answer=first_answer):
                _, code, out, err = self.run_release(
                    "helm-first",
                    answers=(first_answer, ConnectionResetError()),
                )
                self.assertEqual(1, code)
                self.assertIn("routed version transport", err)
                self.assertIn("routed_version_attempts=2\n", out)
                self.assertIn(f"routed_version_stale_answers={stale}\n", out)
                self.assertIn(
                    f"routed_version_first_error={first_error}\n", out
                )

    def test_version_retries_answers_from_the_incumbent_pod(self):
        stale = (BASELINE, BASELINE)
        _, code, out, err = self.run_release("helm-first", answers=stale)
        self.assertEqual(0, code, err)
        self.assertIn("routed_version_attempts=3", out)
        self.assertIn("routed_version_stale_answers=2", out)
        self.assertIn("routed_version_first_error=none\n", out)

    def test_version_http_503_fails_without_retry(self):
        fake, code, out, err = self.run_release("helm-first", answers=(503,))
        self.assertEqual(1, code)
        self.assertIn("routed HTTP 503", err)
        self.assertIn("routed_version_attempts=1", out)
        self.assertIn("routed_version_first_error=routed HTTP 503", out)
        fake.responses[1].read.assert_not_called()
        self.assertEqual(3, len(fake.responses))

    def test_rollback_checks_the_incumbent_contract_through_the_service(self):
        old = {
            **BASELINE,
            "conversation_contract_version": (
                verify.CONVERSATION_CONTRACT_VERSION - 1
            ),
        }
        self.change = lambda fake: fake.answers.__setitem__(0, old)
        fake, code, _, err = self.run_release("helm-first", answers=(503, old))
        self.assertEqual(1, code)
        self.assertEqual([], fake.answers)
        self.assertIn("release_rollback=ok", err)

    def test_rollback_cannot_confirm_a_missing_or_different_reply(self):
        for answer in (503, {}, *({**BASELINE, k: None} for k in VERSION)):
            with self.subTest(answer=answer):
                fake, code, _, err = self.run_release(
                    "helm-first", answers=(503, answer)
                )
                self.assertEqual(release.HALFWAY, code)
                self.assertIn("release_rollback=failed", err)
                self.assertIn("rollback version check", err)
                self.assertEqual([], fake.answers)

    def test_rollback_without_a_baseline_is_unverified(self):
        for baseline in (503, {"revision": BASELINE["revision"]}):
            with self.subTest(baseline=baseline):
                self.change = lambda fake: fake.answers.__setitem__(
                    0, baseline
                )
                fake, code, _, err = self.run_release(
                    "helm-first", answers=(503, BASELINE)
                )
                self.assertEqual(release.HALFWAY, code)
                self.assertEqual(8, fake.current["version"])
                self.assertIn("release_rollback=failed", err)
                self.assertIn("routed version baseline unavailable", err)

    def test_rollback_stops_if_only_the_new_revision_answers(self):
        fake, code, _, err = self.run_release(
            "helm-first", answers=(503, *([VERSION] * 100))
        )
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("release_rollback=failed", err)
        self.assertIn("routed version budget", err)
        self.assertEqual(8, fake.current["version"])

    def test_version_mismatch_rolls_back(self):
        for key in VERSION:
            with self.subTest(key=key):
                answer = {**VERSION, key: "c"}
                fake, code, out, err = self.run_release(
                    "helm-first", answers=(answer,)
                )
                self.assertEqual(1, code)
                self.assertIn("routed version mismatch", err)
                self.assertIn("release_rollback=ok", err)
                self.assertIn("routed_version_attempts=1", out)
                self.assertIn("routed_version_stale_answers=0", out)
                self.assertEqual(8, fake.current["version"])

    def test_version_reads_refuse_a_missing_service_or_refresh(self):
        transaction = release.Release("fixture", "fixture", "")
        with (
            patch.object(transaction, "kube", return_value=b""),
            self.assertRaisesRegex(
                commands.ReleaseError, "missing routed API Service"
            ),
        ):
            transaction.routed_service()
        row = deployment(ROUTED, OLD, slot=SLOT)
        with (
            patch.dict(
                os.environ,
                {
                    "K3S_RELEASE_REVISION": REVISION,
                    "XDG_CONFIG_HOME": "/nonexistent",
                },
            ),
            self.assertRaisesRegex(commands.ReleaseError, "is not installed"),
        ):
            verify._version_plan(row, MANIFEST, Path("/nonexistent"))

    def test_install_checks_the_key_of_its_own_site_without_a_timer(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            key = root / "key"
            key.write_text("a" * 64)
            key.chmod(0o600)
            (root / "refresh-settings.json").write_text(
                json.dumps({"api_key": str(key)})
            )
            row = deployment(ROUTED, OLD, slot=SLOT)
            with (
                patch.dict(
                    os.environ,
                    {
                        "K3S_RELEASE_REVISION": REVISION,
                        "SITE_FOLDER_LOCK_FD": "4",
                    },
                ),
                patch.object(verify, "installed_refresh") as timer,
            ):
                selected, _ = verify._version_plan(row, MANIFEST, root)
            timer.assert_not_called()
            self.assertEqual(selected, "a" * 64)

    def test_the_api_key_and_its_settings_have_a_fixed_format(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        key, settings = root / "key", root / "settings.json"
        unit = root / "systemd/user" / units.SERVICE
        unit.parent.mkdir(parents=True)
        unit.write_text(f"[Service]\nExecStart=python x {settings} --last\n")
        environment = {
            "K3S_RELEASE_REVISION": REVISION,
            "XDG_CONFIG_HOME": str(root),
        }

        def read(secret, *, padding=""):
            key.write_text(secret)
            key.chmod(0o600)
            settings.write_text(json.dumps({"api_key": str(key)}) + padding)
            row = deployment(ROUTED, OLD, slot=SLOT)
            return verify._version_plan(row, MANIFEST, root)[0]

        with patch.dict(os.environ, environment):
            self.assertEqual("f" * 64, read("f" * 64 + "\n"))
            for secret in ("f" * 63 + "\n", "f" * 62 + "\r\n", "f" * 66):
                with (
                    self.subTest(secret=secret),
                    self.assertRaises(ValueError),
                ):
                    read(secret)
            with self.assertRaisesRegex(ValueError, "too_large"):
                read("f" * 64, padding=" " * units.MAX_BYTES)

    def test_helm_finishes_first(self):
        fake, code, _, err = self.run_release("helm-first")
        self.assertEqual(0, code, err)
        self.assertEqual(["helm", "api"], fake.order)
        self.assertEqual({NEW}, images(fake.live[ROUTED]))

    def test_api_finishes_first(self):
        fake, code, _, err = self.run_release("api-first")
        self.assertEqual(0, code, err)
        self.assertEqual(["api", "helm"], fake.order)

    def test_last_line_reports_the_upgrade_and_rollback_together(self):
        for mode, failure, outcome in (
            ("helm-first", "the new API failed verification", "succeeded"),
            ("guard-fails", "the API rollout failed", "was refused"),
            ("patch-fails", "the API rollout failed", "failed"),
        ):
            with self.subTest(mode=mode):
                _, code, _, err = self.run_release(mode, answers=(503,))
                self.assertEqual(
                    1 if outcome == "succeeded" else release.HALFWAY, code
                )
                self.assertEqual(
                    f"Helm finished, but {failure} and rollback {outcome}.",
                    err.splitlines()[-1],
                )

    def test_helm_failed_rolls_back(self):
        self.assert_full_rollback("failed")

    def test_a_failed_rollback_guard_performs_zero_rollback_mutations(self):
        fake, code, _, err = self.run_release("guard-fails")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn("release_rollback=refused (rollback Helm history)", err)
        self.assertEqual([("upgrade", NEW), (ROUTED, NEW)], fake.mutations)

    def test_route_and_identity_guards_refuse_before_rollback_mutations(self):
        for mode, guard in (
            ("rollback-route", "Service slot"),
            (
                "rollback-identity",
                f"rollback Deployment identity {release.API}",
            ),
        ):
            with self.subTest(mode=mode):
                fake, code, _, err = self.run_release(mode)
                self.assertEqual(release.HALFWAY, code)
                self.assertIn(f"release_rollback=refused ({guard})", err)
                self.assertEqual(
                    [("upgrade", NEW), (ROUTED, NEW)], fake.mutations
                )

    def test_rollback_restores_annotations_after_helm_deletes_them(self):
        fake = self.assert_full_rollback("late-failure")
        self.assertEqual(
            ["helm", "api", "api-restored", "seed-rollout"], fake.order
        )
        self.assertEqual(
            {RESTART: "saved"}, release._annotations(fake.live[release.API])
        )

    def test_rollback_waits_for_the_annotation_rollout(self):
        fake, code, _, err = self.run_release("seed-rollout-unfinished")
        self.assertEqual(release.HALFWAY, code)
        self.assertIn(
            f"release_rollback=failed (Deployment {release.API} "
            "annotations rollout)",
            err,
        )
        self.assertEqual("seed-rollout", fake.order[-1])
        self.assertEqual(
            {RESTART: "saved"}, release._annotations(fake.live[release.API])
        )

    def test_rollback_restores_annotations_on_a_recreated_deployment(self):
        fake, code, _, err = self.run_release("removed-deployment", slot="")
        self.assertEqual(1, code)
        self.assertIn("release_rollback=ok", err)
        row = fake.live[release.API]
        self.assertEqual("recreated", row["metadata"]["uid"])
        self.assertEqual({RESTART: "saved"}, release._annotations(row))

    def test_helm_overrun_keeps_annotation_and_routed_reserves(self):
        fake = self.assert_full_rollback(
            "rollback-budget", result="failed (Helm rollback)"
        )
        rollout = ["rollout", "status", f"deployment/{ROUTED}"]
        args, timeout = [c for c in fake.calls if c[0][:3] == rollout][-1]
        self.assertGreaterEqual(timeout, 60)
        self.assertEqual(
            timeout - 10,
            int(args[-1].removeprefix("--timeout=").removesuffix("s")),
        )

    def test_run_deadline_refuses_before_mutation(self):
        fake, code, out, err = self.run_release("run-deadline")
        self.assertEqual(1, code)
        self.assertIn("release run deadline before Helm upgrade", err)
        self.assertIn("release_worst_case_seconds=", out)
        self.assertEqual([], fake.mutations)

    def test_annotation_write_failure_reports_failed_rollback(self):
        self.assert_full_rollback("patch-fails", result="failed")

    def test_annotations_read_back_after_patch(self):
        self.assert_full_rollback("annotations-lost", result="failed")

    def test_rollback_reads_back_routed_images_and_ready_replicas(self):
        for mode in ("rollback-unready", "rollback-wrong-image"):
            with self.subTest(mode=mode):
                fake = self.assert_full_rollback(mode, result="failed")
                self.assertIn("api-restored", fake.order)

    def test_only_kubectl_failures_retain_bounded_stderr(self):
        _, code, _, err = self.run_release("both-fail")
        self.assertEqual(1, code)
        self.assertIn("kubectl detail", err)
        self.assertNotIn("helm detail", err)
        self.assertIn("release_helm=failed", err)
        self.assertNotIn("x" * commands.STDERR_LIMIT, err)

    def test_input_lookup_failure_keeps_subprocess_diagnostics_private(self):
        transaction = release.Release("fixture", "fixture", "")
        row = deployment("public-edge", NEW)
        row["spec"]["template"]["spec"]["volumes"] = [
            {"secret": {"secretName": "fixture-tls"}}
        ]
        err = StringIO()
        failed = subprocess.CalledProcessError(
            1,
            ["kubectl", "get", "secret", "fixture-tls"],
            stderr=b"fixture detail",
        )
        with (
            patch.object(subprocess, "run", side_effect=failed),
            redirect_stderr(err),
            self.assertRaisesRegex(
                commands.ReleaseError, "kubectl get failed"
            ),
        ):
            transaction.pin_input_checksums({"public-edge": row})
        self.assertEqual("", err.getvalue())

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
            timeout=205,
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
            "--cleanup-on-fail --history-max --history-max=1"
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
                self.assertIn(
                    "Service selector for a later copy requires a slot", err
                )

    def test_helm_failure_before_revision_skips_api_patch_and_refuses_rollback(
        self,
    ):
        fake, code, _, err = self.run_release("no-revision")
        self.assertEqual(release.HALFWAY, code)
        self.assertEqual([("upgrade", NEW)], fake.mutations)
        self.assertIn("release_rollback=refused (rollback Helm revision)", err)

    def assert_full_rollback(self, mode, *, result="ok"):
        fake, code, _, err = self.run_release(mode)
        self.assertEqual(1 if result == "ok" else release.HALFWAY, code)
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
            self.assertEqual({OLD}, images(fake.live[ROUTED]))
        return fake
