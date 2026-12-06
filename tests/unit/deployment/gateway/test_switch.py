"""Switching the gateway to the standby binding with real private records.

The activation fixture supplies B's sealed release, authorities and a fake
host; A's routed binding and pointer are written here. Docker commands are
answered in order, so every test also shows when A's gateway stops.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
import json
import os
import unittest
from unittest import mock

from search.operations import lifecycle
from search.operations.deployment import composition
from search.operations.deployment.gateway import activation, bindings, switch
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.deployment.gateway import test_activation as activation_tests

ROUTED_RELEASE = "depositar-ai-release-" + "0" * 12 + "-" + "1" * 12
ROUTED_GATEWAY = "d" * 64
NEW_GATEWAY = "e" * 64
INGRESS_ID = "0" * 64
INGRESS = composition.GATEWAY_PROJECT + "_ingress"


@dataclass(frozen=True)
class FakePeer:
    project: str = ROUTED_RELEASE
    gateway_id: str = ROUTED_GATEWAY
    ingress_id: str = INGRESS_ID
    routed: bool = True

    def unrouted(self):
        return replace(self, routed=False)


@unittest.skipIf(os.geteuid() == 0, "gateway operator requires non-root")
class GatewaySwitchTests(unittest.TestCase):
    # The activation fixture's helpers; its own setUp needs them by name.
    prepare = activation_tests.GatewayActivationTests.prepare
    models = activation_tests.GatewayActivationTests.models
    query = activation_tests.GatewayActivationTests.query
    runtime_inventory = (
        activation_tests.GatewayActivationTests.runtime_inventory
    )

    def setUp(self):
        activation_tests.GatewayActivationTests.setUp(self)
        root = self.config.state_root
        # B's preparation becomes the standby binding beside routed A.
        os.rename(root / "gateway", root / "gateway-standby")
        self.prepared["binding"] = bindings.STANDBY
        self.target_prepared = json.loads(
            (root / "gateway-standby/prepared.json").read_bytes()
        )
        self.pointer = self.route_a()
        self.peer = FakePeer()
        self.load = mock.patch.object(
            switch.release_peer, "load", return_value=self.peer
        ).start()
        self.gateway = "routed"
        self.hosts = []
        # Events seen when each host checked the peer's own catalog.
        self.peer_checks = []
        fixture = self

        class Host:
            """Records each host's peer; proves the fixture's proofs."""

            def __init__(self, *args, **kwargs):
                self.lease = self.last = None
                self.routed = "gateway_id" in kwargs
                fixture.hosts.append((self.routed, kwargs.get("peer")))

            def verify_peer_authority(self):
                fixture.peer_checks.append(list(fixture.events))

            def observe(self, *args, **kwargs):
                fixture.events.append(
                    "routed-proof" if self.routed else "private-proof"
                )
                self.last = (
                    {"fixture": "gpu-proof"},
                    copy.deepcopy(
                        fixture.routed_proof
                        if self.routed
                        else fixture.private_proof
                    ),
                )
                return {}, [], {}

        mock.patch.object(activation.release, "_Host", Host).start()
        mock.patch.object(activation, "_RoutedHost", Host).start()
        mock.patch.object(
            activation.runtime_docker,
            "project_inventory",
            side_effect=self.inventory_now,
        ).start()
        self.docker.call.side_effect = self.command
        self.docker.calls = 128 - switch.REMAINING_COMMANDS
        self.http = mock.Mock(side_effect=self.probe)

    def route_a(self):
        """A's activated binding in gateway/ and the pointer naming it."""
        records = {
            "intent.json": {
                "release_project": ROUTED_RELEASE,
                "revision": "1" * 40,
            },
            "compose.json": {"name": composition.GATEWAY_PROJECT},
            "prepared.json": {
                "release_project": ROUTED_RELEASE,
                "revision": "1" * 40,
                "status": "gateway_prepared",
            },
        }
        complete = {"status": "gateway_active", "routed": "A"}
        with locked_state(self.config) as store:
            routed = private_io.open_child_directory(
                store.fd, "gateway", create=True
            )
            try:
                for name, value in records.items():
                    private_io.write_json(routed, name, value, max_bytes=4096)
                for directory, files in (
                    (
                        "routes",
                        {"candidate.conf": b"A\n", "active.conf": b"A\n"},
                    ),
                    (
                        "activation",
                        {"complete.json": private_io.canonical(complete)},
                    ),
                ):
                    child = private_io.open_child_directory(
                        routed, directory, create=True
                    )
                    try:
                        for name, raw in files.items():
                            private_io.write_file(
                                child, name, raw, max_bytes=4096
                            )
                    finally:
                        os.close(child)
            finally:
                os.close(routed)
            digest = activation.execution.digest_record
            pointer = {
                "schema_version": 1,
                "status": "gateway_active",
                "revision": "1" * 40,
                "project": composition.GATEWAY_PROJECT,
                "release_project": ROUTED_RELEASE,
                "bundle_id": self.lease["bundle_id"],
                "manifest_sha256": self.plan["manifest_sha256"],
                "activation_complete_sha256": digest(complete),
                "active_changed": True,
            }
            store.write("active.json", pointer)
        return pointer

    # Docker --------------------------------------------------------------

    def inventory_now(self, docker, project):
        self.assertEqual(composition.GATEWAY_PROJECT, project)
        return {
            "routed": ([ROUTED_GATEWAY], {INGRESS}),
            "removed": ([], {INGRESS}),
            "started": ([NEW_GATEWAY], {INGRESS}),
        }[self.gateway]

    def command(self, arguments, **kwargs):
        if arguments[0] == "info":
            return b'"linux"'
        if arguments[:2] == ["network", "inspect"]:
            return json.dumps([{"Id": INGRESS_ID, "Name": INGRESS}]).encode()
        journal = self.config.state_root / bindings.JOURNAL
        self.assertTrue((journal / "intent.json").exists())
        if arguments[0] == "stop":
            self.assertEqual(
                ["stop", "--time", "30", ROUTED_GATEWAY], arguments
            )
            self.assertEqual(self.gateway, "routed")
            phase = "stop"
        elif arguments[0] == "rm":
            self.assertEqual(["rm", ROUTED_GATEWAY], arguments)
            self.gateway = "removed"
            phase = "rm"
        elif arguments[0] == "compose":
            self.assertEqual(
                self.target_prepared,
                json.loads((self.gateway_root / "prepared.json").read_bytes()),
            )
            phase = "up" if "up" in arguments else "config"
            if phase == "up":
                self.assertEqual(
                    activation.BOOTSTRAP,
                    (self.gateway_root / "routes/active.conf").read_bytes(),
                )
                self.gateway = "started"
        elif arguments[0] == "exec":
            self.assertEqual(NEW_GATEWAY, arguments[1])
            phase = (
                "reload"
                if "reload" in arguments
                else (
                    "candidate-t"
                    if arguments[-1].endswith("candidate.conf")
                    else "active-t"
                )
            )
        else:
            raise AssertionError("unexpected native command")
        self.events.append(phase)
        if phase == self.fail_phase:
            raise ValueError("PRIVATE_SENTINEL")
        return b""

    def probe(self, docker, **options):
        self.events.append("http")
        # The switch holds the product lock; A stays the recorded route.
        self.assertEqual(
            self.pointer,
            json.loads((self.config.state_root / "active.json").read_bytes()),
        )
        self.assertEqual(
            (self.gateway_root / "routes/candidate.conf").read_bytes(),
            (self.gateway_root / "routes/active.conf").read_bytes(),
        )
        identity = {
            key: options[key]
            for key in ("revision", "bundle_id", "manifest_sha256")
        }
        return activation_tests.probe_report(identity, options)

    def switch(self):
        with locked_state(self.config) as store:
            return switch.switch_gateway(
                self.config,
                store,
                self.revision,
                self.plan,
                repo_root=self.root,
                http_probe=self.http,
            )

    def refused(self, code):
        with self.assertRaises(switch.SwitchError) as raised:
            self.switch()
        self.assertEqual((code,), raised.exception.args)

    def names(self, *parts):
        return sorted(os.listdir(self.config.state_root.joinpath(*parts)))

    # Success -------------------------------------------------------------

    def test_switch_routes_b_and_keeps_a_as_the_previous_binding(self):
        result = self.switch()
        root = self.config.state_root
        self.assertTrue(result["active_changed"])
        self.assertEqual(ROUTED_RELEASE, result["previous_release_project"])
        # B's binding is routed, with a complete activation.
        self.assertEqual(
            self.target_prepared,
            json.loads((root / "gateway/prepared.json").read_bytes()),
        )
        self.assertEqual(
            activation.ACTIVATION_FILES,
            set(os.listdir(root / "gateway/activation")),
        )
        with locked_state(self.config) as store:
            pointer = store.read("active.json")
        complete = json.loads(
            (root / "gateway/activation/complete.json").read_bytes()
        )
        self.assertEqual(
            activation.execution.digest_record(complete),
            pointer["activation_complete_sha256"],
        )
        self.assertEqual(self.compose["name"], pointer["release_project"])
        # A's binding waits as previous, without its old route or records.
        self.assertEqual(
            sorted(
                {"compose.json", "intent.json", "prepared.json", "routes"}
                | {bindings.PREVIOUS}
            ),
            self.names("gateway-standby"),
        )
        self.assertEqual(
            ["candidate.conf"], self.names("gateway-standby/routes")
        )
        previous = json.loads(
            (root / "gateway-standby" / bindings.PREVIOUS).read_bytes()
        )
        self.assertEqual(ROUTED_RELEASE, previous["release_project"])
        self.assertEqual(
            self.pointer["activation_complete_sha256"],
            previous["activation_complete_sha256"],
        )
        # The journal is retired with A's old activation and route.
        self.assertNotIn(bindings.JOURNAL, self.names())
        self.assertEqual(
            [
                "activation",
                "active.conf",
                "exchanged.json",
                "intent.json",
                "stopped.json",
            ],
            self.names("retired/0001-switch/gateway-switch"),
        )
        self.assertEqual(
            [
                "stop",
                "rm",
                "config",
                "up",
                "candidate-t",
                "active-t",
                "reload",
            ],
            [event for event in self.events if "proof" not in event][:7],
        )
        # One full catalog check, before the outage; one snapshot after.
        self.assertEqual(
            ["private-proof", "private-proof", "stop"],
            self.events[:3],
        )
        self.assertEqual("routed-proof", self.events[-1])
        self.assertEqual(
            [(False, self.peer), (True, self.peer.unrouted())], self.hosts
        )
        # A peer on another catalog is loaded with it and checked live
        # after this catalog, before the outage.
        self.assertTrue(callable(self.load.call_args.kwargs["catalogs"]))
        self.assertEqual([self.events[:2]], self.peer_checks)

    def test_forward_switch_requires_the_latest_image_candidate(self):
        images = activation.image_evidence.read_completed_images
        images.reset_mock()
        self.switch()
        self.assertTrue(images.call_args_list)
        for call in images.call_args_list:
            self.assertEqual({"own": False}, call.kwargs)

    def test_switch_receipt_confirms_the_new_pointer_in_status(self):
        with mock.patch.object(
            lifecycle, "revision", return_value=self.revision
        ):
            with (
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
                lifecycle.switch_gateway(
                    self.config, repo_root=self.root, http_probe=self.http
                )
        summary = lifecycle.status(self.config)
        self.assertEqual([], summary["recovery_reasons"])
        self.assertEqual("active_recorded", summary["status"])
        self.assertEqual(
            self.compose["name"], summary["active_release"]["release_project"]
        )
        self.assertEqual(
            ROUTED_RELEASE, summary["standby_release"]["release_project"]
        )

    def test_switching_back_moves_the_old_previous_record_to_the_journal(self):
        root = self.config.state_root
        earlier = {
            "schema_version": 1,
            "status": "previous_binding",
            "release_project": self.compose["name"],
            "prepared_sha256": activation.execution.digest_record(
                self.target_prepared
            ),
        }
        descriptor = private_io.open_directory(root / "gateway-standby")
        try:
            private_io.write_json(
                descriptor, bindings.PREVIOUS, earlier, max_bytes=4096
            )
        finally:
            os.close(descriptor)
        images = activation.image_evidence.read_completed_images
        images.reset_mock()
        self.switch()
        # The previous release reads its own build, not the latest candidate.
        self.assertTrue(images.call_args_list)
        for call in images.call_args_list:
            self.assertEqual({"own": True}, call.kwargs)
        self.assertNotIn(bindings.PREVIOUS, self.names("gateway"))
        retired = root / "retired/0001-switch/gateway-switch"
        self.assertEqual(
            earlier,
            json.loads((retired / bindings.PREVIOUS).read_bytes()),
        )

    # Refusals before the outage -----------------------------------------

    def test_nothing_routed_or_no_standby_for_this_checkout_is_refused(self):
        root = self.config.state_root
        os.rename(root / "gateway-standby", root / "standby-aside")
        self.refused("gateway_switch_standby_required")
        os.rename(root / "standby-aside", root / "gateway-standby")
        (root / "active.json").unlink()
        self.refused("gateway_switch_route_required")
        self.assertEqual([], self.events)

    def test_open_journal_refuses_a_blind_retry(self):
        os.mkdir(self.config.state_root / bindings.JOURNAL, 0o700)
        self.refused("gateway_switch_journal_open")
        self.assertEqual([], self.events)
        self.load.assert_not_called()

    def test_peer_refusal_keeps_its_code_and_a_keeps_serving(self):
        self.load.side_effect = switch.release_peer.PeerError(
            "release_peer_profile_incompatible"
        )
        self.refused("release_peer_profile_incompatible")
        self.assertNotIn("stop", self.events)
        self.assertNotIn(bindings.JOURNAL, self.names())
        self.assertIn("gateway-standby", self.names())

    def test_reused_codes_are_kept_and_other_failures_closed(self):
        from search.operations.deployment.gateway import preparation
        from search.operations.deployment.release import controller

        for error, expected in (
            (
                preparation.GatewayError("gateway_switch_open"),
                "gateway_switch_open",
            ),
            (
                controller.ReleaseError("release_peer_gateway_changed"),
                "release_peer_gateway_changed",
            ),
            (
                controller.ReleaseError("release_acceptance_blocked"),
                "gateway_switch_failed",
            ),
            (
                activation.GatewayActivationError("private", "detail"),
                "gateway_switch_failed",
            ),
            (OSError("PRIVATE_SENTINEL"), "gateway_switch_failed"),
        ):
            with self.subTest(error=type(error).__name__):
                self.load.side_effect = error
                self.refused(expected)
        self.assertNotIn("stop", self.events)

    def test_short_command_budget_refuses_before_the_journal(self):
        self.docker.calls += 1
        self.refused("gateway_switch_command_budget")
        self.assertNotIn("stop", self.events)
        self.assertNotIn(bindings.JOURNAL, self.names())

    # Failures after the outage starts -----------------------------------

    def fail_after_intent(self, phase):
        self.fail_phase = phase
        self.refused("gateway_switch_failed")
        self.assertIn(bindings.JOURNAL, self.names())
        with locked_state(self.config) as store:
            self.assertEqual(self.pointer, store.read("active.json"))
        self.http.assert_not_called()
        # A blind retry is refused before any command.
        events = list(self.events)
        self.fail_phase = None
        self.refused("gateway_switch_journal_open")
        self.assertEqual(events, self.events)
        summary = lifecycle.status(self.config)
        self.assertIn("gateway_switch_open", summary["recovery_reasons"])

    def test_failed_removal_keeps_the_journal_and_blocks_a_retry(self):
        self.fail_after_intent("rm")

    def test_failed_start_keeps_the_journal_and_blocks_a_retry(self):
        self.fail_after_intent("up")
        # B's binding already holds the routed name; A's is previous.
        self.assertEqual(
            self.target_prepared,
            json.loads(
                (self.config.state_root / "gateway/prepared.json").read_bytes()
            ),
        )

    def test_failed_reload_keeps_the_journal_and_blocks_a_retry(self):
        self.fail_after_intent("reload")

    def test_failed_search_probe_keeps_its_code_and_the_journal(self):
        """B already serves; the probe's own code points to its receipts."""
        self.http.side_effect = switch.probe_runtime.GatewayProbeRuntimeError(
            "gateway_probe_runtime_failed"
        )
        self.refused("gateway_probe_runtime_failed")
        self.assertIn("reload", self.events)
        self.assertIn(bindings.JOURNAL, self.names())
        with locked_state(self.config) as store:
            self.assertEqual(self.pointer, store.read("active.json"))

    def test_runtime_change_after_the_probe_is_never_promoted(self):
        def probe(docker, **options):
            report = self.probe(docker, **options)
            self.routed_proof = {"changed": True}
            return report

        self.http.side_effect = probe
        self.refused("gateway_switch_runtime_changed_during_acceptance")
        self.assertIn(bindings.JOURNAL, self.names())
        with locked_state(self.config) as store:
            self.assertEqual(self.pointer, store.read("active.json"))


if __name__ == "__main__":
    unittest.main()
