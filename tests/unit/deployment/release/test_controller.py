"""Private release orchestration with real private receipts and fake IO edges.

Source, image, runtime and query validators have separate drift regressions.
These tests exercise mutation ordering, mandatory acceptance, completed reuse
and interrupted-state publication without Docker or reading actual credentials.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext, redirect_stdout
from dataclasses import replace
import copy
import errno
import io
import json
import os
from pathlib import Path
import shutil
import signal
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from search.operations import lifecycle
from search.operations.deployment import teardown
from search.operations.deployment.release import controller as release
from search.operations.deployment.restart import controller as restart
from search.operations.shared import (
    persistent_usage,
    private_io,
    runtime_probe,
)
from search.operations.state import locked_state, operation_receipts
from tests.unit.deployment.network_fixtures import NetworkCommands
from tests.unit.deployment.test_composition import product
from tests.unit.deployment.release.test_runtime import evidence
from tests.unit.deployment.test_session_store import IDENTITY, snapshot
from tests.unit.deployment.test_teardown import FakeDocker, PREFIX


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
            self.started = True
            if self.fail_up:
                raise ValueError("PRIVATE_SENTINEL compose failed")
            self.on_up()
        return b""

    def inspect(self, identifier):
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
        self.read_inventory = release.runtime_docker.project_inventory
        self.runtime_docker = release.runtime_docker.Docker
        self.verify_private_release = (
            release.release_probe.verify_private_release
        )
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
                {"fixture": {"image_id": "sha256:" + "6" * 64}},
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

    def ensure_sessions(self, store, docker, *, reserved):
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
        if docker is not self.docker:
            return self.read_inventory(docker, project)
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

    def simulate_warmup_failure(
        self, failed_role, *, clock=None, consume=None
    ):
        """Run the warmup script and validate its host receipt with fake IO."""
        probe = release.release_probe
        roles = set()

        def warm(row, role, *args):
            roles.add(role)
            if role == failed_role:
                raise ValueError("injected warmup failure")
            context = (
                probe.SCOPE_NUM_CTX
                if role == "scope"
                else probe.PLANNER_OPTIONS["num_ctx"]
            )
            row.update(
                status="ready",
                code="ready",
                processor="GPU",
                resident_before=False,
                num_ctx=context,
                size_bytes=1024,
                vram_bytes=1024,
                load_ms=1,
                prompt_ms=1,
                decode_ms=1,
                prompt_eval_count=1,
                eval_count=1,
            )

        def command(arguments, *, timeout):
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, probe.WARMUP_SECONDS)
            self.assertEqual(probe._WARMUP_SCRIPT, arguments[5])
            output = io.StringIO()
            with (
                redirect_stdout(output),
                mock.patch.object(sys, "argv", ["-c", *arguments[6:]]),
            ):
                exec(probe._WARMUP_SCRIPT, {})
            if consume is not None:
                consume(timeout)
            return output.getvalue().encode()

        def acceptance(_docker, ids, **identity):
            if clock is not None:
                identity["clock"] = clock
            return self.verify_private_release(
                SimpleNamespace(call=command), ids, **identity
            )

        self.enterContext(mock.patch.object(runtime_probe, "_warm_role", warm))
        self.probe.side_effect = acceptance
        return roles

    def warmup_cleanup_fixture(self):
        pointer = self.route()
        incumbent = pointer["release_project"]
        engine = FakeDocker()
        website = self.project + "_website"
        incumbent_network = incumbent + "_website"
        engine.network(incumbent_network, incumbent)
        engine.run(incumbent, {incumbent_network}, 3)
        engine.run(pointer["project"], {incumbent_network}, 1)
        lease = self.values["lease"]
        incumbent_runtime = copy.deepcopy((engine.containers, engine.networks))

        def launch():
            engine.network(website, self.project)
            engine.networks[website]["Id"] = self.proof["network_ids"][website]
            for identifier in self.proof["container_ids"].values():
                engine.containers[identifier] = {
                    "project": self.project,
                    "networks": {website},
                    "status": "running",
                }

        def daemon(argv, **options):
            arguments = argv[PREFIX:]
            result = engine(argv, **options)
            if arguments[:2] == ["network", "rm"]:
                pool = self.docker.pool
                identifier = next(
                    key
                    for key, row in pool.rows.items()
                    if row["name"] == website
                )
                pool.call(["network", "rm", identifier])
            self.docker.started = any(
                row["project"] == self.project
                for row in engine.containers.values()
            )
            return result

        def docker(client, runner, **options):
            if client.name.startswith("depositar-teardown-"):
                return self.runtime_docker(client, daemon, **options)
            return self.docker

        release.runtime_docker.Docker.side_effect = docker
        self.docker.on_up = launch
        peer = SimpleNamespace(
            catalog=None, compose=self.compose, release_proof=self.proof
        )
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
        return pointer, engine, incumbent_runtime

    def start_release(self):
        return lifecycle.start_release(self.config, repo_root=self.root)

    def assert_warmup_cleanup_and_retry(self, role):
        pointer, daemon, incumbent = self.warmup_cleanup_fixture()
        roles = self.simulate_warmup_failure(role)
        lease = self.values["lease"]
        with self.assertRaisesRegex(
            release.ReleaseError, "acceptance_blocked"
        ):
            self.start_release()
        self.assertEqual(roles, {"scope", "planner"})
        self.assertFalse(self.slot().exists())
        self.assertEqual((daemon.containers, daemon.networks), incumbent)
        with locked_state(self.config) as store:
            self.assertEqual(pointer, store.read("active.json"))
            teardown.verify_retired(store, reserve=1)
        retired = self.config.state_root / "retired" / "0001-release"
        self.assertEqual(
            lease,
            json.loads(
                (retired / self.slot().name / "lease.json").read_bytes()
            ),
        )
        self.assertEqual(
            {"schema_version", "kind", "removed"},
            json.loads((retired / "retired.json").read_bytes()).keys(),
        )
        self.assertTrue(all(argv[0] != "exec" for argv in daemon.calls))
        self.probe.side_effect = lambda *args, **kwargs: dict(self.acceptance)
        self.assertEqual(
            "private_release_running", self.start_release()["status"]
        )

    def test_scope_warmup_failure_retires_only_the_new_release(self):
        self.assert_warmup_cleanup_and_retry("scope")

    def test_planner_warmup_failure_retires_only_the_new_release(self):
        self.assert_warmup_cleanup_and_retry("planner")

    def test_warmup_failure_never_retires_a_completed_release(self):
        _, daemon, _ = self.warmup_cleanup_fixture()
        self.start_release()
        before = copy.deepcopy((daemon.containers, daemon.networks))
        self.simulate_warmup_failure("scope")
        with self.assertRaisesRegex(
            release.ReleaseError, "acceptance_blocked"
        ):
            self.start_release()
        self.assertEqual(before, (daemon.containers, daemon.networks))
        self.assertTrue((self.slot() / "complete.json").is_file())
        self.assertFalse((self.config.state_root / "retired").exists())

    def assert_cleanup_refused(self, reason):
        pointer, daemon, _ = self.warmup_cleanup_fixture()
        self.simulate_warmup_failure("scope")
        original = self.probe.side_effect

        def warmup(*args, **kwargs):
            before["runtime"] = copy.deepcopy(
                (daemon.containers, daemon.networks)
            )
            before["files"] = {
                key: value
                for key, value in self.receipts().items()
                if not key.startswith("op-")
            }
            return original(*args, **kwargs)

        before = {}
        self.probe.side_effect = warmup
        with self.assertLogs(lifecycle.__name__, "WARNING") as logs:
            with self.assertRaisesRegex(
                release.ReleaseError, "acceptance_blocked"
            ):
                self.start_release()
        self.assertIn(reason, "\n".join(logs.output))
        self.assertEqual(
            before["runtime"], (daemon.containers, daemon.networks)
        )
        self.assertEqual(
            before["files"],
            {
                key: value
                for key, value in self.receipts().items()
                if not key.startswith("op-")
            },
        )
        self.assertEqual([], daemon.removals())
        with locked_state(self.config) as store:
            self.assertEqual(pointer, store.read("active.json"))
        with self.assertRaisesRegex(release.ReleaseError, "partial_state"):
            self.start_release()

    def test_warmup_failure_preserves_resources_when_retirement_indexes_end(
        self,
    ):
        entry = self.config.state_root / "retired" / "9999-release"
        entry.parent.mkdir(mode=0o700)
        entry.mkdir(mode=0o700)
        seal = entry / "retired.json"
        seal.write_bytes(
            private_io.canonical({"schema_version": 1, "kind": "release"})
        )
        seal.chmod(0o600)
        self.assert_cleanup_refused("teardown_retired_state_invalid")

    def test_warmup_failure_preserves_resources_when_retirement_quota_ends(
        self,
    ):
        with mock.patch.object(persistent_usage, "RETIRED_BYTES", 0):
            self.assert_cleanup_refused("teardown_retired_capacity")

    def test_warmup_cleanup_checks_route_lease_and_slot_before_removing(self):
        for change in ("route", "lease", "slot", "start-revision"):
            with self.subTest(change=change):
                self.assert_changed_target_refused(change)

    def assert_changed_target_refused(self, change):
        self.config = replace(self.config, state_root=self.root / change)
        self.docker.started = False
        self.docker.pool.rows.clear()
        with locked_state(self.config, create=True):
            pass
        _, engine, _ = self.warmup_cleanup_fixture()
        self.simulate_warmup_failure("scope")
        run = FakeDocker.__call__

        def change_before_removal(argv, **options):
            result = run(engine, argv, **options)
            if argv[PREFIX] == "ps" and "network=" in argv[-1]:
                self.replace_target(change)
            return result

        with (
            mock.patch.object(
                FakeDocker, "__call__", side_effect=change_before_removal
            ),
            self.assertLogs(lifecycle.__name__, "WARNING"),
            self.assertRaisesRegex(release.ReleaseError, "acceptance_blocked"),
        ):
            self.start_release()
        self.assertEqual([], engine.removals())
        self.assertTrue(self.slot().exists())

    def replace_target(self, change):
        if change == "route":
            path = self.config.state_root / "active.json"
            pointer = json.loads(path.read_bytes())
            pointer["release_project"] = self.project
            path.write_bytes(private_io.canonical(pointer))
        elif change == "lease":
            (self.slot() / "lease.json").write_text('{"fixture":"replaced"}\n')
        elif change == "start-revision":
            path = self.slot() / "started.json"
            started = json.loads(path.read_bytes())
            started["revision"] = "f" * 40
            path.write_bytes(private_io.canonical(started))
        else:
            prior = self.slot().with_name("displaced")
            self.slot().rename(prior)
            shutil.copytree(prior, self.slot())

    def assert_shared_deadline(self, *, refresh_remaining=None):
        _, engine, _ = self.warmup_cleanup_fixture()
        now, timeouts = [100.0], []
        clock = SimpleNamespace(monotonic=lambda: now[0])
        budget = refresh_remaining or release.release_probe.WARMUP_SECONDS
        run = FakeDocker.__call__

        def consume(timeout):
            self.assertEqual(timeout, budget)
            assert_locked()
            now[0] += timeout - 4

        def docker_call(argv, *, timeout, **options):
            assert_locked()
            timeouts.append(timeout)
            result = run(engine, argv, timeout=timeout, **options)
            now[0] += timeout
            return result

        def assert_locked():
            with self.assertRaisesRegex(ValueError, "product_operation_busy"):
                with locked_state(self.config):
                    self.fail("product lock became available")

        self.simulate_warmup_failure(
            "scope", clock=clock.monotonic, consume=consume
        )
        with (
            mock.patch.object(release, "time", clock),
            mock.patch.object(teardown, "time", clock),
            mock.patch.object(persistent_usage, "time", clock),
            mock.patch.object(release.runtime_docker, "time", clock),
            mock.patch.object(FakeDocker, "__call__", side_effect=docker_call),
            self.assertLogs(lifecycle.__name__, "WARNING"),
            self.assertRaisesRegex(release.ReleaseError, "acceptance_blocked"),
        ):
            if refresh_remaining is None:
                self.start_release()
            else:
                self.refresh_release(100 + refresh_remaining)
        self.assertEqual([4], timeouts)
        self.assertEqual(100 + budget, now[0])
        self.assertEqual([], engine.removals())
        self.assertTrue((self.slot() / "lease.json").is_file())
        self.assertFalse((self.config.state_root / "retired").exists())
        with locked_state(self.config):
            pass

    def refresh_release(self, deadline):
        options = dict.fromkeys(
            (
                "source_runner",
                "docker_runner",
                "runner",
                "gpu_runner",
                "http_probe",
            )
        )
        options.update(repo_root=self.root, deadline=int(deadline * 10**9))
        with locked_state(self.config) as store:
            steps = lifecycle._refresh_steps(
                self.config,
                store,
                self.revision,
                {
                    "inference": None,
                    "release_slot": "old",
                    "catalog_slot": "old",
                },
                options,
            )
            name, action = steps[0]
            self.assertEqual("start-release", name)
            action()

    def test_docker_cleanup_has_only_the_remaining_warmup_budget(self):
        self.assert_shared_deadline()

    def test_refresh_deadline_caps_warmup_and_cleanup(self):
        self.assert_shared_deadline(refresh_remaining=45)

    def stop_release(self):
        return lifecycle.stop_release(
            self.config, slot=self.slot().name, repo_root=self.root
        )

    def retirement_entry(self):
        return self.config.state_root / "retired" / "0001-release"

    def stop_snapshot(self, engine):
        root = self.config.state_root
        with locked_state(self.config) as store:
            receipts = sorted(
                operation_receipts(store), key=lambda value: value["operation"]
            )
        files = {
            path.relative_to(root).with_name(
                ".record-tmp"
                if path.name.startswith(".record-")
                else path.name
            ): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file() and not path.name.startswith("op-")
        }
        return (
            copy.deepcopy((engine.containers, engine.networks)),
            {
                path.relative_to(root)
                for path in root.rglob("*")
                if path.is_dir()
            },
            files,
            receipts,
        )

    def prepare_stop_comparison(self, name, *, automatic):
        self.config = replace(self.config, state_root=self.root / name)
        if self.config.state_root.exists():
            shutil.rmtree(self.config.state_root)
        self.docker.started = False
        self.docker.pool.rows.clear()
        with locked_state(self.config, create=True):
            pass
        _, engine, _ = self.warmup_cleanup_fixture()
        self.simulate_warmup_failure("scope")
        if not automatic:
            with (
                mock.patch.object(
                    lifecycle,
                    "_stop_failed_warmup",
                    return_value=nullcontext(),
                ),
                self.assertRaisesRegex(
                    release.ReleaseError, "^release_acceptance_blocked$"
                ),
            ):
                self.start_release()
        return engine

    def stop_outcome(self, action):
        try:
            return action()["status"]
        except OSError as error:
            return errno.errorcode[error.errno]
        except ValueError as error:
            return str(error)

    def recovery_admission(self):
        with locked_state(self.config) as store:
            return restart.close_interrupted(store, self.revision)

    def stop_fault(self, fault):
        """Inject faults in the native stop path using real temporary state."""
        rename, link, replace_file = os.rename, os.link, os.replace
        entry = self.retirement_entry()

        def fail():
            raise OSError(errno.ENOSPC, "fixture")

        def move(source, destination, **options):
            if source == self.slot().name:
                if fault == "slot-rename":
                    fail()
                lease = self.slot() / "lease.json"
                lease.write_text('{"fixture":"replaced"}\n')
            return rename(source, destination, **options)

        def publish(source, destination, **options):
            if destination == "retired.json":
                fail()
            return link(source, destination, **options)

        def outcome(source, destination, **options):
            if (
                destination.startswith("op-")
                and (entry / "retired.json").exists()
            ):
                fail()
            return replace_file(source, destination, **options)

        attribute, hook = {
            "slot-rename": ("rename", move),
            "lease-at-rename": ("rename", move),
            "seal-publication": ("link", publish),
            "stop-receipt-publication": ("replace", outcome),
        }[fault]
        return mock.patch.object(os, attribute, side_effect=hook)

    def fail_open_archive(self):
        open_file = os.open
        entry = self.retirement_entry().name

        def open_entry(name, flags, *args, **options):
            if name == entry:
                raise OSError(errno.ENOSPC, "fixture")
            return open_file(name, flags, *args, **options)

        return mock.patch.object(os, "open", side_effect=open_entry)

    def fail_network_removal(self):
        run = FakeDocker.__call__

        def call(engine, argv, **options):
            if argv[PREFIX : PREFIX + 2] == ["network", "rm"]:
                raise OSError(errno.EIO, "fixture")
            return run(engine, argv, **options)

        return mock.patch.object(FakeDocker, "__call__", new=call)

    def compare_caught_stop_failure(self, fault, stop_status, retry, complete):
        results = []
        for automatic in (False, True):
            engine = self.prepare_stop_comparison(fault, automatic=automatic)
            action = self.start_release if automatic else self.stop_release
            special_fault = {
                "entry-open": self.fail_open_archive,
                "network-removal": self.fail_network_removal,
            }.get(fault)
            with (
                self.stop_fault(fault)
                if special_fault is None
                else special_fault()
            ):
                outcome = self.stop_outcome(action)
            self.assertEqual(
                "release_acceptance_blocked" if automatic else stop_status,
                outcome,
            )
            results.append(self.stop_snapshot(engine))
            expected_admission = (
                "runtime_recovery_operation_started"
                if fault == "stop-receipt-publication"
                else "admitted"
            )
            self.assertEqual(
                expected_admission,
                self.stop_outcome(
                    lambda: {"status": self.recovery_admission() or "admitted"}
                ),
            )
            with locked_state(self.config) as store:
                if complete:
                    teardown.verify_retired(store, reserve=1)
                else:
                    with self.assertRaisesRegex(
                        (FileNotFoundError, teardown.TeardownError),
                        "retired.json|retired_state_invalid",
                    ):
                        teardown.verify_retired(store, reserve=1)
            self.assertEqual(retry, self.stop_outcome(self.stop_release))
        self.assertEqual(*results)

    def kill_during_stop(self, fault, engine, action):
        """Capture daemon state at SIGKILL while the filesystem stays real."""
        archive = self.retirement_entry()
        sync, docker = os.fsync, FakeDocker.__call__
        read_fd, write_fd = os.pipe()

        def kill():
            inventory = {
                "containers": {
                    key: {**row, "networks": sorted(row["networks"])}
                    for key, row in engine.containers.items()
                },
                "networks": engine.networks,
            }
            os.write(write_fd, json.dumps(inventory).encode())
            os.kill(os.getpid(), signal.SIGKILL)

        def fsync(fd):
            path = Path(os.readlink(f"/proc/self/fd/{fd}"))
            seal_file = path.parent == archive and path.name.startswith(
                ".record-"
            )
            if fault == "before-seal-sync" and seal_file:
                kill()
            if (
                fault == "seal-directory-sync"
                and path == archive
                and (archive / "retired.json").exists()
            ):
                kill()
            sync(fd)
            if fault == "after-seal-sync" and seal_file:
                kill()

        def docker_call(argv, **options):
            result = docker(engine, argv, **options)
            if fault == "first-container-removed" and argv[
                PREFIX : PREFIX + 2
            ] == [
                "rm",
                "--force",
            ]:
                kill()
            return result

        pid = os.fork()
        if pid == 0:
            os.close(read_fd)
            try:
                with (
                    mock.patch.object(os, "fsync", side_effect=fsync),
                    mock.patch.object(
                        FakeDocker, "__call__", side_effect=docker_call
                    ),
                ):
                    action()
            finally:
                os._exit(1)
        os.close(write_fd)
        with os.fdopen(read_fd, "rb") as incoming:
            data = incoming.read()
        _, status = os.waitpid(pid, 0)
        self.assertEqual(-signal.SIGKILL, os.waitstatus_to_exitcode(status))
        inventory = json.loads(data)
        engine.containers = {
            key: {**row, "networks": set(row["networks"])}
            for key, row in inventory["containers"].items()
        }
        engine.networks = inventory["networks"]

    def assert_killed_stop_parity(self, fault):
        results = []
        for automatic in (False, True):
            engine = self.prepare_stop_comparison(fault, automatic=automatic)
            self.kill_during_stop(
                fault,
                engine,
                self.start_release if automatic else self.stop_release,
            )
            results.append(self.stop_snapshot(engine))
            self.assertEqual(
                "product_operation_recovery_required",
                self.stop_outcome(self.stop_release),
            )
            self.assertEqual(
                "runtime_recovery_operation_started",
                self.stop_outcome(
                    lambda: lifecycle.recover_runtime(
                        self.config,
                        repo_root=self.root,
                    )
                ),
            )
        self.assertEqual(*results)

    def test_sigkill_leaves_the_same_state_as_manual_stop(self):
        for fault in (
            "first-container-removed",
            "before-seal-sync",
            "after-seal-sync",
            "seal-directory-sync",
        ):
            with self.subTest(fault=fault):
                self.assert_killed_stop_parity(fault)

    def test_existing_stop_faults_leave_the_same_state_as_manual_stop(self):
        for fault, status, retry, complete in (
            ("network-removal", "teardown_failed", "release_stopped", True),
            (
                "lease-at-rename",
                "release_stopped",
                "teardown_release_unknown",
                True,
            ),
            ("slot-rename", "teardown_failed", "release_stopped", False),
            (
                "seal-publication",
                "teardown_failed",
                "teardown_release_unknown",
                False,
            ),
            ("entry-open", "teardown_failed", "release_stopped", False),
            (
                "stop-receipt-publication",
                "ENOSPC",
                "product_operation_recovery_required",
                True,
            ),
        ):
            with self.subTest(fault=fault):
                self.compare_caught_stop_failure(
                    fault, status, retry, complete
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
            clock.monotonic = (
                lambda: 100 + release.runtime_docker.TOTAL_SECONDS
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
