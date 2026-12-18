"""Private release orchestration with real private receipts and fake IO edges.

Source, image, runtime and query validators have separate drift regressions.
These tests exercise mutation ordering, mandatory acceptance, completed reuse
and interrupted-state publication without Docker or reading actual credentials.
"""

from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import (
    contextmanager,
    nullcontext,
    redirect_stderr,
    redirect_stdout,
)
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from search import eligibility
from search.operations import cli, lifecycle, refresh
from search.operations.deployment import teardown
from search.operations.deployment.release import controller as release
from search.operations.shared import (
    persistent_usage,
    private_io,
    runtime_probe,
    source_identity,
)
from search.operations.state import locked_state, operation_receipts
from tests.unit.deployment.network_fixtures import NetworkCommands
from tests.unit.deployment.release.test_runtime import evidence
from tests.unit.deployment.test_composition import product
from tests.unit.deployment.test_session_store import IDENTITY, snapshot
from tests.unit.deployment.test_teardown import PREFIX, FakeDocker

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]


DockerClient = release.runtime_docker.Docker
project_inventory = release.runtime_docker.project_inventory
verify_private_release = release.release_probe.verify_private_release


class Docker:
    def __init__(self, fixture):
        self.fixture = fixture
        self.calls = []
        self.started = False
        self.fail_up = False
        self.on_up = lambda: None
        self.pool = NetworkCommands()
        self.ostype = "linux"

    def call(self, arguments, **options):
        self.calls.append(list(arguments))
        pool_output = self.pool.call(arguments)
        if pool_output is not None:
            return pool_output.encode()
        if arguments[0] == "info":
            return json.dumps(self.ostype).encode()
        if arguments[0] != "compose":
            raise AssertionError(arguments)
        slot = Path(arguments[arguments.index("--file") + 1]).parent
        self.fixture.assertTrue((slot / "started.json").is_file())
        self.fixture.assertFalse((slot / "complete.json").exists())
        if "up" in arguments:
            self.fixture.assertIn("--no-build", arguments)
            self.fixture.assertEqual(
                "never", arguments[arguments.index("--pull") + 1]
            )
            self.fixture.assertEqual(
                set(arguments[-3:]), release.release_runtime.SERVICES
            )
            # Docker may not create the withdrawal list's mount source.
            listing = self.fixture.config.state_root / "eligibility"
            self.fixture.assertTrue(listing.is_dir())
            self.fixture.assertEqual(0o700, listing.stat().st_mode & 0o777)
            eligibility.Reader(listing).current()
            self.started = True
            if self.fail_up:
                raise ValueError("PRIVATE_SENTINEL compose failed")
            self.on_up()
        return b""

    def inspect(self, identifier):
        embedding = self.fixture.images["filtered-embedding"]
        if identifier == embedding["Id"]:
            return copy.deepcopy(embedding)
        return {
            "Id": identifier,
            "Config": {"Cmd": ["fixture"], "Entrypoint": None},
        }


@unittest.skipIf(os.geteuid() == 0, "release operator requires non-root")
class PrivateReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-private-release-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config = product()
        self.config = replace(config, state_root=self.root / "state")
        with locked_state(self.config, create=True):
            pass
        self.values = evidence()
        self.compose = self.values["compose"]
        self.revision = self.values["lease"]["revision"]
        self.project = self.compose["name"]
        self.plan = {
            "project": self.values["catalog_identity"]["catalog_project"],
            "manifest_sha256": self.values["lease"]["manifest_sha256"],
            "work_root": str(self.config.state_root / "catalogs" / "fixture"),
            "data_root": str(
                self.config.state_root / "catalogs" / "fixture" / "data"
            ),
        }
        self.context = {
            "plan": self.plan,
            "bundle": SimpleNamespace(
                bundle_id=self.values["lease"]["bundle_id"]
            ),
        }
        self.images = self.values["images"]
        self.authority = {
            "catalog_identity": self.values["catalog_identity"],
            "runtime": {
                "container_ids": {"fixture": "1" * 64},
                "network_id": "2" * 64,
            },
        }
        self.image_authority = {
            "revision": self.revision,
            "source_manifest_sha256": "3" * 64,
            "images": {
                "conversation-api": self.values["image_proof"],
                "web": {
                    "source_sha256": self.compose["services"]["web"]["labels"][
                        "io.depositar.ai.source.sha256"
                    ]
                },
            },
        }
        self.proof = {
            "container_ids": {
                row["Config"]["Labels"]["com.docker.compose.service"]: row[
                    "Id"
                ]
                for row in self.values["containers"]
            },
            "network_ids": self.values["lease"]["network_ids"],
            "start_identity_sha256": "4" * 64,
            "lease_sha256": release.client_lease.lease_digest(
                self.values["lease"]
            ),
        }
        self.gpu_compose = {
            "name": "depositar-ai-inference-" + "5" * 12,
            "services": {"scope-model": {}},
            "networks": {},
        }
        self.gpu_images = {"scope-model": self.images["filtered-embedding"]}
        self.docker = Docker(self)
        self.queries = 0
        self.query_fail_after_start = False
        self.key_drift_after_start = False
        self.close_failure = False
        self.model_checks = 0
        self.runtime_calls = 0
        self.on_observe = None
        self.source_changed = False
        self.existing = False
        self.acceptance = {
            "status": "ready",
            "model_warmup_verified": True,
            "readiness_verified": True,
            "two_turn_search_verified": True,
            "session_reset_verified": True,
            "search_quality_verified": False,
            "gateway_verified": False,
        }
        self.addCleanup(mock.patch.stopall)
        patches = (
            (release.execution, "load_context", self.context),
            (release.execution, "operation_lock", nullcontext()),
            (
                release.source_bundle,
                "committed_source_plan",
                {
                    "revision": self.revision,
                    "services": {"reranker": {"source_sha256": "6" * 64}},
                },
            ),
            (
                release.image_evidence,
                "read_completed_images",
                self.image_authority,
            ),
            (release.inference, "_authority", self.image_authority),
            (release.inference, "_refresh_authority", self.image_authority),
            (release.composition, "_inference", self.gpu_compose),
            (release.runtime_docker, "Docker", self.docker),
            (release.inference, "_images", self.gpu_images),
            (
                release,
                "_images",
                {
                    role: self.images[role]
                    for role in ("web", "conversation-api")
                },
            ),
            (
                release.execution,
                "load_images",
                {
                    "ollama-embedding": {
                        "image_id": self.images["filtered-embedding"]["Id"]
                    },
                },
            ),
            (
                release.composition,
                "render_composition",
                {"inference": self.gpu_compose, "release": self.compose},
            ),
            (
                release.inference,
                "_runtime_identity",
                {"fixture": "inference-identity"},
            ),
            (release, "_sealed_inference", lambda proof: None),
            (release.inference, "_gpu", None),
            (release.inference_runtime, "ownership_proofs", []),
        )
        for owner, name, value in patches:
            if owner is release and name == "_images":
                mock.patch.object(
                    owner,
                    name,
                    side_effect=lambda *args, **kwargs: {
                        role: copy.deepcopy(self.images[role])
                        for role in ("web", "conversation-api")
                    },
                ).start()
            else:
                mock.patch.object(owner, name, return_value=value).start()
        mock.patch.object(
            release.inference, "_source_revision", side_effect=self.source
        ).start()
        mock.patch.object(
            release.query,
            "read_authority",
            side_effect=lambda context: copy.deepcopy(self.authority),
        ).start()
        self.probe = mock.patch.object(
            release.release_probe,
            "verify_private_release",
            side_effect=lambda *args, **kwargs: dict(self.acceptance),
        ).start()
        self.ensure_recorded_sessions = release.session_store.ensure
        self.session_store = mock.patch.object(
            release.session_store, "ensure", side_effect=self.ensure_sessions
        ).start()
        mock.patch.object(
            release.credentials, "read_api_key_authority", side_effect=self.key
        ).start()
        mock.patch.object(
            release.inference, "_verified_models", side_effect=self.models
        ).start()
        mock.patch.object(
            release.runtime_docker,
            "project_inventory",
            side_effect=self.inventory,
        ).start()
        mock.patch.object(
            release.query, "verify_authority", side_effect=self.query
        ).start()
        self.live_access = mock.patch.object(
            release.query, "verify_live_access"
        ).start()
        fixture = self

        class Host(release._Host):
            def observe(self, *args, **kwargs):
                fixture.runtime_calls += 1
                self.last = (
                    {"fixture": "gpu-proof"},
                    copy.deepcopy(fixture.proof) if self.lease else None,
                )
                if fixture.on_observe:
                    fixture.on_observe(fixture.runtime_calls)
                return {}, [], {}

            def collect(self, *, clients):
                fixture.assertTrue(clients)
                return {}, {}

            def make_lease(self, snapshot):
                return copy.deepcopy(fixture.values["lease"])

        mock.patch.object(release, "_Host", Host).start()

    def ensure_sessions(self, store, docker, *, project, reserved):
        self.assertEqual(project, self.config.session_project)
        self.assertEqual(store.root, self.config.state_root)
        self.assertIs(docker, self.docker)
        self.assertEqual(
            reserved, release.network_pool.ingress_reservations(self.config)
        )
        self.assertFalse(docker.started)

    @contextmanager
    def models(self, *args, **options):
        self.assertTrue(options["include_embedding"])

        def verify():
            self.model_checks += 1

        yield (
            {
                role: {"fixture": True}
                for role in ("api", "embedding", "reranker")
            },
            verify,
        )
        if self.close_failure:
            raise ValueError("PRIVATE_SENTINEL source handle changed")

    def key(self, *args):
        return {
            "credential_sha256": (
                "b"
                if self.key_drift_after_start and self.docker.started
                else "a"
            )
            * 64
        }

    def source(self, *args):
        if self.source_changed:
            raise ValueError("PRIVATE_SENTINEL source changed")

    def inventory(self, docker, project):
        if self.existing:
            return {"f" * 64}, set()
        return set(), set()

    def query(self, context, *, observe_runtime, deadline):
        self.queries += 1
        self.assertGreater(deadline, release.time.monotonic())
        observe_runtime()
        if self.query_fail_after_start and self.docker.started:
            raise ValueError("PRIVATE_SENTINEL changed query privileges")
        return self.authority

    def invoke(self):
        with locked_state(self.config) as store:
            return release.start_private_release(
                self.config,
                store,
                self.revision,
                self.plan,
                repo_root=self.root,
            )

    def cleanup_fixture(self, **route_fields):
        pointer = self.route(**route_fields)
        incumbent = pointer["release_project"]
        engine = FakeDocker()
        website = self.project + "_website"
        incumbent_website = incumbent + "_website"
        engine.network(incumbent_website, incumbent)
        engine.run(incumbent, {incumbent_website}, 3)
        engine.run(pointer["project"], {incumbent_website}, 1)
        self.interrupt_stop = False

        def launch():
            engine.network(website, self.project)
            ids = engine.run(self.project, {website}, 3)
            lease = self.values["lease"]
            lease["api_container_id"] = ids[0]
            self.proof["container_ids"]["conversation-api"] = ids[0]
            self.proof["lease_sha256"] = release.client_lease.lease_digest(
                lease
            )

        def run(argv, **options):
            result = engine(argv, **options)
            arguments = argv[PREFIX:]
            if self.interrupt_stop and arguments[:2] == ["rm", "--force"]:
                raise KeyboardInterrupt
            if arguments[:2] == ["network", "rm"]:
                pool = self.docker.pool
                identifier = next(
                    key
                    for key, row in pool.rows.items()
                    if row["name"] == website
                )
                pool.call(["network", "rm", identifier])
                self.docker.started = False
            return result

        def docker(client, runner, **options):
            if options.get("verify_client") is not None:
                return self.docker
            self.assertIs(runner, self.cleanup_runner)
            return DockerClient(client, runner, **options)

        def inventory(docker, project):
            if docker is self.docker:
                commands = DockerClient(self.root, run)
                return project_inventory(commands, project)
            return project_inventory(docker, project)

        self.cleanup_runner = run
        self.docker.on_up = launch
        release.runtime_docker.Docker.side_effect = docker
        release.runtime_docker.project_inventory.side_effect = inventory
        peer = SimpleNamespace(
            catalog=None, compose=self.compose, release_proof=self.proof
        )
        lease = self.values["lease"]
        for owner, name, value in (
            (lifecycle, "revision", self.revision),
            (
                lifecycle,
                "_candidate",
                {**lease, "source_revision": self.revision},
            ),
            (lifecycle, "_index_plan", self.plan),
            (release.release_peer, "load", peer),
        ):
            self.enterContext(
                mock.patch.object(owner, name, return_value=value)
            )
        return pointer, engine

    def simulate_failed_warmup(self, failed_role):
        roles = set()

        def warm(row, role, *args):
            roles.add(role)
            if role == failed_role:
                raise ValueError("injected warmup failure")
            row.update(status="ready", code="ready")

        def accept(_docker, ids, **identity):
            def command(arguments, *, timeout):
                self.assertGreater(timeout, 0)
                self.assertEqual(
                    release.release_probe._WARMUP_SCRIPT, arguments[5]
                )
                output = io.StringIO()
                with (
                    redirect_stdout(output),
                    mock.patch.object(sys, "argv", ["-c", *arguments[6:]]),
                ):
                    exec(release.release_probe._WARMUP_SCRIPT, {})
                return output.getvalue().encode()

            with mock.patch.object(runtime_probe, "_warm_role", warm):
                return verify_private_release(
                    SimpleNamespace(call=command), ids, **identity
                )

        self.probe.side_effect = accept
        return roles

    def start_release(self, **options):
        return lifecycle.start_release(
            self.config,
            repo_root=self.root,
            docker_runner=self.cleanup_runner,
            **options,
        )

    def failed_start_cli(self, *flags, interrupted=False):
        output = io.StringIO()
        start = partial(
            lifecycle.start_release, docker_runner=self.cleanup_runner
        )
        with (
            mock.patch.object(lifecycle, "start_release", start),
            mock.patch(
                "search.operations.config.load_config",
                return_value=self.config,
            ),
            redirect_stderr(output),
        ):
            self.assertEqual(
                130 if interrupted else 1,
                cli.main(
                    [
                        "--config",
                        "fixture.json",
                        "start-release",
                        "--target-source",
                        str(self.root),
                        *flags,
                    ]
                ),
            )
        diagnostic = output.getvalue()
        if interrupted:
            interrupt, diagnostic = diagnostic.splitlines()
            self.assertEqual("cleanup: interrupted", interrupt)
        failure = json.loads(diagnostic)
        self.assertEqual("release_acceptance_blocked", failure["error_code"])
        self.assertFalse(failure["active_changed"])
        return failure

    def assert_failed_warmup_cleanup(self, role):
        pointer, engine = self.cleanup_fixture()
        incumbent = copy.deepcopy((engine.containers, engine.networks))
        roles = self.simulate_failed_warmup(role)
        stop = lifecycle.stop_release

        def after_start(config, **options):
            with locked_state(config) as store:
                receipts = operation_receipts(store)
                self.assertEqual(
                    [("start-release", "failed")],
                    [(row["operation"], row["status"]) for row in receipts],
                )
                detail = receipts[0]["acceptance_failure"]
                self.assertEqual(detail["stage"], "warmup")
                self.assertEqual(detail["code"], "probe_failed")
                self.assertIs(type(detail["elapsed_ms"]), int)
                started = json.loads(
                    (self.slot() / "started.json").read_bytes()
                )
                self.assertEqual(
                    "depositar-ai-" + options["slot"], started["project"]
                )
                lease = json.loads((self.slot() / "lease.json").read_bytes())
                self.assertEqual(
                    lease["api_container_id"],
                    options["expected_api_container"],
                )
            return stop(config, **options)

        with mock.patch.object(
            lifecycle, "stop_release", side_effect=after_start
        ) as public_stop:
            failure = self.failed_start_cli()
            self.assertNotIn("cleanup", failure)
            self.assertEqual(failure["acceptance_failure"]["stage"], "warmup")
            self.assertEqual(
                failure["acceptance_failure"]["code"], "probe_failed"
            )
        public_stop.assert_called_once_with(
            self.config,
            slot=self.slot().name,
            expected_api_container=self.values["lease"]["api_container_id"],
            repo_root=self.root,
            docker_runner=self.cleanup_runner,
        )
        self.assertEqual({"scope", "planner"}, roles)
        self.assertFalse(self.slot().exists())
        self.assertEqual(incumbent, (engine.containers, engine.networks))
        with locked_state(self.config) as store:
            self.assertEqual(pointer, store.read("active.json"))
            teardown.verify_retired(store, reserve=1)
        self.probe.side_effect = lambda *args, **kwargs: dict(self.acceptance)
        self.assertEqual(
            "private_release_running", self.start_release()["status"]
        )

    def test_scope_warmup_failure_retires_only_the_new_slot(self):
        self.assert_failed_warmup_cleanup("scope")

    def test_planner_warmup_failure_retires_only_the_new_slot(self):
        self.assert_failed_warmup_cleanup("planner")

    def failed_refresh_cli(self):
        refresh_catalog = partial(
            lifecycle.refresh_catalog,
            repo_root=self.root,
            docker_runner=self.cleanup_runner,
        )
        output = io.StringIO()
        with (
            mock.patch.object(lifecycle, "refresh_catalog", refresh_catalog),
            mock.patch(
                "search.operations.config.load_config",
                return_value=self.config,
            ),
            redirect_stderr(output),
        ):
            self.assertEqual(
                1, cli.main(["--config", "fixture.json", "refresh-catalog"])
            )
        return json.loads(output.getvalue())

    def schedule_beside_failure(self):
        old_bundle = "8" * 64
        pointer, engine = self.cleanup_fixture(
            bundle_id=old_bundle,
            manifest_sha256="9" * 64,
            release_project="depositar-ai-release-"
            + old_bundle[:12]
            + "-"
            + "6" * 12,
        )
        lease = self.values["lease"]
        ready = {key: lease[key] for key in ("bundle_id", "manifest_sha256")}
        catalog = Path(self.plan["work_root"])
        catalog.mkdir(parents=True)
        marker = catalog / "ready.json"
        marker.write_text(json.dumps(ready))
        with locked_state(self.config) as store:
            store.write("candidate.json", ready)
            store.write("query-candidate.json", ready)
        self.acceptance.update(
            two_turn_search_verified=False,
            acceptance_failure={
                "stage": "second_turn",
                "code": "http_contract",
                "elapsed_ms": 31,
                "http_status": 503,
            },
            acceptance_cleanup_failure={
                "stage": "cleanup",
                "code": "http_timeout",
                "elapsed_ms": 5010,
                "timeout_kind": "http",
            },
        )
        for name, result in (
            (
                "_refresh_preflight",
                {
                    "status": "ready",
                    "baseline": {},
                    "release_slot": pointer["release_project"].removeprefix(
                        "depositar-ai-"
                    ),
                    "catalog_slot": "old",
                },
            ),
            ("_refresh_sync", ("changed", None)),
            ("_stage_synced_locked", {"status": "vectors-complete"}),
            ("_prepare_query_locked", {"status": "ready"}),
            (
                "_build_images_locked",
                {
                    "inference_slot": {
                        "to_stop": None,
                        "new_slot_required": False,
                    },
                },
            ),
        ):
            self.enterContext(
                mock.patch.object(lifecycle, name, return_value=result)
            )
        prepare = self.enterContext(
            mock.patch.object(lifecycle, "_prepare_gateway_locked")
        )
        self.addCleanup(prepare.assert_not_called)
        return pointer, engine, marker, ready

    def assert_failed_refresh_evidence(self, pointer, marker, ready, report):
        self.assertEqual(report["error_code"], "release_acceptance_blocked")
        self.assertIs(report["active_changed"], False)
        with locked_state(self.config) as store:
            self.assertEqual(store.read("active.json"), pointer)
            self.assertEqual(store.read("candidate.json"), ready)
            self.assertEqual(store.read("query-candidate.json"), ready)
            self.assertEqual(json.loads(marker.read_text()), ready)
            summary = refresh.summary(store)
            self.assertEqual(summary["failed_step"], "start-release")
            self.assertEqual(summary["error_code"], report["error_code"])
            self.assertIs(summary["site_offline"], False)
            (receipt,) = [
                row
                for row in operation_receipts(store)
                if row["operation"] == "start-release"
            ]
            for field in ("acceptance_failure", "acceptance_cleanup_failure"):
                self.assertEqual(report[field], self.acceptance[field])
                self.assertEqual(summary[field], report[field])
                self.assertEqual(receipt[field], report[field])

    def test_refresh_retires_only_failed_beside_release_and_reuses_catalog(
        self,
    ):
        pointer, engine, marker, ready = self.schedule_beside_failure()
        active = copy.deepcopy((engine.containers, engine.networks))
        stop = lifecycle.stop_release

        def after_refresh_unlock(config, **options):
            with locked_state(config) as store:
                self.assertEqual(refresh.summary(store)["status"], "failed")
                lease = json.loads((self.slot() / "lease.json").read_bytes())
                self.assertEqual(
                    options["expected_api_container"],
                    lease["api_container_id"],
                )
                # A candidate pointer to this same release is retired with it.
                store.write(
                    "release-candidate.json", {"project": self.project}
                )
            return stop(config, **options)

        with mock.patch.object(
            lifecycle, "stop_release", side_effect=after_refresh_unlock
        ) as guarded_stop:
            report = self.failed_refresh_cli()
        guarded_stop.assert_called_once()
        self.assertNotIn("cleanup", report)
        self.assertFalse(self.slot().exists())
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )
        self.assertEqual(active, (engine.containers, engine.networks))
        self.assert_failed_refresh_evidence(pointer, marker, ready, report)
        self.acceptance["two_turn_search_verified"] = True
        for key in ("acceptance_failure", "acceptance_cleanup_failure"):
            self.acceptance.pop(key)
        self.assertEqual(
            self.start_release()["status"], "private_release_running"
        )
        self.assertEqual(json.loads(marker.read_text()), ready)

    def test_refresh_reports_cleanup_refusal_without_overwriting_acceptance(
        self,
    ):
        pointer, engine, marker, ready = self.schedule_beside_failure()
        stop = lifecycle.stop_release

        def replace_api_before_stop(config, **options):
            api = options["expected_api_container"]
            original = engine.containers.pop(api)
            engine.run(self.project, original["networks"], 1)
            return stop(config, **options)

        with mock.patch.object(
            lifecycle, "stop_release", side_effect=replace_api_before_stop
        ) as guarded_stop:
            report = self.failed_refresh_cli()
        guarded_stop.assert_called_once()
        self.assertEqual(
            report["cleanup"],
            "stop_release_refused:teardown_release_identity_changed",
        )
        self.assertEqual(engine.removals(), [])
        self.assertTrue((self.slot() / "lease.json").is_file())
        self.assert_failed_refresh_evidence(pointer, marker, ready, report)

    def test_cleanup_refuses_same_slot_recreated_before_taking_stop_lock(self):
        _, engine = self.cleanup_fixture()
        self.acceptance["readiness_verified"] = False
        stop = lifecycle.stop_release
        replacement = []

        def rebuild_before_stop(config, **options):
            slot = self.slot()
            lease = self.values["lease"]
            original_api = lease["api_container_id"]
            stop(
                config,
                slot=slot.name,
                repo_root=self.root,
                docker_runner=self.cleanup_runner,
            )
            self.acceptance["readiness_verified"] = True
            self.assertEqual(
                "private_release_running", self.start_release()["status"]
            )
            self.assertTrue((slot / "complete.json").is_file())
            self.assertNotEqual(original_api, lease["api_container_id"])
            replacement.append(
                copy.deepcopy(
                    (
                        engine.containers,
                        engine.networks,
                        engine.removals(),
                        self.receipts(),
                    )
                )
            )
            return stop(config, **options)

        with mock.patch.object(
            lifecycle, "stop_release", side_effect=rebuild_before_stop
        ):
            self.assertEqual(
                "stop_release_refused:teardown_release_identity_changed",
                self.failed_start_cli().get("cleanup"),
            )
        self.assertEqual(
            replacement,
            [
                (
                    engine.containers,
                    engine.networks,
                    engine.removals(),
                    self.receipts(),
                )
            ],
        )

    def test_cleanup_refuses_when_inventory_no_longer_contains_the_lease_api(
        self,
    ):
        _, engine = self.cleanup_fixture()
        self.acceptance["readiness_verified"] = False
        self.failed_start_cli("--keep-failed-release")
        api = self.values["lease"]["api_container_id"]
        original = engine.containers.pop(api)
        engine.run(self.project, original["networks"], 1)
        before = (copy.deepcopy(engine.containers), self.receipts())

        with self.assertRaisesRegex(
            teardown.TeardownError, "^teardown_release_identity_changed$"
        ):
            lifecycle.stop_release(
                self.config,
                slot=self.slot().name,
                expected_api_container=api,
                repo_root=self.root,
                docker_runner=self.cleanup_runner,
            )
        self.assertEqual([], engine.removals())
        self.assertEqual(before, (engine.containers, self.receipts()))

    def assert_cleanup_refusal(self, engine, code):
        self.acceptance["readiness_verified"] = False
        before_stop = []

        def blocked(*args, **kwargs):
            before_stop.append(
                copy.deepcopy((engine.containers, engine.networks))
            )
            return self.acceptance

        self.probe.side_effect = blocked
        with mock.patch.object(
            lifecycle, "stop_release", wraps=lifecycle.stop_release
        ) as stop:
            self.assertEqual(
                "stop_release_refused:" + code,
                self.failed_start_cli()["cleanup"],
            )
        stop.assert_called_once()
        self.assertEqual(before_stop, [(engine.containers, engine.networks)])
        self.assertEqual([], engine.removals())
        self.assertTrue((self.slot() / "lease.json").is_file())

    def test_cleanup_refuses_exhausted_retirement_numbers(self):
        _, engine = self.cleanup_fixture()
        (
            self.config.state_root
            / "retired"
            / f"{teardown.MAX_RETIRED:04}-release"
        ).mkdir(mode=0o700, parents=True)
        (self.config.state_root / "retired").chmod(0o700)
        self.assert_cleanup_refusal(engine, "teardown_retired_state_invalid")

    def test_cleanup_refuses_exhausted_retirement_quota(self):
        _, engine = self.cleanup_fixture()
        with mock.patch.object(persistent_usage, "RETIRED_BYTES", 1):
            self.assert_cleanup_refusal(engine, "teardown_retired_capacity")

    def test_cleanup_refuses_dirty_source(self):
        _, engine = self.cleanup_fixture()

        def git(argv, *, timeout):
            self.assertEqual(self.root, Path(argv[2]))
            output = (
                self.revision
                if argv[3] == "rev-parse"
                else (" M search/fixture.py" if self.docker.started else "")
            )
            return subprocess.CompletedProcess(argv, 0, output, "")

        with (
            mock.patch.object(
                lifecycle, "revision", source_identity.require_clean_revision
            ),
            mock.patch.object(
                source_identity, "run_captured_command", side_effect=git
            ),
        ):
            self.assert_cleanup_refusal(engine, "product_source_dirty")

    def test_keep_failed_release_preserves_main_failure_and_slot(self):
        _, engine = self.cleanup_fixture()
        self.acceptance["readiness_verified"] = False
        with mock.patch.object(lifecycle, "stop_release") as stop:
            self.assertNotIn(
                "cleanup", self.failed_start_cli("--keep-failed-release")
            )
        stop.assert_not_called()
        self.assertEqual([], engine.removals())
        self.assertTrue((self.slot() / "lease.json").is_file())
        with self.assertRaisesRegex(
            release.ReleaseError, "partial_state_recovery_required"
        ):
            self.start_release()

    def test_cleanup_ignores_compose_failure_before_acceptance(self):
        _, engine = self.cleanup_fixture()
        with mock.patch.object(lifecycle, "stop_release") as stop:
            self.docker.fail_up = True
            with self.assertRaisesRegex(
                release.ReleaseError, "verification_failed"
            ):
                self.start_release()
            stop.assert_not_called()
        self.assertEqual([], engine.removals())

    def test_cleanup_does_not_stop_a_reused_release(self):
        _, engine = self.cleanup_fixture()
        self.start_release()
        self.acceptance["readiness_verified"] = False
        with mock.patch.object(lifecycle, "stop_release") as stop:
            self.failed_start_cli()
        stop.assert_not_called()
        self.assertTrue((self.slot() / "complete.json").is_file())
        self.assertEqual([], engine.removals())

    def test_cleanup_does_not_stop_a_routed_release(self):
        _, engine = self.cleanup_fixture()

        def blocked(*args, **options):
            self.route(release_project=self.project)
            return {**self.acceptance, "readiness_verified": False}

        self.probe.side_effect = blocked
        with mock.patch.object(lifecycle, "stop_release") as stop:
            self.failed_start_cli()
        stop.assert_not_called()
        self.assertEqual([], engine.removals())

    def interrupted_stop_state(self, automatic):
        state_root = self.root / ("automatic" if automatic else "manual")
        self.config = replace(self.config, state_root=state_root)
        self.docker = Docker(self)
        with locked_state(self.config, create=True):
            pass
        _, engine = self.cleanup_fixture()
        self.acceptance["readiness_verified"] = False
        self.interrupt_stop = True
        if automatic:
            failure = self.failed_start_cli(interrupted=True)
        else:
            failure = self.failed_start_cli("--keep-failed-release")
            with self.assertRaises(KeyboardInterrupt):
                lifecycle.stop_release(
                    self.config,
                    slot=self.slot().name,
                    repo_root=self.root,
                    docker_runner=self.cleanup_runner,
                )
        self.assertEqual(1, len(engine.removals()))
        with locked_state(self.config) as store:
            receipts = operation_receipts(store)
        self.assertCountEqual(
            [(row["operation"], row["status"]) for row in receipts],
            [("start-release", "failed"), ("stop-release", "started")],
        )
        self.assertTrue((self.slot() / "lease.json").is_file())
        return (
            failure,
            engine.containers,
            engine.networks,
            [
                (path.name, path.read_bytes())
                for path in sorted(self.slot().iterdir())
            ],
        )

    def test_interrupted_cleanup_matches_interrupted_manual_stop(self):
        self.assertEqual(
            self.interrupted_stop_state(True),
            self.interrupted_stop_state(False),
        )

    def verify_completed(self):
        with locked_state(self.config) as store:
            return release.verify_completed_private_release(
                self.config,
                store,
                self.revision,
                self.plan,
                repo_root=self.root,
            )

    def receipts(self):
        return {
            str(path.relative_to(self.config.state_root)): (
                path.stat().st_ino,
                path.stat().st_mtime_ns,
                path.read_bytes(),
            )
            for path in self.config.state_root.rglob("*")
            if path.is_file()
        }

    def slot(self):
        return (
            self.config.state_root
            / "releases"
            / self.project.removeprefix("depositar-ai-")
        )

    def route(self, **changes):
        """Publish an active pointer to another release on the same catalog."""
        pointer = {
            "schema_version": 1,
            "status": "gateway_active",
            "revision": "6" * 40,
            "project": release.composition.GATEWAY_PROJECT,
            "release_project": "depositar-ai-release-"
            + self.values["lease"]["bundle_id"][:12]
            + "-"
            + "6" * 12,
            "bundle_id": self.values["lease"]["bundle_id"],
            "manifest_sha256": self.values["lease"]["manifest_sha256"],
            "activation_complete_sha256": "7" * 64,
            "active_changed": True,
            **changes,
        }
        # Not through locked_state: a running operation may hold it.
        root = os.open(self.config.state_root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            private_io.write_json(
                root,
                "active.json",
                pointer,
                replace=os.path.exists(self.config.state_root / "active.json"),
                max_bytes=1024 * 1024,
            )
        finally:
            os.close(root)
        return pointer

    def test_start_beside_a_routed_release_loads_it_as_the_peer(self):
        pointer = self.route()
        peer_context = {"fixture": "routed catalog"}
        peer_authority = {"fixture": "routed query authority"}
        routed = SimpleNamespace(
            catalog=SimpleNamespace(
                context=peer_context, authority=peer_authority
            ),
            compose=self.values["compose"],
            release_proof=self.proof,
        )
        hosts, checks = [], []

        def query(context, *, observe_runtime, deadline):
            if context is peer_context:
                return peer_authority
            return self.query(
                context, observe_runtime=observe_runtime, deadline=deadline
            )

        class Recording(release._Host):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                hosts.append(self)

            def verify_peer_authority(self, **options):
                checks.append(self)
                return super().verify_peer_authority(**options)

        with (
            mock.patch.object(release, "_Host", Recording),
            mock.patch.object(release.query, "verify_authority", query),
            mock.patch.object(
                release.release_peer, "load", return_value=routed
            ) as load,
        ):
            result = self.invoke()
        self.assertEqual("private_release_running", result["status"])
        self.assertEqual(load.call_args.args[3], pointer)
        self.assertEqual(
            load.call_args.kwargs["identity"]["project"], self.project
        )
        self.assertTrue(hosts)
        self.assertTrue(all(host.peer is routed for host in hosts))
        # A peer on another catalog is loaded with it and checked live.
        self.assertTrue(callable(load.call_args.kwargs["catalogs"]))
        self.assertEqual([hosts[0], hosts[0]], checks)
        self.assertEqual(
            [peer_context, self.context],
            [call.args[0] for call in self.live_access.call_args_list],
        )
        with locked_state(self.config) as store:
            self.assertEqual(store.read("active.json"), pointer)

    def test_pointer_change_during_start_blocks_completion(self):
        self.route()

        def switch(call):
            if self.docker.started:
                self.route(activation_complete_sha256="8" * 64)

        self.on_observe = switch
        with mock.patch.object(
            release.release_peer, "load", return_value=None
        ):
            with self.assertRaisesRegex(
                release.ReleaseError, "^release_peer_pointer_changed$"
            ):
                self.invoke()
        self.assertTrue(self.docker.started)
        self.assertFalse((self.slot() / "complete.json").exists())

    def test_peer_refusal_keeps_its_code_and_starts_nothing(self):
        self.route()
        refusal = release.release_peer.PeerError(
            "release_peer_catalog_not_shared"
        )
        with mock.patch.object(
            release.release_peer, "load", side_effect=refusal
        ):
            with self.assertRaisesRegex(
                release.ReleaseError, "^release_peer_catalog_not_shared$"
            ):
                self.invoke()
        self.assertFalse(self.docker.started)
        self.assertFalse(self.slot().exists())

    def check_peer_query_permission_drift(self, *, after_acceptance):
        pointer = self.route()
        peer_context = {"fixture": "routed catalog"}
        peer_authority = {"fixture": "routed query authority"}
        peer = SimpleNamespace(
            catalog=SimpleNamespace(
                context=peer_context, authority=peer_authority
            ),
            compose=self.values["compose"],
            release_proof=self.proof,
        )

        def query(context, *, observe_runtime, deadline):
            if context is not peer_context:
                return self.query(
                    context, observe_runtime=observe_runtime, deadline=deadline
                )
            if not after_acceptance or self.probe.called:
                raise release.query.RuntimeError(
                    "catalog_query_permissions_or_projection_changed"
                )
            return peer_authority

        with (
            mock.patch.object(release.release_peer, "load", return_value=peer),
            mock.patch.object(release.query, "verify_authority", query),
            self.assertRaisesRegex(
                release.ReleaseError, "^release_verification_failed$"
            ),
        ):
            self.invoke()
        self.assertEqual(self.docker.started, after_acceptance)
        self.assertEqual(self.probe.called, after_acceptance)
        self.assertFalse((self.slot() / "complete.json").exists())
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )
        with locked_state(self.config) as store:
            self.assertEqual(store.read("active.json"), pointer)

    def test_routed_catalog_query_permission_drift_blocks_beside_start(self):
        self.check_peer_query_permission_drift(after_acceptance=False)
        self.assertFalse(self.slot().exists())

    def test_routed_catalog_query_permission_drift_blocks_beside_completion(
        self,
    ):
        self.check_peer_query_permission_drift(after_acceptance=True)
        self.assertTrue((self.slot() / "lease.json").is_file())

    def test_b_permissions_changed_during_a_scan_block_completion(self):
        pointer = self.route()
        a = SimpleNamespace(
            context={"fixture": "A"}, authority={"fixture": "A authority"}
        )
        checks = []
        deadlines = []
        locks = set()
        b_drifted = False

        @contextmanager
        def lock(context):
            key = id(context)
            locks.add(key)
            try:
                yield
            finally:
                locks.remove(key)

        def load(*args, catalogs, **kwargs):
            return SimpleNamespace(
                catalog=catalogs(a.authority),
                compose=self.values["compose"],
                release_proof=self.proof,
            )

        def catalog(_config, stack, _docker, _own, _lease):
            stack.enter_context(release.execution.operation_lock(a.context))
            return a

        def full(context, *, observe_runtime, deadline):
            nonlocal b_drifted
            deadlines.append(deadline)
            if context is a.context:
                checks.append("A full")
                b_drifted = self.probe.called
                return a.authority
            checks.append("B full")
            return self.query(
                context, observe_runtime=observe_runtime, deadline=deadline
            )

        def short(context, _authority, _snapshot, *, deadline):
            deadlines.append(deadline)
            self.assertEqual({id(a.context), id(self.context)}, locks)
            checks.append("A short" if context is a.context else "B short")
            if context is self.context and b_drifted:
                raise release.query.RuntimeError("fixture_permissions_changed")

        self.live_access.side_effect = short
        with (
            mock.patch.object(release.execution, "operation_lock", lock),
            mock.patch.object(release.release_peer, "_catalog", catalog),
            mock.patch.object(release.release_peer, "load", load),
            mock.patch.object(release.query, "verify_authority", full),
            self.assertRaisesRegex(
                release.ReleaseError, "^release_verification_failed$"
            ),
        ):
            self.invoke()
        self.assertEqual(
            ["B full", "A full", "B full", "A full", "A short", "B short"],
            checks,
        )
        self.assertEqual(1, len(set(deadlines)))
        self.assertTrue((self.slot() / "lease.json").is_file())
        self.assertFalse((self.slot() / "complete.json").exists())
        with locked_state(self.config) as store:
            self.assertEqual(pointer, store.read("active.json"))

    def test_low_remaining_time_refuses_before_release_state_changes(self):
        pointer = self.route()
        now = 100
        deadline = now + release.runtime_docker.TOTAL_SECONDS
        a = SimpleNamespace(
            context={"fixture": "A"}, authority={"fixture": "A authority"}
        )
        checked = []

        def query(context, *, observe_runtime, deadline):
            nonlocal now
            checked.append(deadline)
            if context is exhausted_by:
                now = deadline - 1
            if context is a.context:
                return a.authority
            observe_runtime()
            return self.authority

        for count, exhausted_by in enumerate((self.context, a.context), 1):
            now = 100
            checked.clear()
            with (
                self.subTest(catalog=exhausted_by),
                mock.patch.object(
                    release, "time", SimpleNamespace(monotonic=lambda: now)
                ),
                mock.patch.object(
                    release.release_peer,
                    "load",
                    return_value=SimpleNamespace(catalog=a),
                ),
                mock.patch.object(release.query, "verify_authority", query),
                self.assertRaisesRegex(
                    release.ReleaseError, "^release_operation_deadline$"
                ),
            ):
                self.invoke()
            self.assertEqual([deadline] * count, checked)
        self.assertFalse(self.docker.started)
        self.assertFalse((self.config.state_root / "releases").exists())
        self.session_store.assert_not_called()
        self.probe.assert_not_called()
        with locked_state(self.config) as store:
            self.assertEqual(pointer, store.read("active.json"))

    def test_another_releases_standby_binding_blocks_a_third_release(self):
        self.route()
        root = os.open(self.config.state_root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            standby = private_io.open_child_directory(
                root, "gateway-standby", create=True
            )
            private_io.write_json(
                standby,
                "intent.json",
                {"release_project": "depositar-ai-release-b", "revision": "b"},
                max_bytes=1024,
            )
            os.close(standby)
        finally:
            os.close(root)
        with mock.patch.object(
            release.release_peer, "load", side_effect=AssertionError
        ):
            with self.assertRaisesRegex(
                release.ReleaseError, "^release_peer_standby_recorded$"
            ):
                self.invoke()
        self.assertFalse(self.docker.started)
        self.assertFalse(self.slot().exists())

    def test_an_open_switch_blocks_a_release_start(self):
        self.route()
        os.mkdir(self.config.state_root / "gateway-switch", 0o700)
        with mock.patch.object(
            release.release_peer, "load", side_effect=AssertionError
        ):
            with self.assertRaisesRegex(
                release.ReleaseError, "^release_peer_switch_open$"
            ):
                self.invoke()
        self.assertFalse(self.docker.started)
        self.assertFalse(self.slot().exists())

    def test_maintenance_start_waits_for_the_original_session_store(self):
        sessions = release.session_store
        root = self.config.state_root / sessions.DIRECTORY
        rows, network = snapshot(root)
        row = rows[0]
        row["State"].update(Status="exited", Running=False)
        network["Containers"] = {}
        identifier = IDENTITY["container"]
        with locked_state(self.config) as store:
            fd = private_io.open_child_directory(
                store.fd, sessions.DIRECTORY, create=True
            )
            try:
                sessions._provision(root, fd, sessions._config(root))
                private_io.write_json(
                    fd, "identity.json", IDENTITY, max_bytes=16384
                )
            finally:
                os.close(fd)
        self.session_store.side_effect = self.ensure_recorded_sessions
        original_call = self.docker.call
        events = []

        def command(arguments, **options):
            if arguments == ["start", identifier]:
                with self.assertRaisesRegex(
                    ValueError, "product_operation_busy"
                ):
                    with locked_state(self.config):
                        self.fail("release start must hold the product lock")
                events.append("Redis started")
                row["State"].update(Status="running", Running=True)
                network["Containers"] = {identifier: {}}
                return b""
            if arguments == ["inspect", identifier]:
                events.append("Redis healthy")
                return json.dumps(rows).encode()
            if "up" in arguments:
                events.append("BFF started")
            return original_call(arguments, **options)

        with (
            mock.patch.object(self.docker, "call", side_effect=command),
            mock.patch.object(
                sessions, "_observe", return_value=(rows, network)
            ),
        ):
            self.invoke()
        self.assertEqual(
            events, ["Redis started", "Redis healthy", "BFF started"]
        )

    def test_fresh_start_seals_private_receipts_only_after_required_probe(
        self,
    ):
        result = self.invoke()
        self.assertEqual("private_release_running", result["status"])
        self.assertFalse(result["runtime_reused"])
        self.assertFalse(result["active_changed"])
        self.assertFalse(result["gateway_verified"])
        self.assertFalse(result["search_quality_verified"])
        self.assertFalse(result["ports_published"])
        self.assertTrue(result["two_turn_search_verified"])
        self.assertTrue(result["model_warmup_verified"])
        self.assertEqual(1, self.probe.call_count)
        self.assertEqual(2, self.queries)
        self.assertGreaterEqual(self.runtime_calls, 5)
        self.assertEqual(release.FILES, set(os.listdir(self.slot())))
        for path in self.slot().iterdir():
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            self.assertNotIn("PRIVATE_SENTINEL", path.read_text())
        with locked_state(self.config) as store:
            expected = dict(result)
            expected.pop("runtime_reused")
            self.assertEqual(expected, store.read("release-candidate.json"))
        self.assertFalse((self.config.state_root / "active.json").exists())
        listing = self.config.state_root / eligibility.DIRECTORY
        self.assertEqual(
            eligibility.EMPTY, eligibility.Reader(listing).current()
        )

    def test_completed_reuse_reobserves_authority_and_probe_without_up(self):
        first = self.invoke()
        calls = copy.deepcopy(self.docker.calls)
        second = self.invoke()
        self.assertTrue(second["runtime_reused"])
        self.assertEqual(
            {
                key: value
                for key, value in first.items()
                if key != "runtime_reused"
            },
            {
                key: value
                for key, value in second.items()
                if key != "runtime_reused"
            },
        )
        self.assertEqual(2, self.probe.call_count)
        self.assertEqual(4, self.queries)
        self.assertEqual(
            [call for call in calls if call[0] == "compose"],
            [call for call in self.docker.calls if call[0] == "compose"],
        )

    def test_verification_requires_completion_without_creating_release_state(
        self,
    ):
        before = self.receipts()
        with self.assertRaises(release.ReleaseError):
            self.verify_completed()
        self.assertEqual(before, self.receipts())
        self.assertFalse((self.config.state_root / "releases").exists())
        self.assertFalse(self.docker.started)
        self.assertFalse(
            any(call[0] == "compose" for call in self.docker.calls)
        )
        self.probe.assert_not_called()

    def test_completed_verification_is_readonly_without_repeating_acceptance(
        self,
    ):
        started = self.invoke()
        before = self.receipts()
        self.docker.calls.clear()
        queries = self.queries
        observed = self.runtime_calls
        model_checks = self.model_checks
        result = self.verify_completed()
        self.assertEqual(
            {
                key: value
                for key, value in started.items()
                if key != "runtime_reused"
            },
            {
                key: value
                for key, value in result.items()
                if key != "runtime_reused"
            },
        )
        self.assertTrue(result["runtime_reused"])
        self.assertEqual(before, self.receipts())
        self.assertFalse(
            any(call[0] == "compose" for call in self.docker.calls)
        )
        self.assertEqual(1, self.probe.call_count)
        self.assertGreater(self.queries, queries)
        self.assertGreater(self.runtime_calls, observed)
        self.assertGreater(self.model_checks, model_checks)

    def test_partial_completed_verification_never_repairs_or_restarts(self):
        self.invoke()
        for filename in release.FILES:
            with self.subTest(filename=filename):
                path = self.slot() / filename
                contents = path.read_bytes()
                path.unlink()
                before = self.receipts()
                self.docker.calls.clear()
                with self.assertRaises(release.ReleaseError):
                    self.verify_completed()
                self.assertEqual(before, self.receipts())
                self.assertFalse(path.exists())
                self.assertFalse(
                    any(call[0] == "compose" for call in self.docker.calls)
                )
                self.assertEqual(1, self.probe.call_count)
                path.write_bytes(contents)
                path.chmod(0o600)

    def test_completed_verification_rejects_missing_pointer_without_repair(
        self,
    ):
        self.invoke()
        pointer = self.config.state_root / "release-candidate.json"
        pointer.unlink()
        before = self.receipts()
        self.docker.calls.clear()
        with self.assertRaises(release.ReleaseError):
            self.verify_completed()
        self.assertEqual(before, self.receipts())
        self.assertFalse(pointer.exists())
        self.assertFalse(
            any(call[0] == "compose" for call in self.docker.calls)
        )
        self.assertEqual(1, self.probe.call_count)

    def test_completed_verification_rejects_authority_drift_without_acceptance(
        self,
    ):
        self.invoke()
        before = self.receipts()
        for authority in ("source", "query", "credential", "image"):
            with self.subTest(authority=authority):
                query_authority = copy.deepcopy(self.authority)
                images = copy.deepcopy(self.images)
                self.source_changed = authority == "source"
                self.key_drift_after_start = authority == "credential"
                if authority == "query":
                    self.authority["changed"] = True
                elif authority == "image":
                    self.images["web"]["Id"] = "sha256:" + "f" * 64
                self.docker.calls.clear()
                try:
                    with self.assertRaises(release.ReleaseError):
                        self.verify_completed()
                    self.assertEqual(before, self.receipts())
                    self.assertFalse(
                        any(call[0] == "compose" for call in self.docker.calls)
                    )
                    self.assertEqual(1, self.probe.call_count)
                finally:
                    self.source_changed = False
                    self.key_drift_after_start = False
                    self.authority = query_authority
                    self.images = images

    def test_completed_verification_rejects_replaced_and_restarted_runtime(
        self,
    ):
        self.invoke()
        before = self.receipts()
        original = copy.deepcopy(self.proof)
        for change in ("container", "start"):
            with self.subTest(change=change):
                self.proof = copy.deepcopy(original)
                if change == "container":
                    self.proof["container_ids"]["web"] = "f" * 64
                else:
                    self.proof["start_identity_sha256"] = "f" * 64
                self.docker.calls.clear()
                with self.assertRaisesRegex(
                    release.ReleaseError, "completed_runtime_changed"
                ):
                    self.verify_completed()
                self.assertEqual(before, self.receipts())
                self.assertFalse(
                    any(call[0] == "compose" for call in self.docker.calls)
                )
                self.assertEqual(1, self.probe.call_count)

    def test_runtime_drift_during_completed_verification_is_rejected(self):
        self.invoke()
        before = self.receipts()
        observation = self.runtime_calls

        def restart(count):
            if count == observation + 2:
                self.proof["start_identity_sha256"] = "f" * 64

        self.on_observe = restart
        self.docker.calls.clear()
        with self.assertRaises(release.ReleaseError):
            self.verify_completed()
        self.assertEqual(before, self.receipts())
        self.assertFalse(
            any(call[0] == "compose" for call in self.docker.calls)
        )
        self.assertEqual(1, self.probe.call_count)

    def test_completed_verification_handle_exit_failure_is_not_success(self):
        self.invoke()
        before = self.receipts()
        self.close_failure = True
        self.docker.calls.clear()
        with self.assertRaises(release.ReleaseError):
            self.verify_completed()
        self.assertEqual(before, self.receipts())
        self.assertFalse(
            any(call[0] == "compose" for call in self.docker.calls)
        )
        self.assertEqual(1, self.probe.call_count)

    def test_successful_model_handle_exit_cannot_hide_receipt_drift(self):
        self.invoke()
        for path in (
            self.slot() / "lease.json",
            self.slot() / "complete.json",
            self.config.state_root / "release-candidate.json",
        ):
            with self.subTest(receipt=path.name):
                contents = path.read_bytes()
                changed = json.loads(contents)
                changed["unexpected"] = True
                changed = json.dumps(changed).encode()

                @contextmanager
                def mutate_on_close(*args, **kwargs):
                    with self.models(*args, **kwargs) as materials:
                        yield materials
                    path.write_bytes(changed)

                self.docker.calls.clear()
                try:
                    with (
                        mock.patch.object(
                            release.inference,
                            "_verified_models",
                            mutate_on_close,
                        ),
                        self.assertRaises(release.ReleaseError),
                    ):
                        self.verify_completed()
                    self.assertEqual(changed, path.read_bytes())
                    self.assertFalse(
                        any(call[0] == "compose" for call in self.docker.calls)
                    )
                    self.assertEqual(1, self.probe.call_count)
                finally:
                    path.write_bytes(contents)

    def test_failed_up_keeps_started_intent_and_refuses_blind_retry(self):
        self.docker.fail_up = True
        with self.assertRaises(release.ReleaseError):
            self.invoke()
        self.assertEqual(
            {"started.json", "compose.json"}, set(os.listdir(self.slot()))
        )
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )
        self.docker.fail_up = False
        with self.assertRaisesRegex(release.ReleaseError, "partial_state"):
            self.invoke()
        self.assertEqual(1, sum("up" in call for call in self.docker.calls))
        self.probe.assert_not_called()

    def test_mandatory_probe_flags_cannot_publish_complete(self):
        accepted = dict(self.acceptance)
        for field in (
            "model_warmup_verified",
            "readiness_verified",
            "two_turn_search_verified",
            "session_reset_verified",
        ):
            with self.subTest(field=field):
                self.config = replace(
                    self.config, state_root=self.root / ("state-" + field)
                )
                with locked_state(self.config, create=True):
                    pass
                self.docker.started = False
                self.docker.pool.rows.clear()
                self.acceptance = dict(accepted)
                self.acceptance[field] = False
                with self.assertRaisesRegex(
                    release.ReleaseError, "acceptance_blocked"
                ):
                    self.invoke()
                self.assertFalse((self.slot() / "complete.json").exists())

    def test_probe_execution_error_has_fixed_diagnostic_and_no_completion(
        self,
    ):
        private = "PRIVATE_SENTINEL-http-body-or-subprocess-output"
        self.probe.side_effect = release.release_probe.ReleaseProbeError(
            private
        )
        with self.assertRaisesRegex(
            release.ReleaseError, "^release_acceptance_probe_failed$"
        ) as raised:
            self.invoke()
        self.assertNotIn(private, str(raised.exception))
        self.assertEqual(
            release.FILES - {"complete.json"}, set(os.listdir(self.slot()))
        )
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )
        for path in self.slot().iterdir():
            self.assertNotIn(private, path.read_text())

    def test_probe_cannot_claim_gateway(self):
        self.acceptance["gateway_verified"] = True
        with self.assertRaisesRegex(
            release.ReleaseError, "acceptance_invalid"
        ):
            self.invoke()
        self.assertEqual(
            release.FILES - {"complete.json"}, set(os.listdir(self.slot()))
        )

    def test_post_start_query_drift_keeps_no_completion(self):
        self.query_fail_after_start = True
        with self.assertRaises(release.ReleaseError):
            self.invoke()
        self.assertTrue(self.docker.started)
        self.assertFalse((self.slot() / "complete.json").exists())
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )

    def test_post_start_key_authority_drift_keeps_no_completion(self):
        self.key_drift_after_start = True
        with self.assertRaisesRegex(release.ReleaseError, "authority_changed"):
            self.invoke()
        self.assertTrue(self.docker.started)
        self.assertFalse((self.slot() / "complete.json").exists())

    def test_failed_model_handle_exit_cannot_publish_complete(self):
        self.close_failure = True
        with self.assertRaises(release.ReleaseError):
            self.invoke()
        self.assertTrue(self.docker.started)
        self.assertFalse((self.slot() / "complete.json").exists())

    def test_operation_deadline_blocks_release_completion(self):
        clock = SimpleNamespace(monotonic=lambda: 100)

        def accept(*args, **kwargs):
            clock.monotonic = lambda: (
                100 + release.runtime_docker.TOTAL_SECONDS
            )
            return self.acceptance

        self.probe.side_effect = accept
        with (
            mock.patch.object(release, "time", clock),
            self.assertRaisesRegex(
                release.ReleaseError, "^release_operation_deadline$"
            ),
        ):
            self.invoke()
        self.assertTrue((self.slot() / "lease.json").is_file())
        self.assertFalse((self.slot() / "complete.json").exists())
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )

    def test_release_retention_limit_refuses_before_creating_another_slot(
        self,
    ):
        parent = self.slot().parent
        parent.mkdir(mode=0o700)
        for number in range(release.inference.MAX_SLOTS):
            (parent / f"release-{number:012x}-{'0' * 12}").mkdir(mode=0o700)
        prior = set(parent.iterdir())
        with self.assertRaisesRegex(
            release.ReleaseError, "^release_retention_limit$"
        ):
            self.invoke()
        self.assertEqual(set(parent.iterdir()), prior)
        self.assertFalse(self.docker.started)
        self.probe.assert_not_called()

    def test_final_observation_query_authority_drift_blocks_publication(
        self,
    ):
        def drift(count):
            if count == 5:
                self.authority["fixture_changed"] = True

        self.on_observe = drift
        with self.assertRaises(release.ReleaseError):
            self.invoke()
        self.assertTrue(self.docker.started)
        self.assertFalse((self.slot() / "complete.json").exists())
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )

    def test_final_runtime_observation_source_drift_blocks_publication(self):
        def drift(count):
            if count == 5:
                self.source_changed = True

        self.on_observe = drift
        with self.assertRaises(release.ReleaseError):
            self.invoke()
        self.assertTrue(self.docker.started)
        self.assertFalse((self.slot() / "complete.json").exists())
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )

    def test_final_runtime_observation_key_drift_blocks_publication(self):
        def drift(count):
            if count == 5:
                self.key_drift_after_start = True

        self.on_observe = drift
        with self.assertRaises(release.ReleaseError):
            self.invoke()
        self.assertTrue(self.docker.started)
        self.assertFalse((self.slot() / "complete.json").exists())
        self.assertFalse(
            (self.config.state_root / "release-candidate.json").exists()
        )

    def test_unowned_existing_runtime_is_not_adopted(self):
        self.existing = True
        with self.assertRaisesRegex(
            release.ReleaseError, "existing_runtime_not_adopted"
        ):
            self.invoke()
        self.assertFalse(self.docker.started)
        self.assertFalse(self.slot().exists())
        self.probe.assert_not_called()

    def test_completed_start_identity_drift_is_rejected_before_probe(self):
        self.invoke()
        self.proof["start_identity_sha256"] = "c" * 64
        with self.assertRaisesRegex(
            release.ReleaseError, "completed_runtime_changed"
        ):
            self.invoke()
        self.assertEqual(1, self.probe.call_count)

    def test_missing_completed_pointer_is_not_reconstructed(self):
        self.invoke()
        (self.config.state_root / "release-candidate.json").unlink()
        with self.assertRaises(release.ReleaseError):
            self.invoke()
        self.assertEqual(1, self.probe.call_count)

    def test_receipt_tamper_and_unexpected_slot_files_are_rejected(self):
        self.invoke()
        path = self.slot() / "unexpected.json"
        path.write_bytes(private_io.canonical({"fixture": True}))
        path.chmod(0o600)
        with self.assertRaisesRegex(release.ReleaseError, "partial_state"):
            self.invoke()
        self.assertEqual(1, self.probe.call_count)

    def test_unsupported_daemon_does_not_create_release_slot(self):
        self.docker.ostype = "windows"
        with self.assertRaisesRegex(
            release.ReleaseError, "daemon_unsupported"
        ):
            self.invoke()
        self.assertFalse((self.config.state_root / "releases").exists())


if __name__ == "__main__":
    unittest.main()
