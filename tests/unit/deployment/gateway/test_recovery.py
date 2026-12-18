"""Resuming and aborting an interrupted switch with real private records.

The switch fixture runs a real switch from release A to this checkout's
release B and injects one failure; each test then resumes the switch from
B's checkout or aborts it from A's. A has sealed records of its own here,
so an abort can route it again. Docker is a small fake that tracks gateway
containers, so each test shows which gateway serves and when.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest import mock

import pytest

from search.operations import lifecycle, state
from search.operations.catalog import backend, execution
from search.operations.deployment import composition
from search.operations.deployment.gateway import (
    activation,
    bindings,
    recovery,
    switch,
)
from search.operations.deployment.release import runtime as release_runtime
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.catalog.test_legacy_query import FESS_V8
from tests.unit.deployment.gateway import test_preparation as preparation_tests
from tests.unit.deployment.gateway import test_switch as switch_tests
from tests.unit.deployment.test_composition import catalog

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]

A_REVISION = "1" * 40
A_RELEASE = "depositar-ai-release-" + "b" * 12 + "-" + A_REVISION[:12]
A_ROUTE = b"A\n"
A_GATEWAY = switch_tests.ROUTED_GATEWAY
INGRESS, INGRESS_ID = switch_tests.INGRESS, switch_tests.INGRESS_ID
# Containers each `compose up` creates, in order.
STARTED = ("e" * 64, "c" * 64, "9" * 64)
# Commands that remove or start a gateway.
OUTAGE = {"stop", "rm", "rm-force", "up"}
ROOT = Path(__file__).resolve().parents[4]

STAGE_IMAGES = """
from dataclasses import replace
import json
from pathlib import Path
import sys

from search.operations.deployment import source_bundle
from search.operations.deployment.images import build, staging
from search.operations.state import locked_state
from tests.unit.deployment.images.fixtures import FakeDocker
from tests.unit.deployment.test_composition import product

revision, root, prefix = sys.argv[1:]
repo = Path.cwd()
config = replace(product(), state_root=Path(root))
plan = source_bundle.committed_source_plan(repo, revision)
docker = FakeDocker(root, plan)
for image in docker.images.values():
    image["Id"] = "sha256:" + prefix + image["Id"][8:]
with locked_state(config) as store:
    authority = staging.stage_product_images(
        config, store, revision, repo_root=repo, docker_runner=docker,
    )
gateway = docker.images["web-nginx"]
print(json.dumps([plan, authority, {
    gateway["Id"]: gateway, build.TAGS["web-nginx"] + revision: gateway,
}]))
"""


def _write(parent_fd, records):
    """Write ``{path: value}``; bytes are written raw, dicts as JSON."""
    for path, value in records.items():
        *directories, name = path.split("/")
        opened = []
        fd = parent_fd
        try:
            for directory in directories:
                fd = private_io.open_child_directory(
                    fd, directory, create=directory not in os.listdir(fd)
                )
                opened.append(fd)
            if type(value) is bytes:
                private_io.write_file(fd, name, value, max_bytes=4096)
            else:
                private_io.write_json(fd, name, value, max_bytes=1024**2)
        finally:
            for descriptor in reversed(opened):
                os.close(descriptor)


@unittest.skipIf(os.geteuid() == 0, "gateway operator requires non-root")
class SwitchRecoveryTests(unittest.TestCase):
    prepare = preparation_tests.GatewayActivationFixture.prepare
    mock_source = preparation_tests.GatewayActivationFixture.mock_source
    models = preparation_tests.GatewayActivationFixture.models
    query = preparation_tests.GatewayActivationFixture.query
    runtime_inventory = (
        preparation_tests.GatewayActivationFixture.runtime_inventory
    )
    probe = switch_tests.GatewaySwitchTests.probe
    names = switch_tests.GatewaySwitchTests.names
    generation_response = switch_tests.GatewaySwitchTests.generation_response

    def setUp(self, *, native_public=False, mixed_catalog=False):
        self.mixed_catalog = mixed_catalog
        self.native_public = native_public
        self.containers = {A_GATEWAY: True}
        self.next_ids = list(STARTED)
        self.identities = {}
        self.helpers = b""
        self.refuse_phase = self.kill_phase = None
        # Whether a started gateway's health command fails.
        self.unready = False
        sources = self.git_sources() if mixed_catalog else {}
        switch_tests.GatewaySwitchTests.setUp(
            self, native_public=native_public, **sources
        )
        self.load.return_value = replace(self.peer, project=A_RELEASE)
        self.loaded = []
        mock.patch.object(
            recovery.release_peer,
            "load_recorded",
            side_effect=self.load_recorded,
        ).start()
        fixture = self

        class Host:
            """A host view; a routed one proves its gateway's container."""

            def __init__(self, *args, **kwargs):
                self.lease = self.last = None
                self.gateway_id = kwargs.get("gateway_id")
                fixture.hosts.append((self.gateway_id, kwargs.get("peer")))

            def verify_peer_authority(self):
                pass

            def verify_gpu_ownership(self, config, runner):
                pass

            def observe(self, *args, **kwargs):
                routed = self.gateway_id is not None
                fixture.events.append(
                    "routed-proof" if routed else "private-proof"
                )
                self.last = (
                    {"fixture": "gpu-proof"},
                    fixture.proof_for(self.gateway_id)
                    if routed
                    else copy.deepcopy(fixture.private_proof),
                )
                return {}, [], {}

        mock.patch.object(activation.release, "_Host", Host).start()
        mock.patch.object(activation, "_RoutedHost", Host).start()
        if mixed_catalog:
            return
        # The fixture's image proofs and lease are B's; A's compose plan is
        # proved by the activation tests.
        plan = switch.gateway_runtime._plan

        def gateway_plan(gateway_compose, release, *args):
            if release["name"] != A_RELEASE:
                return plan(gateway_compose, release, *args)
            return None

        mock.patch.object(
            switch.gateway_runtime, "_plan", side_effect=gateway_plan
        ).start()

    def git_sources(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        repo = Path(temporary.name) / "checkout"
        subprocess.run(
            ["git", "clone", "--quiet", "--shared", str(ROOT), str(repo)],
            check=True,
            timeout=30,
        )
        old = self.git(repo, "rev-parse", FESS_V8)
        mock.patch(__name__ + ".A_REVISION", old).start()
        return {
            "source_repo": repo,
            "revision": self.git(repo, "rev-parse", "HEAD"),
        }

    def git(self, repo, *args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True, timeout=15
        ).strip()

    def stage_sources(self):
        inspections = {}
        for revision, prefix in ((A_REVISION, "a"), (self.revision, "b")):
            self.git(self.repo, "checkout", "--quiet", "--detach", revision)
            plan, authority, rows = json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        STAGE_IMAGES,
                        revision,
                        str(self.config.state_root),
                        prefix,
                    ],
                    cwd=self.repo,
                    timeout=45,
                )
            )
            inspections.update(rows)
            if revision == A_REVISION:
                self.old_plan, self.old_images = plan, authority
            else:
                self.proof = authority["images"]["web-nginx"]
                self.inference_source_sha256 = plan["services"]["reranker"][
                    "source_sha256"
                ]
        self.docker.inspect.side_effect = lambda ref: inspections.get(
            ref, self.values["gateway_image"]
        )

    def reset(self, *, native_public=False, mixed_catalog=False):
        """A fresh fixture for the next subtest."""
        mock.patch.stopall()
        self.setUp(native_public=native_public, mixed_catalog=mixed_catalog)

    def proof_for(self, gateway_id):
        """The routed proof of the release behind ``gateway_id``."""
        return {
            "container_ids": {
                **self.private_proof["container_ids"],
                "web-nginx": gateway_id,
            },
            "network_ids": {
                **self.private_proof["network_ids"],
                INGRESS: INGRESS_ID,
                **(
                    {
                        activation.composition.GATEWAY_PROJECT
                        + "_private": "f" * 64
                    }
                    if self.native_public
                    else {}
                ),
            },
            "start_identity_sha256": self.identities.get(gateway_id, "a" * 64),
        }

    def route_a(self):
        """A's sealed release, activated binding in gateway/ and pointer."""
        root = self.config.state_root
        standby = root / "gateway-standby"
        digest = activation.execution.digest_record
        lease = self.legacy_catalog() if self.mixed_catalog else self.lease
        compose = {**copy.deepcopy(self.compose), "name": A_RELEASE}
        gateway = json.loads((standby / "compose.json").read_bytes())
        identity = {"release_project": A_RELEASE, "revision": A_REVISION}
        if self.mixed_catalog:
            compose, gateway = self.legacy_render(lease)
            identity = json.loads((standby / "intent.json").read_bytes())
            identity.update(
                source_manifest_sha256=self.old_images[
                    "source_manifest_sha256"
                ],
                gateway_image_proof=self.old_images["images"]["web-nginx"],
                compose_sha256=digest(gateway),
            )
        self.a_lease_sha = digest(lease)
        complete = {
            **self.completed,
            "project": A_RELEASE,
            "revision": A_REVISION,
            "compose_sha256": digest(compose),
            "lease_sha256": self.a_lease_sha,
        }
        self.a_prepared = {
            **json.loads((standby / "prepared.json").read_bytes()),
            **identity,
            "revision": A_REVISION,
            "release_project": A_RELEASE,
            "release_complete_sha256": digest(complete),
            "release_lease_sha256": digest(lease),
            "route_sha256": hashlib.sha256(A_ROUTE).hexdigest(),
        }
        identity = {key: self.a_prepared[key] for key in identity}
        self.a_activation = {
            "status": "gateway_active",
            "release_project": A_RELEASE,
            "revision": A_REVISION,
            "prepared_sha256": digest(self.a_prepared),
            "route_sha256": self.a_prepared["route_sha256"],
            "proof": self.proof_for(A_GATEWAY),
        }
        pointer = {
            "schema_version": 1,
            "status": "gateway_active",
            "revision": A_REVISION,
            "project": activation.composition.GATEWAY_PROJECT,
            "release_project": A_RELEASE,
            "bundle_id": self.lease["bundle_id"],
            "manifest_sha256": self.plan["manifest_sha256"],
            "activation_complete_sha256": digest(self.a_activation),
            "active_changed": True,
        }
        slot = "releases/" + A_RELEASE.removeprefix("depositar-ai-")
        with locked_state(self.config) as store:
            _write(
                store.fd,
                {
                    slot + "/started.json": {"revision": A_REVISION},
                    slot + "/compose.json": compose,
                    slot + "/lease.json": lease,
                    slot + "/complete.json": complete,
                    "gateway/intent.json": identity,
                    "gateway/compose.json": gateway,
                    "gateway/prepared.json": self.a_prepared,
                    "gateway/routes/candidate.conf": A_ROUTE,
                    "gateway/routes/active.conf": A_ROUTE,
                    "gateway/activation/complete.json": self.a_activation,
                },
            )
            store.write("active.json", pointer)
        return pointer

    def legacy_render(self, lease):
        plans = composition.render_composition(
            self.config,
            self.legacy_plan,
            composition.QueryBindingPaths.for_catalog(
                self.config, self.legacy_plan
            ),
            A_REVISION,
            uid=os.geteuid(),
            gid=os.getegid(),
            # The catalog switch fixture shares one inference slot.
            inference_source_sha256=self.inference_source_sha256,
        )
        compose, gateway = plans["release"], plans["gateway"]
        mock.patch(__name__ + ".A_RELEASE", compose["name"]).start()
        mock.patch(
            __name__ + ".A_ROUTE",
            gateway["x-depositar-plan"]["route_text"].encode(),
        ).start()
        proof = self.old_images["images"]["web-nginx"]
        gateway["services"]["web-nginx"].update(
            image=proof["image_id"],
            labels=release_runtime._labels(
                lease, "web-nginx", proof["source_sha256"]
            ),
        )
        return compose, gateway

    def legacy_catalog(self):
        marker = backend.LEGACY_BUILD_FILES[0]
        source = subprocess.check_output(
            ["git", "-C", str(self.repo), "show", f"{A_REVISION}:{marker}"],
            timeout=15,
        )
        self.legacy_plan = {
            **catalog(self.config, revision=A_REVISION),
            "source_sha256": {marker: hashlib.sha256(source).hexdigest()},
        }
        project = self.legacy_plan["project"]
        with locked_state(self.config) as store:
            folder = project.removeprefix("depositar-ai-catalog-")
            _write(
                store.fd,
                {"catalogs/" + folder + "/plan.json": self.legacy_plan},
            )
        return {
            **self.lease,
            "catalog_project": project,
            "catalog_revision": A_REVISION,
            "revision": A_REVISION,
            "release_project": "depositar-ai-release-"
            + self.lease["bundle_id"][:12]
            + "-"
            + A_REVISION[:12],
            "physical_index": "fess.20261210000000",
        }

    def load_recorded(
        self, config, store, docker, release, binding, routed, **rendering
    ):
        self.assertEqual(self.config, config)
        self.assertEqual(
            {"project", "bundle_id", "manifest_sha256"},
            set(rendering["identity"]),
        )
        # The other release may use its own catalog slot.
        self.assertTrue(callable(rendering["catalogs"]))
        self.loaded.append((release["release_project"], routed is not None))
        return switch_tests.FakePeer(
            project=release["release_project"],
            gateway_id=None
            if routed is None
            else routed["container_ids"]["web-nginx"],
            routed=routed is not None,
            private_network_id=self.peer.private_network_id,
        )

    # Docker --------------------------------------------------------------

    def inventory_now(self, docker, project):
        self.assertEqual(activation.composition.GATEWAY_PROJECT, project)
        return sorted(self.containers), self.peer.gateway_networks

    def command(self, arguments, **kwargs):
        if arguments[0] == "info":
            fields = {"{{json .DockerRootDir}}": str(self.root)}
            return json.dumps(fields.get(arguments[-1], "linux")).encode()
        if arguments[:2] == ["network", "inspect"]:
            return json.dumps(
                [
                    {
                        "Id": INGRESS_ID
                        if name == INGRESS
                        else self.peer.private_network_id,
                        "Name": name,
                    }
                    for name in arguments[2:]
                ]
            ).encode()
        if arguments[0] == "inspect":
            return self.inspect(arguments)
        if arguments[0] == "ps":
            return self.ps(arguments)
        generation = self.generation_response(arguments)
        if generation is not None:
            return generation
        return self.gateway_command(arguments, **kwargs)

    def gateway_command(self, arguments, **kwargs):
        phase = self.phase(arguments)
        if phase == "stop":
            self.assertEqual(["stop", "--time", "2"], arguments[:-1])
            self.assertEqual(7, kwargs["timeout"])
        self.events.append(phase)
        # A refused command changes nothing; a failed one takes effect.
        if phase == self.refuse_phase:
            raise ValueError("PRIVATE_SENTINEL")
        if phase == self.kill_phase:
            raise KeyboardInterrupt
        self.take_effect(phase, arguments)
        if phase == self.fail_phase:
            raise ValueError("PRIVATE_SENTINEL")
        if phase == "health" and self.unready:
            raise switch.runtime_docker.InferenceError(
                "inference_command_failed"
            )
        return b""

    def ps(self, arguments):
        if "label=com.docker.compose.service=public-entry" in arguments:
            return b"" if self.apisix is None else self.apisix["Id"].encode()
        self.events.append("ps")
        return self.helpers

    def inspect(self, arguments):
        if arguments[1] == "--format" and self.apisix is not None:
            return json.dumps(self.apisix).encode()
        running = self.containers[arguments[1]]
        return json.dumps(
            [{"Id": arguments[1], "State": {"Running": running}}]
        ).encode()

    def take_effect(self, phase, arguments):
        if phase == "stop":
            self.containers[arguments[-1]] = False
        elif phase in {"rm", "rm-force"}:
            del self.containers[arguments[-1]]
        elif phase == "up":
            self.containers[self.next_ids.pop(0)] = True
        elif arguments[0] == "exec":
            self.assertTrue(self.containers[arguments[1]])

    @staticmethod
    def phase(arguments):
        if arguments[0] == "compose":
            return "up" if "up" in arguments else "config"
        if arguments[0] == "exec":
            return switch_tests.GatewaySwitchTests.exec_phase(arguments)
        if arguments[:2] == ["rm", "--force"]:
            return "rm-force"
        if arguments[0] in {"stop", "rm"}:
            return arguments[0]
        raise AssertionError("unexpected native command")

    # Steps ---------------------------------------------------------------

    def interrupt(self, code="gateway_switch_failed"):
        """Run the switch to B into its injected failure."""
        with self.assertRaises(switch.SwitchError) as raised:
            with locked_state(self.config) as store:
                switch.switch_gateway(
                    self.config,
                    store,
                    self.revision,
                    self.plan,
                    repo_root=self.root,
                    http_probe=self.http,
                )
        self.assertEqual((code,), raised.exception.args)
        self.assertIn(bindings.JOURNAL, self.names())
        self.fail_phase = self.refuse_phase = None
        self.unready = False
        self.http.side_effect = self.probe
        del self.events[:], self.hosts[:]

    def recover(self, action):
        revision = self.revision if action == "resume" else A_REVISION
        with locked_state(self.config) as store:
            return recovery.recover_switch(
                self.config,
                store,
                revision,
                self.plan,
                action=action,
                repo_root=self.root,
                http_probe=self.http,
            )

    def refused(self, action, code):
        journal = self.tree(bindings.JOURNAL)
        with self.assertRaises(recovery.RecoveryError) as raised:
            self.recover(action)
        self.assertEqual((code,), raised.exception.args)
        self.assertFalse(OUTAGE & set(self.events))
        self.assertEqual(journal, self.tree(bindings.JOURNAL))

    def tree(self, *parts):
        top = self.config.state_root.joinpath(*parts)
        return sorted(str(path.relative_to(top)) for path in top.rglob("*"))

    def record(self, *parts):
        path = self.config.state_root.joinpath(*parts)
        return json.loads(path.read_bytes())

    def routed(self, project, gateway_id, *, previous):
        """``project`` is routed by ``gateway_id``; the other is standby."""
        root = self.config.state_root
        with locked_state(self.config) as store:
            pointer = store.read("active.json")
        self.assertEqual(project, pointer["release_project"])
        self.assertEqual(
            project, self.record("gateway/intent.json")["release_project"]
        )
        complete = self.record("gateway/activation/complete.json")
        self.assertEqual(
            activation.execution.digest_record(complete),
            pointer["activation_complete_sha256"],
        )
        self.assertEqual(
            gateway_id, complete["proof"]["container_ids"]["web-nginx"]
        )
        self.assertEqual({gateway_id: True}, self.containers)
        self.assertEqual(
            activation.ACTIVATION_FILES,
            set(os.listdir(root / "gateway/activation")),
        )
        self.assertEqual(
            (root / "gateway/routes/candidate.conf").read_bytes(),
            (root / "gateway/routes/active.conf").read_bytes(),
        )
        self.assertEqual(
            ["candidate.conf"], self.names("gateway-standby/routes")
        )
        self.assertEqual(
            sorted(
                {"compose.json", "intent.json", "prepared.json", "routes"}
                | ({bindings.PREVIOUS} if previous else set())
            ),
            self.names("gateway-standby"),
        )
        self.assertNotIn(bindings.JOURNAL, self.names())
        retired = sorted(self.names("retired"))[-1]
        self.assertTrue(retired.endswith("-switch"))
        return root / "retired" / retired / bindings.JOURNAL

    def outage(self):
        return [event for event in self.events if event in OUTAGE]

    def resumed(self, gateway_id, outage, run=None):
        """Resume, then B serves with A as the previous release."""
        result = (run or self.recover)("resume")
        self.assertEqual("resume", result["recovery"])
        self.assertEqual(A_RELEASE, result["previous_release_project"])
        journal = self.routed(self.compose["name"], gateway_id, previous=True)
        previous = self.record("gateway-standby", bindings.PREVIOUS)
        self.assertEqual(A_RELEASE, previous["release_project"])
        self.assertEqual(
            self.pointer["activation_complete_sha256"],
            previous["activation_complete_sha256"],
        )
        self.assertEqual(outage, self.outage())
        self.started_after_checks(outage)
        # A's activation behind the old pointer is retired with the journal.
        self.assertEqual(
            self.a_activation,
            json.loads((journal / "activation/complete.json").read_bytes()),
        )
        return journal

    def aborted(self, gateway_id, outage, run=None, *, previous=False):
        """Abort, then A serves again with B as standby."""
        result = (run or self.recover)("abort")
        self.assertEqual("abort", result["recovery"])
        self.assertEqual(
            self.compose["name"], result["previous_release_project"]
        )
        journal = self.routed(A_RELEASE, gateway_id, previous=previous)
        self.assertEqual(
            self.target_prepared, self.record("gateway-standby/prepared.json")
        )
        self.assertEqual(outage, self.outage())
        self.started_after_checks(outage)
        self.assertEqual(
            self.a_activation,
            json.loads((journal / "activation/complete.json").read_bytes()),
        )
        return journal

    def started_after_checks(self, outage):
        """Compose checks the file before the outage; health before proof.

        A stale gateway that serves no release is removed before startup.
        """
        if "up" not in outage:
            self.assertNotIn("config", self.events)
            return
        events = self.events
        first = "stop" if "stop" in outage else "up"
        self.assertLess(events.index("config"), events.index(first))
        self.assertLess(events.index("up"), events.index("health"))
        self.assertLess(events.index("health"), events.index("routed-proof"))

    # Before A's gateway stops --------------------------------------------

    def test_before_stop_resume_drains_a_after_every_check(self):
        self.refuse_phase = "stop"
        self.interrupt()
        journal = self.resumed(STARTED[0], ["stop", "rm", "up"])
        # A was still routed, so it was proved with its gateway first.
        self.assertEqual([(A_RELEASE, True)], self.loaded)
        self.assertLess(
            self.events.index("private-proof"), self.events.index("stop")
        )
        self.assertEqual(
            {"recovery.json", "removed.json"},
            set(os.listdir(journal / "recovery-1")),
        )

    def test_cli_resume_reports_compose_failure_before_an_outage(self):
        self.refuse_phase = "stop"
        self.interrupt()
        self.refuse_phase = "config"
        code, report = switch_tests.run_cli(self, "--recover", "resume")
        self.assertEqual(1, code)
        self.assertEqual("gateway_switch_failed", report["error_code"])
        self.assertEqual("preflight", report["failed_step"])
        self.assertEqual("compose_config", report["failed_check"])
        self.assertFalse(report["active_changed"])
        self.assertFalse(OUTAGE & set(self.events))

    def test_resume_uses_current_drain_for_an_older_intent(self):
        self.refuse_phase = "stop"
        self.interrupt()
        with locked_state(self.config) as store:
            journal_fd = private_io.open_child_directory(
                store.fd, bindings.JOURNAL
            )
            try:
                intent = self.record(bindings.JOURNAL, "intent.json")
                intent["drain_seconds"] = 30
                private_io.write_json(
                    journal_fd,
                    "intent.json",
                    intent,
                    max_bytes=4096,
                    replace=True,
                )
            finally:
                os.close(journal_fd)
        journal = self.resumed(STARTED[0], ["stop", "rm", "up"])
        self.assertEqual(
            intent, json.loads((journal / "intent.json").read_bytes())
        )

    def test_before_stop_abort_keeps_a_serving(self):
        self.refuse_phase = "stop"
        self.interrupt()
        journal = self.aborted(A_GATEWAY, [])
        self.assertEqual(
            "gateway_kept",
            self.record("gateway/activation/created.json")["status"],
        )
        self.assertIn("reload", self.events)
        self.assertEqual(
            {"recovery.json"}, set(os.listdir(journal / "recovery-1"))
        )

    def test_stopped_but_not_removed_gateway_is_removed_first(self):
        for action, check in (
            ("resume", self.resumed),
            ("abort", self.aborted),
        ):
            with self.subTest(action=action):
                self.reset()
                self.refuse_phase = "rm"
                self.interrupt()
                self.assertEqual({A_GATEWAY: False}, self.containers)
                check(STARTED[0], ["rm-force", "up"])

    def test_recovery_rejects_private_target_when_native_apisix_is_running(
        self,
    ):
        self.refuse_phase = "rm"
        self.interrupt()
        self.apisix = {
            "Id": "1" * 64,
            "State": {"Running": True},
            "Labels": {activation.composition.NATIVE_PUBLIC_LABEL: "1"},
        }
        before = dict(self.containers)
        self.refused("resume", "gateway_activation_public_contract_changed")
        self.assertEqual(before, self.containers)
        self.assertNotIn("rm-force", self.outage())

    def test_resume_and_abort_reject_stale_apisix_before_routing(self):
        self.reset(native_public=True)
        self.refuse_phase = "stop"
        self.interrupt()
        self.apisix = switch_tests.live_entry(
            self.compose["x-depositar-plan"]["native_public"]
        )
        self.apisix_digest = ("3" * 64 + "\n").encode()
        for action in ("resume", "abort"):
            with self.subTest(action=action):
                self.refused(
                    action, "gateway_activation_public_contract_changed"
                )
                self.assertIn("apisix-generation", self.events)
                self.assertEqual(self.containers, {A_GATEWAY: True})
                self.assertEqual(self.outage(), [])
                self.assertIn(bindings.JOURNAL, self.names())

    # After A's gateway is removed ----------------------------------------

    def test_after_removal_both_ways_start_the_routed_gateway(self):
        for action, check in (
            ("resume", self.resumed),
            ("abort", self.aborted),
        ):
            with self.subTest(action=action):
                self.reset()
                mock.patch.object(
                    switch._Switch, "_exchange", side_effect=OSError
                ).start()
                self.interrupt()
                mock.patch.object(
                    switch._Switch, "_exchange", switch._Switch._exchange
                ).start()
                self.assertEqual({}, self.containers)
                check(STARTED[0], ["up"])

    def test_a_half_moved_exchange_completes_or_returns(self):
        real = switch._Switch._move

        def move(switching, source, name, target, target_name):
            if name == "active.conf":
                raise OSError("PRIVATE_SENTINEL")
            return real(switching, source, name, target, target_name)

        for action, check in (
            ("resume", self.resumed),
            ("abort", self.aborted),
        ):
            with self.subTest(action=action):
                self.reset()
                with mock.patch.object(switch._Switch, "_move", move):
                    self.interrupt()
                self.assertIn("activation", self.names(bindings.JOURNAL))
                self.assertIn("active.conf", self.names("gateway/routes"))
                check(STARTED[0], ["up"])

    # After the bindings exchange -----------------------------------------

    def test_partial_forward_exchange_can_resume_or_abort(self):
        self.check_partial_exchanges(rollback=False)

    def test_partial_rollback_exchange_can_resume_or_abort(self):
        self.check_partial_exchanges(rollback=True)

    def check_partial_exchanges(self, *, rollback):
        # Each interruption leaves one of the two partial layouts on disk.
        for source, target, moved in (
            (bindings.ROUTED, "from", True),
            (bindings.STANDBY, bindings.ROUTED, False),
            (bindings.STANDBY, bindings.ROUTED, True),
            ("from", bindings.STANDBY, False),
        ):
            for action in ("resume", "abort"):
                with self.subTest(
                    rename=(source, target), moved=moved, action=action
                ):
                    self.reset()
                    if rollback:
                        self.switch_forward_before_rollback()
                    self.check_partial_exchange(source, target, moved, action)

    def switch_forward_before_rollback(self):
        code, report = switch_tests.run_cli(self)
        self.assertEqual(0, code, report)
        self.pointer = self.record("active.json")
        self.load.return_value = replace(
            self.peer, project=self.compose["name"], gateway_id=STARTED[0]
        )
        switch.gateway.read_prepared_gateway.return_value = {
            **self.a_prepared,
            "binding": bindings.STANDBY,
            "preparation_reused": True,
        }

    def check_partial_exchange(self, source, target, moved, action):
        root = self.config.state_root
        routed, standby = root / bindings.ROUTED, root / bindings.STANDBY
        original = self.binding_snapshots(routed, standby)
        had_previous = (standby / bindings.PREVIOUS).exists()
        complete = "activation/complete.json"
        activation_record = (routed / complete).read_bytes()
        rename = os.rename

        def interrupt(name, to, **options):
            if (name, to) != (source, target):
                return rename(name, to, **options)
            if moved:
                rename(name, to, **options)
            raise KeyboardInterrupt

        with mock.patch.object(os, "rename", interrupt):
            with self.assertRaises(KeyboardInterrupt):
                switch_tests.run_cli(self)
        journal = root / bindings.JOURNAL
        (remaining,) = (path for path in (routed, standby) if path.exists())
        self.assertEqual(
            original, self.binding_snapshots(journal / "from", remaining)
        )
        self.assertEqual(activation_record, (journal / complete).read_bytes())
        self.assertEqual(self.pointer, self.record("active.json"))
        self.assertEqual({}, self.containers)

        self.events.clear()
        gateway = self.next_ids[0]
        code, report = switch_tests.run_cli(self, "--" + action)
        self.assertEqual(0, code, report)
        self.assertEqual(action, report["recovery"])
        active, other = tuple(original)
        if action == "resume":
            active, other = other, active
        retired = self.routed(
            active, gateway, previous=action == "resume" or had_previous
        )
        self.assertEqual(["up"], self.outage())
        self.assertEqual(original, self.binding_snapshots(routed, standby))
        self.assertEqual(
            other,
            self.record("gateway-standby/intent.json")["release_project"],
        )
        self.assertEqual(activation_record, (retired / complete).read_bytes())

    @staticmethod
    def binding_snapshots(*paths):
        return {
            json.loads((path / "intent.json").read_bytes())[
                "release_project"
            ]: (path.stat().st_ino, (path / "prepared.json").read_bytes())
            for path in paths
        }

    def test_after_exchange_resume_starts_b_in_a_new_attempt(self):
        self.refuse_phase = "up"
        self.interrupt()
        with switch.phase_timer.recording() as timings:
            journal = self.resumed(STARTED[0], ["up"])
        # The outage is timed in the same parts as a switch's.
        self.assertEqual(
            {
                "gateway_outage",
                "gateway_outage_exchange",
                "gateway_outage_start",
                "gateway_outage_ready",
                "gateway_outage_proof",
                "gateway_outage_route",
            },
            {name for name in timings if name.startswith("gateway_outage")},
        )
        # B's first attempt and its bootstrap route are kept as evidence.
        self.assertEqual(
            ["activation", "active.conf", "recovery.json"],
            sorted(os.listdir(journal / "recovery-1")),
        )
        self.assertEqual(
            activation.BOOTSTRAP,
            (journal / "recovery-1/active.conf").read_bytes(),
        )

    def test_after_exchange_abort_returns_both_bindings(self):
        self.refuse_phase = "up"
        self.interrupt()
        journal = self.aborted(STARTED[0], ["up"])
        # A's previous record and B's attempt are set aside.
        self.assertEqual(
            ["activation", "active.conf", "previous.json", "recovery.json"],
            sorted(os.listdir(journal / "recovery-1")),
        )

    def test_an_unrecorded_bootstrap_gateway_is_removed(self):
        """B's gateway runs the bootstrap route without a proof yet."""
        for step, code in (
            ("up", "gateway_switch_failed"),
            ("health", "gateway_switch_failed"),
            ("unready", "gateway_switch_gateway_unready"),
        ):
            for action, check in (
                ("resume", self.resumed),
                ("abort", self.aborted),
            ):
                with self.subTest(step=step, action=action):
                    self.reset()
                    self.interrupt_unrecorded(step, code)
                    self.assertEqual({STARTED[0]: True}, self.containers)
                    self.assertNotIn(
                        "created.json", self.names("gateway/activation")
                    )
                    journal = check(STARTED[1], ["rm-force", "up"])
                    self.assertEqual(
                        STARTED[0],
                        json.loads(
                            (journal / "recovery-1/removed.json").read_bytes()
                        )["container_id"],
                    )

    def interrupt_unrecorded(self, step, code):
        if step == "unready":
            self.unready = True
        else:
            self.fail_phase = step
        self.interrupt(code)

    # Once B's gateway runs -----------------------------------------------

    def interrupt_after_start(self, step):
        if step == "started":
            self.fail_phase = "candidate-t"
            self.interrupt()
        elif step == "routed":
            self.http.side_effect = self.failed_probe
            self.interrupt("gateway_probe_runtime_failed")
        else:
            with mock.patch.object(
                activation, "_pointer", side_effect=ValueError
            ):
                self.interrupt()
            self.assertIn("complete.json", self.names("gateway/activation"))
        self.assertEqual({STARTED[0]: True}, self.containers)

    def failed_probe(self, docker, **options):
        """The native probe's records after a failure it cleaned up."""
        private_io.write_json(
            options["directory_fd"],
            "failure.json",
            {"status": "probe_failed", "helper_removed_verified": True},
            max_bytes=4096,
        )
        raise switch.probe_runtime.GatewayProbeRuntimeError(
            "gateway_probe_runtime_failed"
        )

    def test_once_b_runs_resume_keeps_its_gateway(self):
        for step in ("started", "routed", "accepted"):
            with self.subTest(step=step):
                self.reset()
                self.interrupt_after_start(step)
                journal = self.resumed(STARTED[0], [])
                self.assertEqual(
                    "gateway_kept",
                    self.record("gateway/activation/created.json")["status"],
                )
                self.assertIn("reload", self.events)
                # B's earlier attempt is evidence, not the new one.
                self.assertIn(
                    "created.json",
                    os.listdir(journal / "recovery-1/activation"),
                )
                # A probe's helper must be gone before another probe.
                self.assertEqual(step != "started", "ps" in self.events)

    def test_once_b_runs_abort_drains_b_after_every_check(self):
        for step in ("started", "routed", "accepted"):
            with self.subTest(step=step):
                self.reset()
                self.interrupt_after_start(step)
                self.aborted(STARTED[1], ["stop", "rm", "up"])
                self.assertEqual([(self.compose["name"], True)], self.loaded)
                self.assertLess(
                    self.events.index("private-proof"),
                    self.events.index("stop"),
                )

    # Switching back to the previous release -----------------------------

    def test_switching_back_keeps_or_returns_the_earlier_previous_record(self):
        """B was routed before A, so its binding was marked previous."""
        for action, step, outage in (
            ("resume", "stop", ["stop", "rm", "up"]),
            ("resume", "up", ["up"]),
            ("abort", "stop", []),
            ("abort", "up", ["up"]),
        ):
            with self.subTest(action=action, step=step):
                self.reset()
                earlier = {
                    "schema_version": 1,
                    "status": "previous_binding",
                    "release_project": self.compose["name"],
                    "prepared_sha256": activation.execution.digest_record(
                        self.target_prepared
                    ),
                }
                with locked_state(self.config) as store:
                    _write(
                        store.fd,
                        {"gateway-standby/" + bindings.PREVIOUS: earlier},
                    )
                self.refuse_phase = step
                self.interrupt()
                images = activation.image_evidence.read_completed_images
                images.reset_mock()
                if action == "resume":
                    gateway = STARTED[0]
                    journal = self.resumed(gateway, outage)
                    kept = journal / bindings.PREVIOUS
                else:
                    gateway = A_GATEWAY if step == "stop" else STARTED[0]
                    self.aborted(gateway, outage, previous=True)
                    kept = self.config.state_root.joinpath(
                        "gateway-standby", bindings.PREVIOUS
                    )
                self.assertEqual(earlier, json.loads(kept.read_bytes()))
                # Either release was routed before: each reads its own build.
                self.assertTrue(images.call_args_list)
                for call in images.call_args_list:
                    self.assertEqual({"own": True}, call.kwargs)

    # Refusals ------------------------------------------------------------

    def test_same_checkout_switches_to_direct_and_back_to_sealed_fess(self):
        self.reset(mixed_catalog=True)
        self.assertNotIn(
            "search/catalog/index_name.py", self.old_plan["files"]
        )
        forward = self.lifecycle(self.revision)
        self.assertEqual(self.revision, forward["revision"])
        self.assertEqual(self.plan, execution.load_context.call_args.args[1])
        self.routed(self.compose["name"], STARTED[0], previous=True)

        self.pointer = self.record("active.json")
        self.load.return_value = replace(
            self.peer,
            project=self.compose["name"],
            gateway_id=STARTED[0],
        )
        self.private_proof["lease_sha256"] = self.a_lease_sha
        reverse = self.lifecycle(self.revision)
        self.assertEqual(A_REVISION, reverse["revision"])
        self.assertEqual(
            self.legacy_plan, execution.load_context.call_args.args[1]
        )
        self.routed(A_RELEASE, STARTED[1], previous=True)
        self.assertEqual(
            A_ROUTE,
            (
                self.config.state_root / "gateway/routes/active.conf"
            ).read_bytes(),
        )

    def test_interrupted_forward_switch_can_abort_from_the_new_checkout(self):
        self.reset(mixed_catalog=True)
        self.kill("up")
        self.private_proof["lease_sha256"] = self.a_lease_sha
        self.aborted(
            STARTED[0],
            ["up"],
            run=lambda action: self.lifecycle(self.revision, recover=action),
        )
        self.assertEqual(
            self.legacy_plan, execution.load_context.call_args.args[1]
        )
        self.assertEqual(
            A_ROUTE,
            (
                self.config.state_root / "gateway/routes/active.conf"
            ).read_bytes(),
        )

    def test_without_a_journal_there_is_nothing_to_recover(self):
        self.refused("abort", "gateway_switch_journal_required")

    def test_changed_records_are_refused_before_any_change(self):
        digest = activation.execution.digest_record

        def tamper_a_activation():
            root = self.config.state_root
            path = root / bindings.JOURNAL / "activation/complete.json"
            path.write_bytes(
                private_io.canonical({**self.a_activation, "extra": 1})
            )

        def tamper_intent():
            path = self.config.state_root / bindings.JOURNAL / "intent.json"
            intent = json.loads(path.read_bytes())
            intent["to_prepared_sha256"] = "0" * 64
            path.write_bytes(private_io.canonical(intent))

        def tamper_pointer():
            path = self.config.state_root / "active.json"
            pointer = json.loads(path.read_bytes())
            pointer["activation_complete_sha256"] = digest({})
            path.write_bytes(private_io.canonical(pointer))

        def other_release():
            path = self.config.state_root / "gateway/intent.json"
            path.write_bytes(
                private_io.canonical({"release_project": "other"})
            )

        def unknown_entry():
            root = self.config.state_root
            (root / bindings.JOURNAL / "unexpected").mkdir(mode=0o700)

        def unsafe_temp():
            journal = self.config.state_root / bindings.JOURNAL
            (journal / (".record-" + "b" * 32)).symlink_to("stopped.json")

        for change, code in (
            (tamper_a_activation, "journal_changed"),
            (tamper_intent, "journal_changed"),
            (tamper_pointer, "pointer_changed"),
            (other_release, "bindings_changed"),
            (unknown_entry, "journal_invalid"),
            (unsafe_temp, "journal_invalid"),
        ):
            for action in ("resume", "abort"):
                with self.subTest(change=change.__name__, action=action):
                    self.reset()
                    self.refuse_phase = "up"
                    self.interrupt()
                    change()
                    self.refused(action, "gateway_switch_" + code)

    def test_an_unexpected_gateway_container_is_refused(self):
        for step in ("removed", "started"):
            with self.subTest(step=step):
                self.reset()
                if step == "removed":
                    with mock.patch.object(
                        switch._Switch, "_exchange", side_effect=OSError
                    ):
                        self.interrupt()
                else:
                    self.fail_phase = "candidate-t"
                    self.interrupt()
                self.containers = {"f" * 64: True}
                for action in ("resume", "abort"):
                    self.refused(action, "gateway_switch_gateway_unexpected")

    def test_a_changed_running_gateway_is_never_kept(self):
        self.fail_phase = "candidate-t"
        self.interrupt()
        self.identities[STARTED[0]] = "b" * 64
        self.refused("resume", "gateway_switch_gateway_changed")
        self.assertNotIn("reload", self.events)

    def test_a_failed_probe_helper_must_be_gone(self):
        self.http.side_effect = self.failed_probe
        self.interrupt("gateway_probe_runtime_failed")
        self.helpers = b"f" * 64 + b"\n"
        for action in ("resume", "abort"):
            with self.subTest(action=action):
                self.refused(action, "gateway_switch_probe_unresolved")

    def test_an_empty_journal_can_only_be_aborted(self):
        """The switch never wrote its intent; A was never touched."""
        os.mkdir(self.config.state_root / bindings.JOURNAL, 0o700)
        self.refused("resume", "gateway_switch_intent_missing")
        self.aborted(A_GATEWAY, [])

    # A recovery that fails is recovered again ---------------------------

    def test_a_failed_abort_can_still_be_resumed(self):
        self.fail_phase = "candidate-t"
        self.interrupt()
        self.http.side_effect = self.failed_probe
        with self.assertRaises(recovery.RecoveryError) as raised:
            self.recover("abort")
        self.assertEqual(
            ("gateway_probe_runtime_failed",), raised.exception.args
        )
        # A serves on a new gateway; B waits without its attempt.
        self.assertEqual({STARTED[1]: True}, self.containers)
        self.http.side_effect = self.probe
        del self.events[:], self.loaded[:]
        journal = self.resumed(STARTED[2], ["stop", "rm", "up"])
        self.assertEqual([(A_RELEASE, True)], self.loaded)
        self.assertEqual(
            ["recovery-1", "recovery-2"],
            sorted(
                name
                for name in os.listdir(journal)
                if name.startswith("recovery-")
            ),
        )

    # Receipts and status -------------------------------------------------

    def lifecycle(self, revision, **options):
        with (
            nullcontext()
            if self.mixed_catalog
            else mock.patch.object(
                lifecycle, "revision", return_value=revision
            ),
            mock.patch.object(lifecycle, "_candidate"),
            mock.patch.object(lifecycle, "_compatible_candidate"),
            mock.patch.object(
                lifecycle, "_index_plan", return_value=self.plan
            ),
            mock.patch.object(
                lifecycle,
                "_outcome",
                return_value={
                    "bundle_id": self.lease["bundle_id"],
                    "manifest_sha256": self.plan["manifest_sha256"],
                },
            ),
            mock.patch.object(
                lifecycle, "_with_evidence", side_effect=lambda r, *a: r
            ),
        ):
            return lifecycle.switch_gateway(
                self.config,
                repo_root=self.repo,
                http_probe=self.http,
                **options,
            )

    def test_receipts_confirm_the_recovered_pointer_in_status(self):
        for action, revision, active, standby in (
            ("resume", None, None, A_RELEASE),
            ("abort", A_REVISION, A_RELEASE, None),
        ):
            with self.subTest(action=action):
                self.reset()
                self.http.side_effect = self.failed_probe
                with self.assertRaises(switch.SwitchError):
                    self.lifecycle(self.revision)
                summary = lifecycle.status(self.config)
                self.assertIn(
                    "gateway_switch_open", summary["recovery_reasons"]
                )
                self.http.side_effect = self.probe
                self.lifecycle(revision or self.revision, recover=action)
                summary = lifecycle.status(self.config)
                # Only the failed switch's receipt remains to retire.
                self.assertEqual(
                    ["operation_failed"], summary["recovery_reasons"]
                )
                lifecycle.retire_receipts(self.config)
                summary = lifecycle.status(self.config)
                self.assertEqual("active_recorded", summary["status"])
                self.assertEqual(
                    active or self.compose["name"],
                    summary["active_release"]["release_project"],
                )
                self.assertEqual(
                    standby or self.compose["name"],
                    summary["standby_release"]["release_project"],
                )

    # A killed switch or recovery -----------------------------------------

    def receipts(self, status=None):
        return {
            path.name: value
            for path in sorted(self.config.state_root.glob("op-*.json"))
            for value in (json.loads(path.read_bytes()),)
            if status is None or value["status"] == status
        }

    def via_lifecycle(self, action):
        revision = self.revision if action == "resume" else A_REVISION
        return self.lifecycle(revision, recover=action)

    def kill(self, step, run=None):
        """Kill a switch, or ``run``, at ``step``; its receipt stays started.

        KeyboardInterrupt passes every ``except Exception``, as Ctrl-C or a
        SIGKILL leaves the receipt.
        """
        patches = {
            "exchange": (switch._Switch, "_exchange"),
            "pointer": (activation, "_pointer"),
            "retire": (switch.teardown, "_retire"),
        }
        with ExitStack() as stack:
            if step in patches:
                stack.enter_context(
                    mock.patch.object(
                        *patches[step], side_effect=KeyboardInterrupt
                    )
                )
            elif step == "probe":
                self.http.side_effect = KeyboardInterrupt
            else:
                self.kill_phase = step
            with self.assertRaises(KeyboardInterrupt):
                (run or (lambda: self.lifecycle(self.revision)))()
        self.kill_phase = None
        self.http.side_effect = self.probe
        del self.events[:], self.hosts[:], self.loaded[:]
        ((name, started),) = self.receipts("started").items()
        self.assertEqual("switch-gateway", started["operation"])
        return name, started

    def test_a_killed_switch_is_resumed_or_aborted_from_each_step(self):
        drained = ["stop", "rm", "up"]
        for step, resume, abort in (
            ("stop", (STARTED[0], drained), (A_GATEWAY, [])),
            ("rm", (STARTED[0], ["rm-force", "up"]), None),
            ("exchange", (STARTED[0], ["up"]), None),
            ("up", (STARTED[0], ["up"]), None),
            ("health", (STARTED[1], ["rm-force", "up"]), None),
            ("candidate-t", (STARTED[0], []), (STARTED[1], drained)),
            ("probe", (STARTED[0], []), (STARTED[1], drained)),
            ("pointer", (STARTED[0], []), (STARTED[1], drained)),
        ):
            for action, check, expected in (
                ("resume", self.resumed, resume),
                ("abort", self.aborted, abort or resume),
            ):
                with self.subTest(step=step, action=action):
                    self.reset()
                    name, started = self.kill(step)
                    reasons = lifecycle.status(self.config)["recovery_reasons"]
                    self.assertLessEqual(
                        {"gateway_switch_open", "operation_incomplete"},
                        set(reasons),
                    )
                    journal = check(*expected, run=self.via_lifecycle)
                    # The killed run is closed as failed, fields kept.
                    receipts = self.receipts()
                    self.assertEqual(
                        {
                            **started,
                            "status": "failed",
                            "error_type": "OperationInterrupted",
                        },
                        receipts.pop(name),
                    )
                    ((_name, own),) = receipts.items()
                    self.assertEqual(
                        ("switch-gateway", "staged", True),
                        (
                            own["operation"],
                            own["status"],
                            own["active_changed"],
                        ),
                    )
                    self.assertEqual(
                        name,
                        json.loads(
                            (journal / "recovery-1/recovery.json").read_bytes()
                        )["interrupted_receipt"],
                    )
                    self.assertEqual(
                        ["operation_failed"],
                        lifecycle.status(self.config)["recovery_reasons"],
                    )

    def test_a_killed_recovery_is_closed_by_the_next_one(self):
        self.refuse_phase = "up"
        self.interrupt()
        name, started = self.kill(
            "up", run=lambda: self.via_lifecycle("abort")
        )
        self.assertEqual(A_REVISION, started["source_revision"])
        self.resumed(STARTED[0], ["up"], run=self.via_lifecycle)
        self.assertEqual(
            "OperationInterrupted", self.receipts()[name]["error_type"]
        )

    def test_retry_after_linking_a_recovery_receipt(self):
        temporary = ".record-" + "d" * 32
        write = private_io.write_json

        def interrupt(parent, name, value, **options):
            if name.startswith("op-") and value["status"] == "started":
                self.leave_interrupted_record(
                    parent, name, value, temporary, True, **options
                )
            write(parent, name, value, **options)

        for finish in ("resume", "abort"):
            with self.subTest(finish=finish):
                self.reset()
                self.refuse_phase = "up"
                self.interrupt()
                root = self.config.state_root
                killed = {}
                for action in ("resume", "abort", "resume", "abort"):
                    with mock.patch.object(
                        private_io, "write_json", interrupt
                    ):
                        name, started = self.kill(
                            "record-publish",
                            run=partial(self.via_lifecycle, action),
                        )
                    killed[name] = started
                    self.assertTrue((root / name).samefile(root / temporary))
                    self.assertEqual(2, (root / name).stat().st_nlink)
                    self.assertEqual({}, self.containers)
                    self.assertEqual(self.pointer, self.record("active.json"))
                check = self.resumed if finish == "resume" else self.aborted
                check(STARTED[0], ["up"], run=self.via_lifecycle)
                self.assertFalse((root / temporary).exists())
                for name, started in killed.items():
                    self.assertEqual(
                        {
                            **started,
                            "status": "failed",
                            "error_type": "OperationInterrupted",
                        },
                        self.receipts()[name],
                    )
                    self.assertEqual(1, (root / name).stat().st_nlink)

    def test_recovery_refuses_unrecognized_receipt_links(self):
        for operation, alias in (
            ("switch-gateway", "foreign.json"),
            ("start-release", ".record-" + "d" * 32),
        ):
            with self.subTest(operation=operation, alias=alias):
                self.reset()
                name, started = self.kill("stop")
                with locked_state(self.config) as store:
                    store.write(
                        name, {**started, "operation": operation}, replace=True
                    )
                    os.link(
                        name, alias, src_dir_fd=store.fd, dst_dir_fd=store.fd
                    )
                before = self.receipts()
                for action in ("resume", "abort"):
                    with self.assertRaises(recovery.RecoveryError) as raised:
                        self.via_lifecycle(action)
                    self.assertEqual(
                        switch.SwitchCheck.RECEIPT, raised.exception.check
                    )
                root = self.config.state_root
                self.assertTrue((root / name).samefile(root / alias))
                self.assertEqual(before, self.receipts())
                self.assertEqual([], self.events)

    def kill_before_switch_intent(self):
        temporary = ".record-" + "e" * 32
        write = private_io.write_json

        def interrupt(parent, name, value, **options):
            if name == "intent.json" and value["status"] == "switch_started":
                self.leave_interrupted_record(
                    parent, name, value, temporary, False, **options
                )
            write(parent, name, value, **options)

        with mock.patch.object(private_io, "write_json", interrupt):
            self.kill("record-publish")
        self.assertEqual([temporary], self.names(bindings.JOURNAL))
        self.assertEqual({A_GATEWAY: True}, self.containers)

    def test_retry_after_aborting_an_unpublished_switch_intent(self):
        for legacy in (False, True):
            for action in ("resume", "abort"):
                with self.subTest(legacy=legacy, action=action):
                    self.reset()
                    self.kill_before_switch_intent()
                    with mock.patch.object(
                        recovery._Recovery,
                        "_begin_epoch",
                        side_effect=KeyboardInterrupt,
                    ):
                        self.kill(
                            "begin-epoch",
                            run=partial(self.via_lifecycle, "abort"),
                        )
                    root = self.config.state_root
                    self.assertFalse((root / "gateway/activation").exists())
                    self.assertEqual(
                        self.a_activation,
                        self.record(
                            bindings.JOURNAL, "activation/complete.json"
                        ),
                    )
                    self.assertEqual(self.pointer, self.record("active.json"))
                    self.assertEqual({A_GATEWAY: True}, self.containers)
                    if legacy:
                        # Older aborts could archive the activation before
                        # putting a durable intent in the journal.
                        journal = root / bindings.JOURNAL
                        (journal / "intent.json").unlink(missing_ok=True)
                    if action == "resume":
                        self.resumed(
                            STARTED[0],
                            ["stop", "rm", "up"],
                            run=self.via_lifecycle,
                        )
                    else:
                        self.aborted(A_GATEWAY, [], run=self.via_lifecycle)

    def test_alternating_after_aborting_an_unpublished_switch_intent(self):
        self.kill_before_switch_intent()
        for action, gateway in (
            ("abort", A_GATEWAY),
            ("resume", STARTED[0]),
            ("abort", STARTED[1]),
        ):
            with self.subTest(action=action):
                self.kill("pointer", run=partial(self.via_lifecycle, action))
                self.assertEqual({gateway: True}, self.containers)
                self.assertEqual(self.pointer, self.record("active.json"))
        self.resumed(STARTED[2], ["stop", "rm", "up"], run=self.via_lifecycle)

    def test_legacy_early_abort_stays_blocked_after_pointer_publication(self):
        self.kill_before_switch_intent()
        self.kill("retire", run=partial(self.via_lifecycle, "abort"))
        journal = self.config.state_root / bindings.JOURNAL
        (journal / "intent.json").unlink()
        pointer = self.record("active.json")
        self.assertNotEqual(self.pointer, pointer)
        before = self.receipts()
        for action in ("resume", "abort"):
            with self.subTest(action=action):
                with self.assertRaises(recovery.RecoveryError) as raised:
                    self.via_lifecycle(action)
                self.assertEqual(
                    ("gateway_switch_interrupted_after_pointer",),
                    raised.exception.args,
                )
        self.assertEqual(before, self.receipts())
        self.assertEqual(pointer, self.record("active.json"))
        self.assertEqual([], self.events)

    def test_retry_after_archiving_the_running_gateways_activation(self):
        for action in ("resume", "abort"):
            with self.subTest(action=action):
                self.reset()
                self.refuse_phase = "up"
                self.interrupt()
                resume = partial(self.via_lifecycle, "resume")
                self.kill("candidate-t", run=resume)
                root = self.config.state_root
                own = root / bindings.ROUTED
                self.assertEqual(
                    activation.BOOTSTRAP,
                    (own / "routes/active.conf").read_bytes(),
                )
                with mock.patch.object(
                    recovery._Recovery,
                    "_begin_epoch",
                    side_effect=KeyboardInterrupt,
                ):
                    self.kill("begin-epoch", run=resume)
                self.assertFalse((own / "activation").exists())
                self.assertEqual({STARTED[0]: True}, self.containers)
                if action == "resume":
                    self.resumed(STARTED[0], [], run=self.via_lifecycle)
                else:
                    self.aborted(
                        STARTED[1],
                        ["stop", "rm", "up"],
                        run=self.via_lifecycle,
                    )

    def test_abort_can_keep_the_origin_after_its_activation_was_archived(self):
        self.kill("stop")
        with mock.patch.object(
            recovery._Recovery, "_begin_epoch", side_effect=KeyboardInterrupt
        ):
            self.kill("begin-epoch", run=partial(self.via_lifecycle, "abort"))
        self.aborted(A_GATEWAY, [], run=self.via_lifecycle)

    def test_retry_after_interrupted_stopped_record(self):
        self.check_interrupted_record("stopped.json")

    def test_retry_after_interrupted_previous_record(self):
        self.check_interrupted_record(bindings.PREVIOUS)

    def check_interrupted_record(self, record):
        temporary = ".record-" + "c" * 32
        write = private_io.write_json
        for published in (False, True):
            for action in ("resume", "abort"):
                with self.subTest(published=published, action=action):
                    self.reset()
                    if record == bindings.PREVIOUS:
                        self.kill("exchange")
                        run = partial(self.via_lifecycle, "resume")
                    else:
                        run = None

                    def interrupt(parent, name, value, **options):
                        if name != record:
                            return write(parent, name, value, **options)
                        self.leave_interrupted_record(
                            parent,
                            name,
                            value,
                            temporary,
                            published,
                            **options,
                        )

                    with mock.patch.object(
                        private_io, "write_json", interrupt
                    ):
                        self.kill("record-publish", run=run)
                    self.assertEqual({}, self.containers)
                    root = self.config.state_root
                    self.assertTrue(any(root.rglob(temporary)))
                    check = (
                        self.resumed if action == "resume" else self.aborted
                    )
                    check(STARTED[0], ["up"], run=self.via_lifecycle)
                    self.assertFalse(any(root.rglob(temporary)))

    @staticmethod
    def leave_interrupted_record(
        parent, name, value, temporary, published, **options
    ):
        """Leave the same names and link counts as SIGKILL."""
        if published:
            private_io.write_file(
                parent, temporary, private_io.canonical(value), **options
            )
            os.link(
                temporary,
                name,
                src_dir_fd=parent,
                dst_dir_fd=parent,
                follow_symlinks=False,
            )
        else:
            private_io.write_file(parent, temporary, b"{", **options)
        raise KeyboardInterrupt

    def test_receipts_that_did_not_leave_the_journal_still_block(self):
        name, started = self.kill("up")
        second = "op-" + "f" * 32 + ".json"
        for case, changes, extra in (
            ("another operation", {"operation": "start-release"}, False),
            ("another revision", {"source_revision": "2" * 40}, False),
            ("a second started receipt", {}, True),
        ):
            with self.subTest(case=case):
                with locked_state(self.config) as store:
                    store.write(name, {**started, **changes}, replace=True)
                    if extra:
                        store.write(
                            second, {**started, "operation": "start-release"}
                        )
                before = self.receipts()
                for action in ("resume", "abort"):
                    with self.assertRaises(recovery.RecoveryError) as raised:
                        self.via_lifecycle(action)
                    self.assertEqual(
                        ("gateway_switch_receipt_unmatched",),
                        raised.exception.args,
                    )
                    self.assertEqual(before, self.receipts())
                with locked_state(self.config) as store:
                    store.write(name, started, replace=True)
                    if extra:
                        os.unlink(second, dir_fd=store.fd)
        # Only a started receipt read as it is closes.
        with locked_state(self.config) as store:
            for value in (
                {**started, "status": "failed"},
                {**started, "x": 1},
            ):
                with self.assertRaisesRegex(
                    ValueError, "^product_operation_receipt_invalid$"
                ):
                    state.close_interrupted(store, name, value)

    def test_a_switch_still_running_is_never_taken_over(self):
        name, started = self.kill("candidate-t")
        # A running switch holds the product lock for its whole run.
        with locked_state(self.config):
            for action in ("resume", "abort"):
                with self.assertRaisesRegex(
                    ValueError, "^product_operation_busy$"
                ):
                    self.via_lifecycle(action)
        self.assertEqual({name: started}, self.receipts())
        self.assertEqual([], self.events)

    def test_a_switch_killed_after_its_pointer_stays_blocked(self):
        name, started = self.kill("retire")
        with locked_state(self.config) as store:
            pointer = store.read("active.json")
        self.assertEqual(self.compose["name"], pointer["release_project"])
        for action in ("resume", "abort"):
            with self.subTest(action=action):
                with self.assertRaises(recovery.RecoveryError) as raised:
                    self.via_lifecycle(action)
                self.assertEqual(
                    ("gateway_switch_interrupted_after_pointer",),
                    raised.exception.args,
                )
        self.assertEqual({name: started}, self.receipts())
        self.assertEqual([], self.events)


class RecoveryCodeTests(unittest.TestCase):
    def test_reused_codes_are_reported_and_others_closed(self):
        self.assertLessEqual(switch.ERROR_CODES, recovery.ERROR_CODES)
        for error, expected in (
            (
                switch.SwitchError("gateway_switch_command_budget"),
                "gateway_switch_command_budget",
            ),
            (
                switch.release_peer.PeerError(
                    "release_peer_profile_incompatible"
                ),
                "release_peer_profile_incompatible",
            ),
            (
                activation.GatewayActivationError("private", "detail"),
                "gateway_switch_failed",
            ),
            (OSError("PRIVATE_SENTINEL"), "gateway_switch_failed"),
        ):
            with self.subTest(error=type(error).__name__):
                with (
                    mock.patch.object(
                        recovery.execution, "load_context", side_effect=error
                    ),
                    mock.patch.object(
                        recovery.os, "listdir", return_value=[bindings.JOURNAL]
                    ),
                    mock.patch.object(recovery.os, "geteuid", return_value=1),
                ):
                    config = mock.Mock(spec=recovery.ProductConfig)
                    config.state_root = "/unused"
                    store = mock.Mock(spec=recovery.StateStore)
                    store.root, store.fd = config.state_root, -1
                    with self.assertRaises(recovery.RecoveryError) as raised:
                        recovery.recover_switch(
                            config,
                            store,
                            "a" * 40,
                            {},
                            action="resume",
                            repo_root="/unused",
                        )
                self.assertEqual((expected,), raised.exception.args)


if __name__ == "__main__":
    unittest.main()
