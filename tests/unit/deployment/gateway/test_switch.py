"""Switching the gateway to the standby binding with real private records.

The activation fixture supplies B's sealed release, authorities and a fake
host; A's routed binding and pointer are written here. Docker commands are
answered in order, so every test also shows when A's gateway stops.
"""

from __future__ import annotations

import contextlib
import copy
from dataclasses import dataclass, replace
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import re
import unittest
from unittest import mock

from search.operations import cli, config, lifecycle, refresh, state
from search.operations.catalog import backend, execution, projection, query
from search.operations.deployment import composition, tls
from search.operations.deployment import edge_tls
from search.operations.deployment.gateway import activation, bindings, switch
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.catalog import test_query as query_tests
from tests.unit.deployment.gateway import test_activation as activation_tests
from tests.unit.deployment.release.compatibility_fixtures import (
    BASELINE,
    PRE_MTLS,
    historical_module,
)
from tests.unit.deployment.test_edge_tls import (
    CPU_ID,
    SUBNET,
    seal_fixture_origin,
)

ROUTED_RELEASE = "depositar-ai-release-" + "0" * 12 + "-" + "1" * 12
ROUTED_GATEWAY = "d" * 64
NEW_GATEWAY = "e" * 64
INGRESS_ID = "0" * 64
INGRESS = composition.GATEWAY_PROJECT + "_ingress"
READ_QUERY_AUTHORITY = query.read_authority


def _legacy_query_history(root, identity, scan, bundle, credential_hashes):
    """The pre-recovery release's strict active-history reader."""
    runs = [path for path in root.iterdir() if path.name != "identity.json"]
    if len(runs) > 128 or any(
        re.fullmatch(r"[0-9a-f]{32}", path.name) is None for path in runs
    ):
        raise query.RuntimeError("catalog_query_history_invalid_or_full")
    for path in runs:
        fd = private_io.open_directory(path)
        try:
            names = set(os.listdir(fd))
        finally:
            os.close(fd)
        if names != {"started.json", "complete.json"}:
            raise query.RuntimeError("catalog_query_recovery_required")
        started, completed = (
            execution.read_record(path, "started.json"),
            execution.read_record(path, "complete.json"),
        )
        if (
            not projection.same_json(
                started, {"identity": identity, "run_id": path.name}
            )
            or type(completed) is not dict
            or set(completed)
            != {"started_sha256", "credential_sha256", "reports"}
            or completed["started_sha256"] != execution.digest_record(started)
            or not projection.same_json(
                completed["credential_sha256"], credential_hashes
            )
        ):
            raise query.RuntimeError("catalog_query_receipt_changed")
        query._reports(identity, scan, completed["reports"], bundle)
    return len(runs), []


@dataclass(frozen=True)
class FakePeer:
    project: str = ROUTED_RELEASE
    gateway_id: str = ROUTED_GATEWAY
    ingress_id: str = INGRESS_ID
    routed: bool = True
    private_network_id: str | None = None

    @property
    def gateway_networks(self):
        names = {INGRESS}
        if self.private_network_id is not None:
            names.add(composition.GATEWAY_PROJECT + "_private")
        return names

    def unrouted(self):
        return replace(self, routed=False)


def live_entry(profile):
    entry_profile = activation.preflight.entry_profile
    return {
        "Id": "1" * 64,
        "State": {"Running": True},
        "Labels": {
            "com.docker.compose.project": entry_profile.PROJECT,
            "com.docker.compose.service": "public-entry",
            composition.NATIVE_PUBLIC_LABEL: composition.NATIVE_ENTRY_VERSION,
            composition.NATIVE_PUBLIC_ORIGIN_LABEL: profile["origin"],
        },
        "Networks": {
            INGRESS: {
                "IPAddress": str(
                    composition.native_gateway_network(profile["subnet"])[3]
                ),
            },
        },
        "Mounts": [
            {
                "Type": "bind",
                "RW": False,
                "Destination": target,
                "Source": source,
            }
            for target, source in (
                ("/run/secrets/edge-key", profile["edge_secret_file"]),
                (
                    tls.MOUNT_ROOT + "/public-entry.pem",
                    profile["tls_directory"] + "/public-entry.pem",
                ),
            )
        ],
    }


def run_cli(fixture, *flags, use_catalog=True):
    out, err = StringIO(), StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(
            mock.patch.object(
                config, "load_config", return_value=fixture.config
            )
        )
        stack.enter_context(
            mock.patch.object(
                lifecycle, "revision", return_value=fixture.revision
            )
        )
        stack.enter_context(mock.patch.object(cli, "ROOT", fixture.root))
        stack.enter_context(
            mock.patch.object(
                switch.probe_runtime, "verify_gateway_from_image", fixture.http
            )
        )
        if use_catalog:
            stack.enter_context(
                mock.patch.object(
                    lifecycle,
                    "_routed_catalog",
                    return_value=(fixture.plan, {}, None),
                )
            )
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        code = cli.main(["--config", "fixture.json", "switch-gateway", *flags])
    return code, json.loads(err.getvalue() if code else out.getvalue())


@unittest.skipIf(os.geteuid() == 0, "gateway operator requires non-root")
class GatewaySwitchTests(unittest.TestCase):
    # The activation fixture's helpers; its own setUp needs them by name.
    prepare = activation_tests.GatewayActivationTests.prepare
    mock_source = activation_tests.GatewayActivationTests.mock_source
    models = activation_tests.GatewayActivationTests.models
    query = activation_tests.GatewayActivationTests.query
    runtime_inventory = (
        activation_tests.GatewayActivationTests.runtime_inventory
    )

    def setUp(
        self,
        *,
        native_public=True,
        historical=None,
        old_target=False,
        edge_subnet=None,
        routed_revision=BASELINE,
        source_repo=None,
        revision=None,
    ):
        activation_tests.GatewayActivationTests.setUp(
            self,
            native_public=native_public,
            edge_subnet=edge_subnet,
            revision=BASELINE if old_target else revision,
            source_repo=source_repo,
        )
        root = self.config.state_root
        self.check_bridges = mock.patch.object(
            switch.network_pool, "preflight_retained"
        ).start()
        # B's preparation becomes the standby binding beside routed A.
        os.rename(root / "gateway", root / "gateway-standby")
        self.prepared["binding"] = bindings.STANDBY
        self.target_prepared = json.loads(
            (root / "gateway-standby/prepared.json").read_bytes()
        )
        self.routed_renderer = historical if not old_target else None
        self.routed_revision = (
            routed_revision if self.routed_renderer else "1" * 40
        )
        self.pointer = self.route_a()
        if old_target:
            self.use_historical_target(historical)
        self.peer = FakePeer(
            private_network_id="f" * 64 if native_public else None
        )
        self.load = mock.patch.object(
            switch.release_peer, "load", return_value=self.peer
        ).start()
        self.gateway = "routed"
        self.routed_proof["container_ids"]["web-nginx"] = NEW_GATEWAY
        self.apisix = None
        self.apisix_digest = b""
        self.bff_contract = b"1\n"
        self.hosts = []
        # gateway_starting at each routed snapshot.
        self.starting = []
        # Health command results before the one that passes.
        self.unready = []
        self.compose_input = None
        self.sleep = mock.patch.object(switch.time, "sleep").start()
        # Events seen when each host checked the peer's own catalog.
        self.peer_checks = []
        fixture = self

        class Host:
            """Records each host's peer; proves the fixture's proofs."""

            def __init__(self, *args, **kwargs):
                self.lease = self.last = None
                self.routed = "gateway_id" in kwargs
                self.gateway_starting = kwargs.get("gateway_starting")
                fixture.hosts.append((self.routed, kwargs.get("peer")))

            def verify_peer_authority(self, **_options):
                fixture.peer_checks.append(list(fixture.events))

            def verify_gpu_ownership(self, config, runner):
                pass

            def observe(self, *args, **kwargs):
                fixture.events.append(
                    "routed-proof" if self.routed else "private-proof"
                )
                if self.routed:
                    fixture.starting.append(self.gateway_starting)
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
        renderer, revision = self.routed_renderer, self.routed_revision
        digest = execution.digest_record
        compose = {**self.compose, "name": ROUTED_RELEASE}
        if renderer is not None:
            compose = copy.deepcopy(compose)
            web = {"environment": {}, "volumes": []}
            compose["x-depositar-plan"]["native_public"] = (
                renderer._native_public_plan(self.config, web)
            )
        complete = {
            **self.completed,
            "project": ROUTED_RELEASE,
            "revision": revision,
            "compose_sha256": digest(compose),
        }
        if renderer is not None:
            complete.pop(bindings.EDGE_SUBNET, None)
        slot = self.slot.parent / ROUTED_RELEASE.removeprefix("depositar-ai-")
        slot.mkdir(mode=0o700)
        for name, record in {
            "compose.json": compose,
            "started.json": {"revision": revision},
            "lease.json": self.lease,
            "complete.json": complete,
        }.items():
            path = slot / name
            path.touch(mode=0o600)
            path.write_bytes(private_io.canonical(record))
        gateway = json.loads(
            (
                self.config.state_root / bindings.STANDBY / "compose.json"
            ).read_bytes()
        )
        route = composition._route_text(
            ROUTED_RELEASE + "-web",
            native_public=self.compose["x-depositar-plan"].get(
                "native_public"
            ),
        ).encode()
        records = {
            "intent.json": {
                "release_project": ROUTED_RELEASE,
                "revision": revision,
            },
            "compose.json": gateway,
            "prepared.json": {
                "release_project": ROUTED_RELEASE,
                "revision": revision,
                "status": "gateway_prepared",
                "compose_sha256": digest(gateway),
                "release_complete_sha256": digest(complete),
                "release_lease_sha256": digest(self.lease),
                "route_sha256": hashlib.sha256(route).hexdigest(),
            },
        }
        active = {
            "status": "gateway_active",
            "release_project": ROUTED_RELEASE,
            "revision": revision,
            "prepared_sha256": digest(records["prepared.json"]),
            "route_sha256": records["prepared.json"]["route_sha256"],
            "proof": {},
        }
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
                        {"candidate.conf": route, "active.conf": route},
                    ),
                    (
                        "activation",
                        {"complete.json": private_io.canonical(active)},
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
            pointer = {
                "schema_version": 1,
                "status": "gateway_active",
                "revision": revision,
                "project": composition.GATEWAY_PROJECT,
                "release_project": ROUTED_RELEASE,
                "bundle_id": self.lease["bundle_id"],
                "manifest_sha256": self.plan["manifest_sha256"],
                "activation_complete_sha256": digest(active),
                "active_changed": True,
            }
            store.write("active.json", pointer)
        return pointer

    def use_historical_target(self, renderer):
        web = {"environment": {}, "volumes": []}
        self.compose["x-depositar-plan"]["native_public"] = (
            renderer._native_public_plan(self.config, web)
        )
        self.completed.pop(bindings.EDGE_SUBNET)
        started = self.slot / "started.json"
        started.write_bytes(private_io.canonical({"revision": self.revision}))
        standby = self.config.state_root / bindings.STANDBY
        gateway = json.loads((standby / "compose.json").read_bytes())
        self.reseal_standby(gateway, self.compose)
        self.target_prepared = json.loads(
            (standby / "prepared.json").read_bytes()
        )
        activation.gateway.read_prepared_gateway.return_value = {
            **self.target_prepared,
            "preparation_reused": True,
            "binding": bindings.STANDBY,
        }

    # Docker --------------------------------------------------------------

    def inventory_now(self, docker, project):
        self.assertEqual(composition.GATEWAY_PROJECT, project)
        return {
            "routed": ([ROUTED_GATEWAY], self.peer.gateway_networks),
            "removed": ([], self.peer.gateway_networks),
            "started": ([NEW_GATEWAY], self.peer.gateway_networks),
        }[self.gateway]

    def generation_response(self, arguments):
        if arguments[:2] == ["exec", "-i"]:
            if arguments[3] == "python":
                self.events.append("bff-generation")
                return self.bff_contract
            return b"HTTP/1.1 200 OK\r\nX-Depositar-Native-Public: 1\r\n\r\n"
        if (
            arguments[0] == "exec"
            and arguments[-1]
            == activation.preflight.entry_profile.APISIX_GENERATION_REQUEST
        ):
            self.events.append("apisix-generation")
            return b"HTTP/1.1 200 OK\r\n\r\n" + self.apisix_digest
        return None

    def command(self, arguments, **kwargs):
        if arguments[0] == "info":
            fields = {"{{json .DockerRootDir}}": str(self.root)}
            return json.dumps(fields.get(arguments[-1], "linux")).encode()
        if (
            arguments[0] == "ps"
            and "label=com.docker.compose.service=public-entry" in arguments
        ):
            return b"" if self.apisix is None else self.apisix["Id"].encode()
        if (
            arguments[:2] == ["inspect", "--format"]
            and self.apisix is not None
        ):
            return json.dumps(self.apisix).encode()
        generation = self.generation_response(arguments)
        if generation is not None:
            return generation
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
        journal = self.config.state_root / bindings.JOURNAL
        if "config" in arguments:
            # Before the outage, Compose reads B's file from its input.
            self.assertFalse(journal.exists())
            self.assertEqual(
                ["--file", "-", "config", "--quiet"], arguments[-4:]
            )
            self.assertEqual(256 * 1024, kwargs["max_input_bytes"])
            self.compose_input = kwargs["input_bytes"]
            phase = "config"
        else:
            self.assertTrue((journal / "intent.json").exists())
            phase = self.outage_phase(arguments)
            if phase == "stop":
                self.assertEqual(7, kwargs["timeout"])
        self.events.append(phase)
        if phase == self.fail_phase:
            raise ValueError("PRIVATE_SENTINEL")
        if phase == "health" and self.unready:
            raise self.unready.pop(0)
        return b""

    def outage_phase(self, arguments):
        if arguments == ["stop", "--time", "2", NEW_GATEWAY]:
            self.assertEqual(self.gateway, "started")
            self.gateway = "rejected"
            phase = "stop-rejected"
        elif arguments[0] == "stop":
            self.assertEqual(
                ["stop", "--time", "2", ROUTED_GATEWAY], arguments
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
            self.assertIn("up", arguments)
            self.assertNotIn("--wait", arguments)
            # Compose validated these exact bytes before the outage.
            self.assertEqual(
                self.compose_input,
                (self.gateway_root / "activation/compose.json").read_bytes(),
            )
            self.assert_bootstrap()
            self.gateway = "started"
            phase = "up"
        elif arguments[0] == "exec":
            self.assertEqual(NEW_GATEWAY, arguments[1])
            phase = self.exec_phase(arguments)
        else:
            raise AssertionError("unexpected native command")
        return phase

    def assert_bootstrap(self):
        route = (self.gateway_root / "routes/active.conf").read_bytes()
        if self.peer.private_network_id is None:
            self.assertEqual(activation.BOOTSTRAP, route)
        else:
            self.assertIn(b"listen 127.0.0.1:8080;", route)
            self.assertNotIn(b"listen 8080;", route)

    @staticmethod
    def exec_phase(arguments):
        if "reload" in arguments:
            return "reload"
        if "nginx" not in arguments:
            # The gateway's own health command.
            assert arguments[2:] == composition.gateway_health()["test"][1:]
            return "health"
        if arguments[-1].endswith("candidate.conf"):
            return "candidate-t"
        return "active-t"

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

    def switch(self, operator_revision=None):
        with locked_state(self.config) as store:
            return switch.switch_gateway(
                self.config,
                store,
                operator_revision or self.revision,
                self.plan,
                repo_root=self.root,
                http_probe=self.http,
            )

    def refused(self, code):
        with self.assertRaises(switch.SwitchError) as raised:
            self.switch()
        self.assertEqual((code,), raised.exception.args)

    def state_bytes(self):
        root = self.config.state_root
        return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def prepare_origin(self):
        entry = self.config.native_public_entry
        _, runner = seal_fixture_origin(
            self.config.state_root, self.root / "materials", entry.origin
        )
        runner.named = CPU_ID

        def call(arguments, **kwargs):
            if (
                f"name=^/{edge_tls.NAME}$" in arguments
                or edge_tls.tls.LINK in arguments
                or arguments[0] in ("container", "inspect")
                and arguments[-1] == CPU_ID
            ):
                return runner.docker(arguments).encode()
            return self.command(arguments, **kwargs)

        self.docker.call.side_effect = call
        return runner

    def reseal_standby(self, gateway, compose, **changes):
        digest = execution.digest_record
        if changes:
            started = self.slot / "started.json"
            identity = json.loads(started.read_bytes())
            started.write_bytes(private_io.canonical(identity | changes))
        complete = {
            **self.completed,
            "compose_sha256": digest(compose),
            **changes,
        }
        prepared = {
            **self.target_prepared,
            "compose_sha256": digest(gateway),
            "release_complete_sha256": digest(complete),
        }
        standby = self.config.state_root / bindings.STANDBY
        for path, record in (
            (self.slot / "compose.json", compose),
            (self.slot / "complete.json", complete),
            (standby / "compose.json", gateway),
            (standby / "prepared.json", prepared),
        ):
            path.write_bytes(private_io.canonical(record))

    def test_incompatible_boundary_refuses_before_any_state_change(self):
        standby = self.config.state_root / bindings.STANDBY
        original_gateway = json.loads((standby / "compose.json").read_bytes())
        cases = (
            ("gateway", ("networks", "ingress", "internal"), False),
            ("gateway", ("services", "web-nginx", "networks"), ["route"]),
            ("gateway", ("services", "web-nginx", "ports"), []),
            ("gateway", ("services", "web-nginx", "volumes"), []),
            ("release", ("x-depositar-plan", "native_public", "version"), 2),
            (
                "release",
                ("x-depositar-plan", "native_public", "apisix_serial"),
                "42",
            ),
            (
                "release",
                ("x-depositar-plan", "native_public", "edge_tls_subnet"),
                "10.240.10.0/29",
            ),
            (
                "release",
                ("services", "web", "environment", "WEB_NATIVE_PUBLIC_ORIGIN"),
                "https://other.example.test",
            ),
            (
                "release",
                ("services", "web", "environment", "WEB_EDGE_SECRET_FILE"),
                "/run/secrets/other",
            ),
            (
                "release",
                ("x-depositar-plan", "trace_directory"),
                "/fixture/traces",
            ),
            (
                "release",
                ("services", "web", "environment", "WEB_TRACE_ROOT"),
                "/fixture/traces",
            ),
            ("release", ("services", "filtered-embedding", "volumes"), []),
            ("release", ("volumes",), {"models": {"external": True}}),
        )
        for owner, path, value in cases:
            with self.subTest(path=path):
                gateway = copy.deepcopy(original_gateway)
                release = copy.deepcopy(self.compose)
                record = gateway if owner == "gateway" else release
                for name in path[:-1]:
                    record = record[name]
                record[path[-1]] = value
                self.reseal_standby(gateway, release)
                before = self.state_bytes()
                code, result = run_cli(self)
                self.assertEqual(1, code)
                self.assertEqual(
                    "gateway_switch_incompatible_boundary",
                    result["error_code"],
                )
                self.assertEqual("preflight", result["failed_step"])
                self.assertEqual(
                    "shared_gateway_profile", result["failed_check"]
                )
                self.assertTrue(
                    result["recovery_guide"].endswith(
                        "#rollback-with-downtime"
                    )
                )
                self.assertEqual(before, self.state_bytes())
                self.docker.call.assert_not_called()

    def test_cli_rejects_stale_apisix_before_writing_a_receipt(self):
        self.apisix = live_entry(
            self.compose["x-depositar-plan"]["native_public"]
        )
        self.apisix_digest = b"0" * 64 + b"\n"
        before = self.state_bytes()
        self.assert_cli_check(
            "gateway_activation_public_contract_changed",
            "preflight",
            "public_entry_contract",
        )
        self.assertEqual(before, self.state_bytes())
        self.assertEqual(["apisix-generation"], self.events)

    def test_sealed_compatible_profiles_pass_in_both_directions(self):
        code, result = run_cli(self)
        self.assertEqual(0, code, result)
        self.assertTrue(result["active_changed"])
        before = self.state_bytes()
        with (
            locked_state(self.config) as store,
            contextlib.ExitStack() as guard,
        ):
            switch.require_compatible_boundary(self.config, store, None, guard)
        self.assertEqual(before, self.state_bytes())

    def test_cross_recipe_switch_and_reverse_select_the_target_catalog(self):
        for reverse, missing_model in (
            (False, False),
            (True, False),
            (True, True),
        ):
            with self.subTest(reverse=reverse, missing_model=missing_model):
                self.doCleanups()
                self.setUp()
                operator = self.routed_revision if reverse else self.revision
                embedding = self.compose["x-depositar-plan"]["embedding"]
                embedding.update(
                    model="fixture:old" if reverse else "fixture:new"
                )
                gateway = execution.read_record(
                    self.config.state_root / bindings.STANDBY, "compose.json"
                )
                self.reseal_standby(gateway, self.compose)
                self.target_prepared = execution.read_record(
                    self.config.state_root / bindings.STANDBY, "prepared.json"
                )
                activation.gateway.read_prepared_gateway.return_value = {
                    **self.target_prepared,
                    "preparation_reused": True,
                    "binding": bindings.STANDBY,
                }
                if reverse:
                    self.record_previous_target()
                    execution.load_context.side_effect = (
                        backend.IncompatibleCatalog
                    )
                records = {
                    "lease.json": self.lease,
                    "complete.json": self.completed,
                    "compose.json": self.compose,
                }
                sealed = {**self.context, "sealed_embedding": embedding}
                with (
                    mock.patch.object(
                        switch.release_peer, "_release", return_value=records
                    ),
                    mock.patch.object(
                        switch.catalog_records, "load", return_value=sealed
                    ) as load,
                ):
                    if missing_model:
                        self.refuse_missing_model(operator)
                        continue
                    result = self.switch(operator)
                self.assertEqual(load.call_count, int(reverse))
                self.assertEqual(result["revision"], self.revision)
                with locked_state(self.config) as store:
                    active = store.read("active.json")
                facts = dict(
                    status="active_recorded",
                    active=active,
                    standby=None,
                    releases=["fixture"],
                    release_slot="fixture",
                    revision=active["revision"],
                )
                self.assertIsNone(refresh.preflight(facts))
                self.assertEqual(
                    refresh.preflight({**facts, "revision": "0" * 40}),
                    "refresh_revision_not_routed",
                )

    def refuse_missing_model(self, operator):
        def verify(context, **_options):
            self.assertTrue(context["verify_release_models"])
            raise ValueError("fixture old model missing")

        with (
            mock.patch.object(
                switch.catalog_records,
                "verify_authority",
                side_effect=verify,
            ),
            self.assertRaisesRegex(
                switch.SwitchError, "^gateway_switch_failed$"
            ),
        ):
            self.switch(operator)
        self.assertEqual("routed", self.gateway)
        self.assertNotIn(bindings.JOURNAL, self.names())
        self.http.assert_not_called()
        self.assertEqual(
            self.pointer,
            execution.read_record(self.config.state_root, "active.json"),
        )

    def test_main_and_head_switch_in_both_directions(self):
        historical = historical_module(
            "search/operations/deployment/composition.py"
        )
        for subnet in (None, str(SUBNET)):
            for old_target in (False, True):
                with self.subTest(subnet=subnet, old_target=old_target):
                    self.doCleanups()
                    self.setUp(
                        historical=historical,
                        old_target=old_target,
                        edge_subnet=subnet,
                    )
                    origin = self.prepare_origin() if subnet else None
                    code, result = run_cli(self)
                    self.assertEqual(0, code, result)
                    self.assertTrue(result["active_changed"])
                    if origin is not None:
                        self.assertEqual([], origin.actions)

    def test_historical_boundary_refuses_before_writing_a_receipt(self):
        for revision, difference in (
            (BASELINE, bindings.EDGE_SUBNET),
            (BASELINE, "origin"),
            (BASELINE, "version"),
            (PRE_MTLS, None),
        ):
            with self.subTest(revision=revision, difference=difference):
                self.doCleanups()
                self.setUp(
                    historical=historical_module(
                        "search/operations/deployment/composition.py",
                        revision=revision,
                    ),
                    routed_revision=revision,
                    edge_subnet=str(SUBNET),
                )
                self.change_standby_contract(difference)
                before = self.state_bytes()
                self.assert_cli_check(
                    "gateway_switch_incompatible_boundary",
                    "preflight",
                    "shared_gateway_profile",
                )
                self.assertEqual(before, self.state_bytes())
                self.docker.call.assert_not_called()

    def change_standby_contract(self, difference):
        standby = self.config.state_root / bindings.STANDBY
        gateway = json.loads((standby / "compose.json").read_bytes())
        compose = copy.deepcopy(self.compose)
        changes = {}
        if difference == bindings.EDGE_SUBNET:
            changes[difference] = "10.240.11.0/29"
        elif difference is not None:
            profile = compose["x-depositar-plan"]["native_public"]
            profile[difference] = {
                "origin": "https://other.example.test",
                "version": 2,
            }[difference]
        self.reseal_standby(gateway, compose, **changes)

    def test_main_and_head_refuse_a_different_running_origin(self):
        self.doCleanups()
        self.setUp(
            historical=historical_module(
                "search/operations/deployment/composition.py"
            ),
            edge_subnet=str(SUBNET),
        )
        origin = self.prepare_origin()
        origin.named = "f" * 64
        before = self.state_bytes()
        self.assert_cli_check(
            "gateway_switch_incompatible_boundary",
            "preflight",
            "mtls_origin",
        )
        self.assertEqual(before, self.state_bytes())
        self.assertEqual([], origin.actions)

    def assert_origin_boundary_refused(self):
        before = self.state_bytes()
        self.assert_cli_check(
            "gateway_switch_incompatible_boundary", "preflight", "mtls_origin"
        )
        self.assertEqual(before, self.state_bytes())
        self.docker.call.assert_not_called()

    def test_cli_refuses_mtls_config_for_the_pre_mtls_generation(self):
        self.config = replace(
            self.config,
            native_public_entry=replace(
                self.config.native_public_entry,
                edge_tls_subnet="10.240.10.0/29",
            ),
        )
        self.assert_origin_boundary_refused()

    def test_cli_refuses_origin_state_for_the_pre_mtls_generation(self):
        with edge_tls._locked(self.config.state_root) as fd:
            private_io.write_json(
                fd,
                edge_tls.ACTIVE,
                {
                    "generation": "a" * 64,
                    "container": "b" * 64,
                    "network": "c" * 64,
                    "image": "sha256:" + "d" * 64,
                },
                max_bytes=edge_tls.PLAN_LIMIT,
            )
        self.assert_origin_boundary_refused()

    def assert_cli_check(
        self, error, step, check, *, changed=False, **options
    ):
        code, result = run_cli(self, **options)
        self.assertEqual(1, code)
        self.assertEqual(error, result["error_code"])
        self.assertEqual(step, result["failed_step"])
        self.assertEqual(check, result["failed_check"])
        self.assertIs(changed, result["active_changed"])

    def test_cli_reports_missing_catalog_candidate(self):
        self.assert_cli_check(
            "gateway_switch_failed",
            "preflight",
            "catalog_context",
            use_catalog=False,
        )

    def test_cli_reports_state_admission_failure(self):
        with locked_state(self.config):
            self.assert_cli_check(
                "product_operation_busy", "preflight", "product_state"
            )

    def test_cli_reports_receipt_write_failure(self):
        with mock.patch.object(
            state.StateStore, "write", side_effect=OSError("fixture")
        ):
            self.assert_cli_check(
                "gateway_switch_failed", "receipt", "operation_receipt"
            )

    def test_cli_reports_retirement_failure_after_writing_active(self):
        with mock.patch.object(
            switch.teardown, "_retire", side_effect=OSError("fixture")
        ):
            self.assert_cli_check(
                "product_activation_outcome_unconfirmed",
                "finish",
                "journal_retirement",
                changed=True,
            )

    def test_cli_reports_pointer_failure_with_uncertain_outcome(self):
        write = private_io.write_json

        def fail_after_pointer(parent, name, *args, **kwargs):
            write(parent, name, *args, **kwargs)
            if name == "active.json":
                raise OSError("fixture")

        with mock.patch.object(
            private_io, "write_json", side_effect=fail_after_pointer
        ):
            self.assert_cli_check(
                "product_activation_outcome_unconfirmed",
                "finish",
                "active_pointer",
                changed=None,
            )

    def test_cli_reports_receipt_completion_failure_after_activation(self):
        write = state.StateStore.write

        def fail_receipt(store, name, value, **kwargs):
            if name.startswith("op-") and value["status"] == "staged":
                raise OSError("fixture")
            return write(store, name, value, **kwargs)

        with mock.patch.object(state.StateStore, "write", fail_receipt):
            self.assert_cli_check(
                "product_activation_outcome_unconfirmed",
                "receipt",
                "operation_receipt",
                changed=True,
            )

    def test_compose_command_failure_reports_its_preflight_check(self):
        with (
            mock.patch.object(
                switch._Switch,
                "_validate_compose",
                side_effect=switch.runtime_docker.InferenceError(
                    "inference_command_failed"
                ),
            ),
            self.assertRaises(switch.SwitchError) as raised,
        ):
            self.switch()
        report = cli._failure_report(raised.exception, "switch-gateway")
        self.assertEqual("inference_command_failed", report["error_code"])
        self.assertEqual("preflight", report["failed_step"])
        self.assertEqual("compose_config", report["failed_check"])
        self.assertNotIn(bindings.JOURNAL, self.names())

    def test_oversized_gateway_plan_reports_compose_check_before_outage(self):
        with (
            mock.patch.object(switch.cutover, "MAX_COMPOSE_INPUT_BYTES", 1),
            self.assertRaises(switch.SwitchError) as raised,
        ):
            self.switch()
        code = "update_preflight_compose_too_large"
        report = cli._failure_report(raised.exception, "switch-gateway")
        self.assertEqual(code, report["error_code"])
        self.assertEqual("preflight", report["failed_step"])
        self.assertEqual("compose_config", report["failed_check"])
        with locked_state(self.config) as store:
            receipt = store.read(switch.cutover.SWITCH_RECEIPT)
            self.assertEqual(self.pointer, store.read("active.json"))
        self.assertEqual(code, receipt["reason"])
        self.assertNotIn("config", self.events)
        self.assertNotIn("stop", self.events)
        self.assertNotIn(bindings.JOURNAL, self.names())

    def test_low_disk_blocks_switch_before_writing_the_journal(self):
        with mock.patch.object(switch.cutover, "MIN_DOCKER_BYTES", 2**63):
            self.assert_cli_check(
                "gateway_switch_disk_capacity_unverified",
                "preflight",
                "disk_capacity",
            )
        self.assertNotIn(bindings.JOURNAL, self.names())
        self.assertEqual("routed", self.gateway)
        receipt = json.loads(
            (
                self.config.state_root / switch.cutover.SWITCH_RECEIPT
            ).read_text()
        )
        self.assertEqual("blocked", receipt["checks"]["disk"]["status"])

    def test_conflicting_route_blocks_switch_before_writing_the_journal(self):
        self.check_bridges.side_effect = switch.network_pool.NetworkPoolError(
            "network_subnet_conflict"
        )
        self.assert_cli_check(
            "network_subnet_conflict",
            "preflight",
            "retained_networks",
        )
        self.assertNotIn(bindings.JOURNAL, self.names())
        self.assertEqual("routed", self.gateway)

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
        self.assert_public_route(self.compose["name"])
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
        intent = root / "retired/0001-switch/gateway-switch/intent.json"
        self.assertEqual(2, json.loads(intent.read_bytes())["drain_seconds"])
        self.assertEqual(
            [
                "bff-generation",
                "config",
                "stop",
                "rm",
                "up",
                "health",
                "routed-proof",
                "candidate-t",
                "active-t",
                "reload",
                "http",
                "routed-proof",
            ],
            self.events[2:],
        )
        # One full catalog check, before the outage; one snapshot after.
        self.assertEqual(["private-proof", "private-proof"], self.events[:2])
        # The first routed snapshot admits a gateway Docker has not checked
        # yet, since the switch ran its health command; the second does not.
        self.assertEqual([True, False], self.starting)
        self.assertEqual(
            [(False, self.peer), (True, self.peer.unrouted())], self.hosts
        )
        # A peer on another catalog is loaded with it and checked live
        # after this catalog, before the outage.
        self.assertTrue(callable(self.load.call_args.kwargs["catalogs"]))
        self.assertEqual([self.events[:2]], self.peer_checks)

    def test_outage_holds_only_the_steps_that_need_no_gateway(self):
        timeline = self.events
        real = switch.phase_timer.phase

        @contextlib.contextmanager
        def phase(name):
            timeline.append("<" + name)
            with real(name):
                yield
            timeline.append(name + ">")

        checkout = mock.patch.object(
            switch.inference,
            "_source_revision",
            side_effect=lambda *args: timeline.append("git"),
        )
        publish = switch._Switch.publish

        def record(switching, filename, value):
            timeline.append(filename)
            return publish(switching, filename, value)

        with (
            mock.patch.object(switch.phase_timer, "phase", phase),
            checkout,
            mock.patch.object(switch._Switch, "publish", record),
            switch.phase_timer.recording() as timings,
        ):
            self.switch()
        window = timeline[
            timeline.index("<gateway_outage") : timeline.index(
                "gateway_outage>"
            )
            + 1
        ]
        self.assertEqual(
            [
                "<gateway_outage",
                "<gateway_outage_stop",
                "stop",
                "rm",
                "gateway_outage_stop>",
                "<gateway_outage_exchange",
                "gateway_outage_exchange>",
                "<gateway_outage_start",
                "intent.json",
                "compose.json",
                "<gateway_start",
                "<gateway_compose_up",
                "up",
                "gateway_compose_up>",
                "gateway_start>",
                "gateway_outage_start>",
                "<gateway_outage_ready",
                "health",
                "gateway_outage_ready>",
                "<gateway_outage_proof",
                "routed-proof",
                "gateway_outage_proof>",
                "<gateway_outage_route",
                "created.json",
                "<gateway_route",
                "candidate-t",
                "active-t",
                "<gateway_reload",
                "reload",
                "gateway_reload>",
                "gateway_route>",
                "gateway_outage_route>",
                "gateway_outage>",
            ],
            window,
        )
        # Compose checked B's file and Git the checkout before the outage;
        # Git checks it again as soon as the gateway serves.
        before = timeline[: timeline.index("<gateway_outage")]
        commands = [e for e in before if e != "git" and "_" not in e]
        self.assertEqual("config", commands[-1])
        self.assertEqual("git", before[-1])
        after = timeline[timeline.index("gateway_outage>") :]
        self.assertEqual(["routed.json", "git"], after[1:3])
        self.assertLess(after.index("git"), after.index("http"))
        # Every phase is timed once; the parts fit inside the outage.
        parts = [
            name for name in timings if name.startswith("gateway_outage_")
        ]
        self.assertEqual(
            sorted(
                "gateway_outage_" + part
                for part in (
                    "stop",
                    "exchange",
                    "start",
                    "ready",
                    "proof",
                    "route",
                )
            ),
            sorted(parts),
        )
        self.assertLessEqual(
            sum(timings[name]["ms"] for name in parts),
            timings["gateway_outage"]["ms"] + len(parts),
        )
        self.assertEqual(
            {1},
            {timings[name]["count"] for name in [*parts, "gateway_outage"]},
        )

    def test_readiness_runs_the_health_command_until_it_passes(self):
        failed = switch.runtime_docker.InferenceError(
            "inference_command_failed"
        )
        self.unready = [failed, failed]
        self.switch()
        self.assertEqual(
            ["up", "health", "health", "health", "routed-proof"],
            self.events[
                self.events.index("up") : self.events.index("routed-proof") + 1
            ],
        )
        self.assertEqual(
            [mock.call(delay) for delay in switch.READY_DELAYS[:3]],
            self.sleep.call_args_list,
        )

    def test_a_gateway_that_never_answers_keeps_the_journal(self):
        failed = switch.runtime_docker.InferenceError(
            "inference_command_failed"
        )
        self.unready = [failed] * len(switch.READY_DELAYS)
        self.refused("gateway_switch_gateway_unready")
        self.assertEqual(len(switch.READY_DELAYS), self.events.count("health"))
        # As long as Docker's start period, never routed or recorded.
        self.assertEqual(30, sum(switch.READY_DELAYS))
        self.assertNotIn("routed-proof", self.events)
        self.assertNotIn("candidate-t", self.events)
        self.assertIn(bindings.JOURNAL, self.names())
        self.assertNotIn("created.json", self.names("gateway/activation"))

    def test_other_docker_failures_of_the_health_command_are_not_retried(
        self,
    ):
        self.unready = [
            switch.runtime_docker.InferenceError("inference_command_timeout")
        ]
        with self.assertRaises(switch.SwitchError) as raised:
            self.switch()
        report = cli._failure_report(raised.exception, "switch-gateway")
        self.assertEqual("inference_command_timeout", report["error_code"])
        self.assertEqual("ready", report["failed_step"])
        self.assertEqual("gateway_healthcheck", report["failed_check"])
        self.assertEqual(1, self.events.count("health"))
        self.assertIn(bindings.JOURNAL, self.names())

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
        self.assert_public_route(self.compose["name"])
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

    def assert_public_route(self, release):
        active = self.gateway_root / "routes/active.conf"
        self.assertEqual(
            active.read_text(),
            composition._route_text(
                release + "-web",
                native_public=self.compose["x-depositar-plan"][
                    "native_public"
                ],
            ),
        )
        self.assertIn(
            "include /etc/nginx/public-website.conf;", active.read_text()
        )
        ports = json.loads(self.compose_input)["services"]["web-nginx"][
            "ports"
        ]
        self.assertEqual(ports[0]["host_ip"], "127.0.0.1")
        self.assertEqual(len(ports), 1)

    def test_unsupported_gateway_image_is_rejected_before_outage(self):
        image = self.values["gateway_image"]["Config"]["Labels"]
        image.pop(composition.NATIVE_PUBLIC_LABEL)
        self.refused("gateway_activation_public_contract_changed")
        self.assertEqual(self.gateway, "routed")
        self.assertNotIn(bindings.JOURNAL, self.names())

    def test_old_bff_is_rejected_before_outage(self):
        image = self.values["images"]["web"]["Config"]["Labels"]
        image.pop(composition.NATIVE_PUBLIC_LABEL)
        self.refused("gateway_activation_public_contract_changed")
        self.assertEqual(self.gateway, "routed")
        self.assertNotIn(bindings.JOURNAL, self.names())

    def test_old_apisix_is_rejected_before_switching_a_previous_release(self):
        self.apisix = {
            "Id": "1" * 64,
            "State": {"Running": True},
            "Labels": {"com.docker.compose.service": "public-entry"},
        }
        self.record_previous_target()
        self.refused("gateway_activation_public_contract_changed")
        self.assertEqual(self.gateway, "routed")
        self.assertNotIn(bindings.JOURNAL, self.names())

    def record_previous_target(self):
        root = self.config.state_root / bindings.STANDBY
        previous = root / bindings.PREVIOUS
        previous.write_bytes(
            private_io.canonical(
                {
                    "release_project": self.compose["name"],
                    "prepared_sha256": execution.digest_record(
                        self.target_prepared
                    ),
                }
            )
        )
        previous.chmod(0o600)

    def test_switch_rejects_stale_apisix_key_despite_same_bind_source(self):
        self.apisix = live_entry(
            self.compose["x-depositar-plan"]["native_public"]
        )
        self.apisix_digest = ("3" * 64 + "\n").encode()
        self.refused("gateway_activation_public_contract_changed")
        self.assertIn("apisix-generation", self.events)
        self.assertNotIn("bff-generation", self.events)
        self.assertEqual(self.gateway, "routed")
        self.assertNotIn(bindings.JOURNAL, self.names())

    def test_previous_release_with_stale_bff_key_is_rejected_before_outage(
        self,
    ):
        profile = self.compose["x-depositar-plan"]["native_public"]
        self.apisix = live_entry(profile)
        key = Path(profile["edge_secret_file"]).read_bytes()
        self.apisix_digest = hashlib.sha256(key).hexdigest().encode() + b"\n"
        self.bff_contract = b""
        self.record_previous_target()
        self.refused("gateway_activation_public_contract_changed")
        self.assertIn("bff-generation", self.events)
        self.assertEqual(self.gateway, "routed")
        self.assertNotIn(bindings.JOURNAL, self.names())

    def test_old_checkout_switches_back_from_a_resumed_catalog(self):
        # The switch fixture starts with the newer release routed. Its target
        # is the earlier release on a separate catalog.
        producer, ready = self.resumed_catalog()
        before = producer.authority_snapshot()
        context = producer.context
        plan = context["plan"]
        lease = {
            "catalog_project": plan["project"],
            "manifest_sha256": plan["manifest_sha256"],
            "bundle_id": producer.bundle.bundle_id,
        }
        self.context.update(repo=self.root, runner=None)
        context.update(repo=self.root, source_revision=self.revision)
        producer.source_mock.return_value = self.revision
        self.load.side_effect = self.load_resumed_peer(lease, ready)

        def load_context(config, selected, *, repo_root, runner):
            self.assertEqual(self.root, repo_root)
            return context if selected is plan else self.context

        execution.load_context.side_effect = load_context
        query.read_authority.side_effect = lambda selected: (
            READ_QUERY_AUTHORITY(context)
            if selected is context
            else self.authority
        )
        with (
            mock.patch.object(
                switch.release_peer, "sealed_plan", return_value=plan
            ),
            mock.patch.object(
                query.vectors,
                "read_complete_evidence",
                return_value=(producer.gate, producer.runtime, {}),
            ),
            mock.patch.object(query, "_history", _legacy_query_history),
        ):
            result = self.switch()
        self.assertEqual(self.revision, result["revision"])
        self.assertEqual(ROUTED_RELEASE, result["previous_release_project"])
        with locked_state(self.config) as store:
            self.assertEqual(
                self.revision, store.read("active.json")["revision"]
            )
        self.assertEqual(before, producer.authority_snapshot())

    def resumed_catalog(self):
        fixture = query_tests.CatalogQueryTests
        fixture.setUpClass()
        self.addCleanup(fixture.tearDownClass)
        producer = fixture()
        self.addCleanup(producer.doCleanups)
        producer.setUp()
        producer.interrupt_before_ready()
        return producer, producer.provision()

    def load_resumed_peer(self, lease, ready):
        def load(config, store, docker, pointer, *, catalogs, **kwargs):
            self.assertEqual(self.pointer, pointer)
            self.assertNotIn("stop", self.events)
            peer_catalog = catalogs(lease, {})
            self.assertEqual(
                ready["query_receipt_sha256"],
                peer_catalog.authority["query_receipt_sha256"],
            )
            peer_catalog.recheck()
            return self.peer

        return load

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

    def test_compose_refusing_b_file_keeps_a_serving(self):
        self.fail_phase = "config"
        self.refused("gateway_switch_failed")
        self.assertEqual("config", self.events[-1])
        self.assertNotIn(bindings.JOURNAL, self.names())
        self.assertIn("gateway-standby", self.names())

    def test_short_command_budget_refuses_before_the_journal(self):
        self.docker.calls += 1
        self.assert_cli_check(
            "gateway_switch_command_budget", "preflight", "command_budget"
        )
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
        """A failed probe stops B and keeps the original pointer."""
        self.http.side_effect = switch.probe_runtime.GatewayProbeRuntimeError(
            "gateway_probe_runtime_failed"
        )
        self.refused("gateway_probe_runtime_failed")
        self.assertLess(
            self.events.index("reload"), self.events.index("stop-rejected")
        )
        self.assertEqual("rejected", self.gateway)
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
