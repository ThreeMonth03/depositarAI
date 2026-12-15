"""Offline proofs for isolated startup and non-retrying catalog
administration."""

from __future__ import annotations

import copy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

from search.operations import doctor, lifecycle, model_volume
from search.operations import state as product_state
from search.operations.catalog import commands, execution, runtime
from search.operations.catalog.policy import (
    _duration,
    _memory_bytes,
    catalog_bundle_target,
    validate_core_containers,
    validate_runtime,
)
from search.operations.config import ModelDigests, model_volume_name
from tests.unit.deployment.network_fixtures import NetworkCommands
from tests.unit.catalog import test_backend as backend_fixture
from tests.unit.catalog.volume_fixtures import (
    VolumeDocker,
    embedding_inspect,
    set_embedding_mount,
)

REVISION, ROOT = backend_fixture.REVISION, backend_fixture.ROOT


class CatalogRuntimeTests(unittest.TestCase):
    def setUp(self, *, model_digests=None):
        self.prepare_backend()
        if model_digests is not None:
            self.configure_model_volume(model_digests)
        self.use_plan(self.fixture.prepare())
        if model_digests is None:
            self.seed_embedding_fixture()
        else:
            self.seal_index_candidate()

    def prepare_backend(self):
        self.pool = NetworkCommands()
        self.pool.mock_routes(self)
        self.fixture = backend_fixture.CatalogBackendTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

        def compose_normalized_values(compose):
            for name, service in compose["services"].items():
                for field in ("mem_limit", "memswap_limit"):
                    service[field] = str(service[field])
                service["healthcheck"].update(
                    interval="20s",
                    timeout="10s" if name == "ollama-embedding" else "5s",
                    start_period={
                        "opensearch-search": "1m30s",
                        "ollama-embedding": "30s",
                    }[name],
                )

        self.fixture.compose_mutation = compose_normalized_values
        self.source_revision = REVISION
        self.calls = []

    def use_plan(self, plan):
        self.plan = plan
        self.root = Path(self.plan["work_root"])
        self.compose = json.loads(Path(self.plan["compose_file"]).read_text())
        self.volume = VolumeDocker(self)
        self.images = {}
        self.containers = []
        self.network = None
        self.helpers = {}
        self.helper_bundle_loads = []
        self.helper_exit = 0
        self.helper_report_mutation = None
        self.helper_outcome_mutation = None
        self.startup_mutation = None
        self.image_metadata_mutation = None
        self.helper_mutation = None
        self.helper_timeout = False
        self.cleanup_timeout = False
        self.after_build_mutation = None
        self.build_failure_service = None
        reference = self.compose["services"]["ollama-embedding"]["image"]
        self.images[reference] = {
            "Id": "sha256:" + "4" * 64,
            "RepoDigests": [
                reference.split(":", 1)[0] + "@" + reference.split("@", 1)[1]
            ],
            "Config": {"Labels": {}, "Cmd": None, "Entrypoint": None},
        }
        self.images[self.images[reference]["Id"]] = self.images[reference]

    def configure_model_volume(self, digests):
        self.fixture.config = replace(
            self.fixture.config,
            api_model_root=None,
            embedding_model_root=None,
            reranker_model_root=None,
            model_volume=model_volume_name(digests),
            model_digests=digests,
        )
        bundle = self.fixture.bundle
        with product_state.locked_state(
            self.fixture.config, create=True
        ) as store:
            bundles = store.root / "cache/bundles"
            bundles.parent.mkdir(mode=0o700)
            bundles.mkdir(mode=0o700)
            original = Path(bundle["bundle_path"])
            destination = bundles / original.name
            shutil.copytree(original, destination)
            bundle["bundle_path"] = str(destination)

    def seal_index_candidate(self):
        with product_state.locked_state(self.fixture.config) as store:
            store.write(
                "candidate.json",
                {
                    "schema_version": 1,
                    "source_revision": REVISION,
                    "receipt_path": "fixture.json",
                    "bundle_id": self.fixture.bundle["bundle_id"],
                    "bundle_path": self.plan["bundle_path"],
                    "manifest_sha256": self.plan["manifest_sha256"],
                    "document_count": self.plan["document_count"],
                },
            )
            store.write("index-candidate.json", self.plan)

    def start_index(self):
        with patch.object(lifecycle, "revision", return_value=REVISION):
            return lifecycle.start_index(
                self.fixture.config, repo_root=ROOT, runner=self.runner
            )

    def set_observed_embedding_mount(self, observed):
        (row,) = (
            container
            for container in self.containers
            if container["Config"]["Labels"]["com.docker.compose.service"]
            == "ollama-embedding"
        )
        set_embedding_mount(row, observed)

    def seed_embedding_fixture(self):
        (mount,) = self.compose["services"]["ollama-embedding"]["volumes"]
        root = Path(mount["source"])
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.model_file = root / "fixture"
        payload = b"fixture-model"
        self.model_file.write_bytes(payload)
        self.model_file.chmod(0o400)
        plan = {
            "fixture": {
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        }
        mocked = patch.object(doctor, "_ollama_files", return_value=plan)
        mocked.start()
        self.addCleanup(mocked.stop)

    def test_runtime_reuse_rejects_changed_actual_embedding_file(self):
        self.start()
        self.model_file.chmod(0o600)
        self.model_file.write_bytes(b"altered-model")
        self.model_file.chmod(0o400)
        with self.assertRaisesRegex(
            ValueError, "product_model_cache_inventory_mismatch"
        ):
            self.start()

    def completed(self, argv, value="", *, code=0, stderr=""):
        raw = value if type(value) is str else json.dumps(value)
        return subprocess.CompletedProcess(argv, code, raw, stderr)

    def runner(self, argv, *, timeout):
        self.calls.append((argv, timeout))
        if argv[0] == "git":
            return self.git_command(argv, timeout)
        self.assertEqual("docker", argv[0])
        pool_output = self.pool.call(argv[1:])
        if pool_output is not None:
            return self.completed(argv, pool_output)
        # Two-word subcommands never share argv[1] with a one-word family,
        # so lookup order cannot change which fake handles a command.
        handler = self.docker_commands.get(
            tuple(argv[1:3])
        ) or self.docker_commands.get(argv[1])
        if handler is None:
            self.fail("Unexpected command: " + repr(argv))
        return handler(self, argv, timeout)

    def git_command(self, argv, timeout):
        if argv[-2:] == ["rev-parse", "HEAD"]:
            return self.completed(argv, self.source_revision + "\n")
        if "status" in argv:
            return self.completed(argv)
        return self.fixture.runner(argv, timeout=timeout)

    def volume_command(self, argv, timeout):
        return self.volume.runner(argv, timeout=timeout)

    def build_command(self, argv, timeout):
        tag = argv[argv.index("--tag") + 1]
        service = next(
            name
            for name in runtime.SERVICES
            if tag.endswith("-" + name + ":1")
        )
        if service == self.build_failure_service:
            return self.completed(argv, code=1, stderr="private build failure")
        number = {
            "opensearch-search": "2",
            "catalog-admin": "3",
        }[service]
        image_id = "sha256:" + number * 64
        self.write_build_iid(Path(argv[argv.index("--iidfile") + 1]), image_id)
        labels = dict(
            argv[number + 1].split("=", 1)
            for number, argument in enumerate(argv)
            if argument == "--label"
        )
        image = {
            "Id": image_id,
            "Config": {"Labels": labels, "Cmd": None, "Entrypoint": None},
        }
        self.images[tag] = self.images[image_id] = image
        if service == "opensearch-search" and self.after_build_mutation:
            self.after_build_mutation()
        return self.completed(argv)

    def write_build_iid(self, iid, image_id):
        # Both real Docker builders remove the old iidfile first.
        iid.unlink()
        descriptor = os.open(iid, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        os.fchmod(
            descriptor, 0o644
        )  # Observed builder mode, independent of umask.
        with os.fdopen(descriptor, "w") as stream:
            stream.write(image_id)  # Actual Docker IID is 71 bytes without LF.

    def image_inspect_command(self, argv, timeout):
        if argv[-1] not in self.images:
            return self.completed(argv, code=1, stderr="image unavailable")
        image = copy.deepcopy(self.images[argv[-1]])
        if self.image_metadata_mutation:
            self.image_metadata_mutation(image)
        return self.completed(argv, [image])

    def compose_command(self, argv, timeout):
        if "config" in argv:
            normalized = copy.deepcopy(self.compose)
            overlay = json.loads((self.root / "image-lock.json").read_text())
            for name, entry in overlay["services"].items():
                normalized["services"][name].update(entry)
            return self.completed(argv, normalized)
        self.assertIn("up", argv)
        self.assertIn("--no-build", argv)
        self.assertEqual("never", argv[argv.index("--pull") + 1])
        self.assertEqual(660, timeout)
        self.create_services()
        if self.startup_mutation:
            self.startup_mutation()
        return self.completed(argv)

    def ps_command(self, argv, timeout):
        label = argv[-1]
        if label.startswith("id="):
            identifier = label.removeprefix("id=")
            return self.completed(
                argv, identifier if identifier in self.helpers else ""
            )
        ids = (
            list(self.helpers)
            if runtime.LABEL_PREFIX + "admin-project" in label
            else [row["Id"] for row in self.containers]
        )
        return self.completed(argv, "\n".join(ids))

    def inspect_command(self, argv, timeout):
        rows = {row["Id"]: row for row in self.containers}
        rows.update(self.helpers)
        return self.completed(argv, [rows[value] for value in argv[2:]])

    def network_inspect_command(self, argv, timeout):
        return self.completed(argv, [self.network])

    docker_commands = {
        "volume": volume_command,
        "run": volume_command,
        "build": build_command,
        ("image", "inspect"): image_inspect_command,
        "compose": compose_command,
        "ps": ps_command,
        "inspect": inspect_command,
        ("network", "inspect"): network_inspect_command,
    }

    def create_services(self):
        ids = {
            "fess-search": "a" * 64,
            "opensearch-search": "b" * 64,
            "ollama-embedding": "c" * 64,
        }
        network = self.plan["project"] + "_search_backend"
        self.containers = []
        for name, expected in self.compose["services"].items():
            image_id = {
                "fess-search": "1",
                "opensearch-search": "2",
                "ollama-embedding": "4",
            }[name]
            mounts = [
                {
                    "Type": entry["type"],
                    "Source": self.volume.mountpoint
                    if entry["type"] == "volume"
                    else entry["source"],
                    "Destination": entry["target"],
                    "RW": not entry.get("read_only", False),
                    **(
                        {
                            "Name": self.compose["volumes"][entry["source"]][
                                "name"
                            ],
                            "Driver": "local",
                        }
                        if entry["type"] == "volume"
                        else {}
                    ),
                }
                for entry in expected["volumes"]
            ]
            mounts.extend(
                {
                    "Type": "bind",
                    "Source": self.compose["secrets"][entry["source"]]["file"],
                    "Destination": "/run/secrets/" + entry["target"],
                    "RW": False,
                }
                for entry in expected.get("secrets", [])
            )
            row = {
                "Id": ids[name],
                "Image": "sha256:" + image_id * 64,
                "Config": {
                    "User": expected["user"],
                    "Env": [
                        key + "=" + str(value)
                        for key, value in expected["environment"].items()
                    ],
                    "Labels": {
                        "com.docker.compose.service": name,
                        "com.docker.compose.project": self.plan["project"],
                        "com.docker.compose.oneoff": "False",
                    },
                    "Cmd": None,
                    "Entrypoint": None,
                    "Healthcheck": {
                        "Test": expected["healthcheck"]["test"],
                        "Retries": expected["healthcheck"]["retries"],
                        # Docker inspection values are independent literal ns;
                        # reusing the parser here previously hid serialization
                        # gaps.
                        "Interval": 20_000_000_000,
                        "Timeout": 10_000_000_000
                        if name == "ollama-embedding"
                        else 5_000_000_000,
                        "StartPeriod": {
                            "fess-search": 120_000_000_000,
                            "opensearch-search": 90_000_000_000,
                            "ollama-embedding": 30_000_000_000,
                        }[name],
                        "StartInterval": 0,
                    },
                },
                "HostConfig": {
                    "Mounts": [
                        {
                            "Type": "volume",
                            "Source": self.compose["volumes"][entry["source"]][
                                "name"
                            ],
                            "Target": entry["target"],
                            "VolumeOptions": {"NoCopy": True},
                        }
                        for entry in expected["volumes"]
                        if entry["type"] == "volume"
                    ],
                    "Runtime": "runc",
                    "ReadonlyRootfs": True,
                    "CapDrop": ["ALL"],
                    "SecurityOpt": ["no-new-privileges:true"],
                    "Init": True,
                    "NanoCpus": int(expected["cpus"] * 10**9),
                    "Memory": int(expected["mem_limit"]),
                    "MemorySwap": int(expected["memswap_limit"]),
                    "PidsLimit": expected["pids_limit"],
                    "RestartPolicy": {"Name": expected["restart"]},
                    "LogConfig": {
                        "Type": expected["logging"]["driver"],
                        "Config": expected["logging"]["options"],
                    },
                    "Tmpfs": {
                        entry.split(":", 1)[0]: entry.split(":", 1)[1]
                        for entry in expected["tmpfs"]
                    },
                    "Ulimits": [
                        {
                            "Name": key,
                            "Soft": entry["soft"],
                            "Hard": entry["hard"],
                        }
                        for key, entry in expected.get("ulimits", {}).items()
                    ],
                    "NetworkMode": (
                        "container:" + ids["opensearch-search"]
                        if name == "ollama-embedding"
                        else network
                    ),
                },
                "Mounts": mounts,
                "State": {"Running": True, "Health": {"Status": "healthy"}},
                "NetworkSettings": {
                    "Networks": {}
                    if name == "ollama-embedding"
                    else {network: {}}
                },
            }
            self.containers.append(row)
        self.network = {
            "Id": "e" * 64,
            "Name": network,
            "Internal": True,
            "Attachable": False,
            "Containers": {ids["opensearch-search"]: {}},
            "Labels": {"com.docker.compose.project": self.plan["project"]},
        }

    def prebuilt_receipt(self):
        images = {}
        for name, number in (("opensearch-search", "2"),):
            sources = {
                path: self.plan["source_sha256"][path]
                for path in execution.service_sources(name)
            }
            base = next(
                value
                for key, value in self.compose["services"][name]["build"][
                    "args"
                ].items()
                if key.endswith("BASE_IMAGE")
            )
            labels = {
                "org.opencontainers.image.revision": REVISION,
                runtime.LABEL_PREFIX + "project": self.plan["project"],
                runtime.LABEL_PREFIX + "revision": REVISION,
                runtime.LABEL_PREFIX + "service": name,
                runtime.LABEL_PREFIX
                + "source-sha256": execution.digest_record(sources),
                runtime.LABEL_PREFIX + "base": base,
            }
            image_id = "sha256:" + number * 64
            reference = self.plan["project"] + "-" + name + ":1"
            self.images[reference] = self.images[image_id] = {
                "Id": image_id,
                "Config": {"Labels": labels, "Cmd": None, "Entrypoint": None},
            }
            images[name] = {
                "image_id": image_id,
                "reference": reference,
                "labels": copy.deepcopy(labels),
                "sources": sources,
            }
        reference = self.compose["services"]["ollama-embedding"]["image"]
        images["ollama-embedding"] = {
            "image_id": self.images[reference]["Id"],
            "reference": reference,
            "labels": {},
            "sources": {},
        }
        return {
            "schema_version": 1,
            "project": self.plan["project"],
            "revision": REVISION,
            "images": images,
        }

    def start(self, *, prebuilt_images=None):
        return runtime.start(
            self.fixture.config,
            self.plan,
            repo_root=ROOT,
            runner=self.runner,
            prebuilt_images=prebuilt_images,
        )

    def stage_images(self):
        return runtime.stage_images(
            self.fixture.config,
            self.plan,
            repo_root=ROOT,
            runner=self.runner,
        )

    def test_cross_commit_context_and_start_keep_origin_receipts(
        self,
    ):
        receipt = self.start()
        before = {
            path: path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        self.source_revision = "b" * 40
        context = execution.load_context(
            self.fixture.config, self.plan, repo_root=ROOT, runner=self.runner
        )
        self.assertEqual(REVISION, context["plan"]["revision"])
        self.assertEqual(self.source_revision, context["source_revision"])
        previous_calls = len(self.calls)
        self.assertEqual(receipt, self.start())
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertFalse(
            any(
                argv[0] == "docker"
                and (
                    argv[1] in {"build", "pull", "create", "start", "rm"}
                    or "up" in argv
                )
                for argv, _ in self.calls[previous_calls:]
            )
        )
        self.assertEqual(1, sum("up" in argv for argv, _ in self.calls))

    def test_cross_commit_runtime_reuse_rejects_actual_resource_and_peer_drift(
        self,
    ):
        self.start()
        self.source_revision = "b" * 40
        containers, network = (
            copy.deepcopy(self.containers),
            copy.deepcopy(self.network),
        )
        for drift in ("memory", "peer"):
            with self.subTest(drift=drift):
                self.containers, self.network = (
                    copy.deepcopy(containers),
                    copy.deepcopy(network),
                )
                if drift == "memory":
                    self.containers[0]["HostConfig"]["Memory"] += 1
                else:
                    self.network["Containers"]["f" * 64] = {
                        "IPv4Address": "172.19.0.15/16"
                    }
                with self.assertRaisesRegex(
                    runtime.RuntimeError,
                    "catalog_runtime_(resource_policy|network_peers)_changed",
                ):
                    self.start()
        self.assertEqual(1, sum("up" in argv for argv, _ in self.calls))

    def test_cross_commit_context_rejects_source_drift_during_sealed_plan_load(
        self,
    ):
        self.start()
        before = {
            path: path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        with patch.object(
            execution,
            "require_clean_revision",
            side_effect=["b" * 40, "c" * 40],
        ):
            with self.assertRaisesRegex(
                execution.RuntimeError, "source_revision_changed"
            ):
                execution.load_context(
                    self.fixture.config,
                    self.plan,
                    repo_root=ROOT,
                    runner=self.runner,
                )
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertEqual(1, sum("up" in argv for argv, _ in self.calls))

    def test_cross_commit_recipe_change_cannot_reuse_existing_runtime(self):
        self.start()
        self.source_revision = "b" * 40
        relative = "search/operations/catalog/schema.py"
        self.fixture.original_sources[(REVISION, relative)] = (
            ROOT / relative
        ).read_text() + "\n# Different catalog recipe\n"
        with self.assertRaisesRegex(commands.BackendError, "recipe changed"):
            self.start()
        self.assertEqual(1, sum("up" in argv for argv, _ in self.calls))

    def test_default_context_retains_runner_for_later_runtime_observations(
        self,
    ):
        self.start()
        runner = self.runner
        with patch.object(
            commands, "default_runner", return_value=runner
        ) as factory:
            context = execution.load_context(
                self.fixture.config, self.plan, repo_root=ROOT
            )
        factory.assert_called_once_with(ROOT)
        self.assertIs(context["runner"], runner)
        with execution.operation_lock(context):
            observed, _images = execution.require_runtime(context)
        self.assertEqual("running", observed["status"])

    def test_noncallable_context_runner_rejected_before_source_or_docker(self):
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, "catalog_runner_invalid"):
            execution.load_context(
                self.fixture.config, self.plan, repo_root=ROOT, runner=False
            )
        self.assertEqual([], self.calls)

    def test_falsey_callable_context_runner_is_never_replaced(self):
        self.start()
        owner = self

        class FalseyRunner:
            def __bool__(self):
                return False

            def __call__(self, argv, *, timeout):
                return owner.runner(argv, timeout=timeout)

        runner = FalseyRunner()
        with patch.object(
            commands, "default_runner", side_effect=AssertionError("fallback")
        ):
            context = execution.load_context(
                self.fixture.config, self.plan, repo_root=ROOT, runner=runner
            )
            with execution.operation_lock(context):
                observed, _images = execution.require_runtime(context)
        self.assertIs(context["runner"], runner)
        self.assertEqual("running", observed["status"])

    def test_start_proves_two_cpu_services_and_no_active_switch(self):
        receipt = self.start()
        self.assertEqual("running", receipt["status"])
        self.assertFalse(receipt["active_changed"])
        self.assertEqual(runtime.SERVICES, set(receipt["image_ids"]))
        self.assertFalse(
            (self.fixture.config.state_root / "active.json").exists()
        )
        for row in self.containers:
            name = row["Config"]["Labels"]["com.docker.compose.service"]
            for actual, expected in (
                ("Memory", "mem_limit"),
                ("MemorySwap", "memswap_limit"),
            ):
                self.assertIs(
                    type(self.compose["services"][name][expected]), str
                )
                self.assertIs(type(row["HostConfig"][actual]), int)
                self.assertEqual(
                    int(self.compose["services"][name][expected]),
                    row["HostConfig"][actual],
                )
        self.assertEqual(receipt, self.start())
        self.assertEqual(1, sum("up" in argv for argv, _ in self.calls))
        self.assertEqual(
            1,
            sum(
                argv[:3] == ["docker", "volume", "create"]
                for argv, _ in self.calls
            ),
        )
        initialize = next(
            index
            for index, (argv, _) in enumerate(self.calls)
            if "--cap-add" in argv
        )
        up = next(
            index for index, (argv, _) in enumerate(self.calls) if "up" in argv
        )
        self.assertLess(initialize, up)
        self.assertEqual(
            {"uid": os.geteuid(), "gid": os.getegid(), "mode": 0o700},
            self.volume.ownership,
        )
        self.assertTrue((self.root / "volume.json").is_file())

    def test_corrected_network_pool_can_start_without_recovery(self):
        with patch.dict(os.environ, {"DEPOSITARAI_NETWORK_POOL": "invalid"}):
            with self.assertRaisesRegex(ValueError, "^network_pool_invalid$"):
                self.start()
        for record in ("start-started.json", "start-failure.json"):
            self.assertFalse((self.root / record).exists())
        with patch.dict(
            os.environ, {"DEPOSITARAI_NETWORK_POOL": "10.254.0.0/24"}
        ):
            self.assertEqual("running", self.start()["status"])

    def test_completed_runtime_health_failure_only_observes_existing_services(
        self,
    ):
        self.start()
        original = copy.deepcopy(self.containers)
        before = {
            path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.root.rglob("*.json")
        }
        self.calls.clear()
        for index in range(len(self.containers)):
            for state in (
                {"Running": False},
                {"Health": {"Status": "unhealthy"}},
                {"Health": {"Status": "starting"}},
                {"Paused": True},
                {"OOMKilled": True},
            ):
                self.containers = copy.deepcopy(original)
                self.containers[index]["State"].update(state)
                with self.subTest(service=index, state=state):
                    with self.assertRaises(runtime.RuntimeError) as caught:
                        self.start()
                    self.assertEqual(
                        ("catalog_runtime_not_healthy",), caught.exception.args
                    )
                    self.assertEqual(
                        before,
                        {
                            path: (path.read_bytes(), path.stat().st_mtime_ns)
                            for path in self.root.rglob("*.json")
                        },
                    )
        self.assertFalse((self.root / "start-failure.json").exists())
        self.assertFalse(
            any(
                argv[0] == "docker"
                and (
                    argv[1]
                    in {"build", "pull", "create", "start", "restart", "rm"}
                    or "up" in argv
                )
                for argv, _ in self.calls
            )
        )

    def test_completed_catalog_runtime_does_not_seal_process_start_identity(
        self,
    ):
        def initial_processes():
            for index, row in enumerate(self.containers):
                row["State"].update(
                    Pid=100 + index, StartedAt="2026-01-01T00:00:00Z"
                )
                row["RestartCount"] = 0

        self.startup_mutation = initial_processes
        receipt = self.start()
        before = {
            path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.root.rglob("*.json")
        }
        for row in self.containers:
            row["State"].update(
                Pid=row["State"]["Pid"] + 1000,
                StartedAt="2026-01-02T00:00:00Z",
            )
            row["RestartCount"] = 1
        self.calls.clear()
        self.assertEqual(receipt, self.start())
        self.assertEqual(
            before,
            {
                path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in self.root.rglob("*.json")
            },
        )
        self.assertFalse((self.root / "start-failure.json").exists())
        self.assertFalse(
            any(
                argv[0] == "docker"
                and (
                    argv[1]
                    in {"build", "pull", "create", "start", "restart", "rm"}
                    or "up" in argv
                )
                for argv, _ in self.calls
            )
        )

    def test_completed_runtime_rejects_replaced_container_or_network_identity(
        self,
    ):
        self.start()
        original = copy.deepcopy((self.containers, self.network))
        before = {
            path: path.read_bytes() for path in self.root.rglob("*.json")
        }
        self.calls.clear()
        for identity in ("container", "network"):
            self.containers, self.network = copy.deepcopy(original)
            if identity == "container":
                fess = next(
                    row
                    for row in self.containers
                    if row["Config"]["Labels"]["com.docker.compose.service"]
                    == "opensearch-search"
                )
                previous = fess["Id"]
                fess["Id"] = "f" * 64
                self.network["Containers"][fess["Id"]] = self.network[
                    "Containers"
                ].pop(previous)
                for row in self.containers:
                    if (
                        row["HostConfig"]["NetworkMode"]
                        == "container:" + previous
                    ):
                        row["HostConfig"]["NetworkMode"] = (
                            "container:" + fess["Id"]
                        )
            else:
                self.network["Id"] = "f" * 64
            with self.subTest(identity=identity):
                with self.assertRaises(runtime.RuntimeError) as caught:
                    self.start()
                self.assertEqual(
                    ("catalog_runtime_receipt_changed",), caught.exception.args
                )
                self.assertEqual(
                    before,
                    {
                        path: path.read_bytes()
                        for path in self.root.rglob("*.json")
                    },
                )
        self.assertFalse((self.root / "start-failure.json").exists())
        self.assertFalse(
            any(
                argv[0] == "docker"
                and (
                    argv[1]
                    in {"build", "pull", "create", "start", "restart", "rm"}
                    or "up" in argv
                )
                for argv, _ in self.calls
            )
        )

    def test_existing_unowned_volume_blocks_start_without_adoption(self):
        self.volume.metadata = {"name": self.plan["project"] + "-index"}
        with self.assertRaisesRegex(ValueError, "existing_without_receipt"):
            self.start()
        self.assertFalse(self.containers)
        self.assertFalse((self.root / "volume-started.json").exists())
        self.assertFalse(
            any(
                argv[:3] == ["docker", "volume", "create"]
                or argv[:2] == ["docker", "run"]
                or "up" in argv
                for argv, _ in self.calls
            )
        )

    def test_failed_volume_initialization_quarantines_start_without_retry(
        self,
    ):
        self.volume.fail_initialize = True
        with self.assertRaises(commands.BackendError):
            self.start()
        self.assertTrue((self.root / "volume-started.json").exists())
        self.assertTrue((self.root / "start-failure.json").exists())
        self.assertFalse((self.root / "volume.json").exists())
        self.assertFalse(any("up" in argv for argv, _ in self.calls))
        self.calls.clear()
        self.volume.calls.clear()
        with self.assertRaisesRegex(ValueError, "quarantined"):
            self.start()
        self.assertFalse(self.volume.calls)
        self.assertFalse(self.containers)

    def test_start_rejects_volume_metadata_drift_before_runtime_completion(
        self,
    ):
        self.startup_mutation = lambda: self.volume.metadata.update(
            created_at="changed-after-compose-up"
        )
        with self.assertRaisesRegex(ValueError, "volume_receipt_changed"):
            self.start()
        self.assertTrue(self.containers)
        self.assertTrue((self.root / "volume.json").exists())
        self.assertFalse((self.root / "runtime.json").exists())
        self.assertTrue((self.root / "start-failure.json").exists())

    def test_start_rejects_bind_replacement_of_the_sealed_index_volume(self):
        def bind_replacement():
            for row in self.containers:
                for mount in row["Mounts"]:
                    if mount["Destination"] == "/usr/share/opensearch/data":
                        mount["Type"] = "bind"

        self.startup_mutation = bind_replacement
        with self.assertRaisesRegex(ValueError, "volume_binding_changed"):
            self.start()
        self.assertFalse((self.root / "runtime.json").exists())
        self.assertTrue((self.root / "start-failure.json").exists())

    def test_prebuilt_start_and_reuse_never_build_or_pull(self):
        prebuilt = self.prebuilt_receipt()
        original = copy.deepcopy(prebuilt)
        receipt = self.start(prebuilt_images=prebuilt)
        self.assertEqual("running", receipt["status"])
        self.assertFalse(receipt["active_changed"])
        self.assertEqual(
            prebuilt, json.loads((self.root / "images.json").read_text())
        )
        self.assertEqual(receipt, self.start(prebuilt_images=prebuilt))
        self.assertEqual(receipt, self.start())
        self.assertEqual(original, prebuilt)
        docker_calls = [argv for argv, _ in self.calls if argv[0] == "docker"]
        self.assertFalse(
            any(argv[1] in {"build", "pull", "tag"} for argv in docker_calls)
        )
        self.assertEqual(1, sum("up" in argv for argv in docker_calls))
        self.assertFalse(any(self.root.glob("build-*")))
        self.assertFalse(any(self.root.glob("image-*.iid")))

    def test_image_stage_builds_and_reverifies_without_starting_or_switching(
        self,
    ):
        result = self.stage_images()
        self.assertEqual("images_staged", result["status"])
        self.assertIs(result["services_started"], False)
        self.assertIs(result["active_changed"], False)
        self.assertEqual(runtime.SERVICES, set(result["images"]))
        self.assertEqual(
            result,
            json.loads((self.root / "image-stage-complete.json").read_text()),
        )
        for name in (
            "image-stage-started.json",
            "image-stage-complete.json",
            "images.json",
        ):
            self.assertEqual(0o600, (self.root / name).stat().st_mode & 0o777)
        self.assertEqual(
            1, sum(argv[:2] == ["docker", "build"] for argv, _ in self.calls)
        )
        self.assertFalse(
            any(
                argv[1] in {"compose", "create", "start", "rm"}
                for argv, _ in self.calls
                if argv[0] == "docker"
            )
        )
        self.assertEqual([], self.containers)
        self.assertFalse((self.root / "runtime.json").exists())
        self.assertFalse(
            (self.fixture.config.state_root / "active.json").exists()
        )

        self.calls.clear()
        self.assertEqual(result, self.stage_images())
        self.assertFalse(
            any(
                argv[1]
                in {"build", "pull", "tag", "compose", "create", "start"}
                for argv, _ in self.calls
                if argv[0] == "docker"
            )
        )

    def test_image_stage_retains_default_runner_and_start_uses_staged_images(
        self,
    ):
        with patch.object(
            commands, "default_runner", return_value=self.runner
        ) as factory:
            staged = runtime.stage_images(
                self.fixture.config, self.plan, repo_root=ROOT
            )
        factory.assert_called_once_with(ROOT)
        explicit = json.loads((self.root / "images.json").read_text())
        self.calls.clear()
        started = self.start()
        self.assertEqual("running", started["status"])
        self.assertEqual(started, self.start(prebuilt_images=explicit))
        self.assertEqual(staged, self.stage_images())
        self.assertFalse(
            any(
                argv[1] in {"build", "pull", "tag"}
                for argv, _ in self.calls
                if argv[0] == "docker"
            )
        )
        self.assertEqual(1, sum("up" in argv for argv, _ in self.calls))
        # services_started=False records the stage operation, even after start.
        self.assertIs(staged["services_started"], False)

    def test_image_stage_rejects_unknown_build_evidence_before_intent(self):
        for name in (
            "images.json",
            "build-opensearch-search",
            "image-opensearch-search.iid",
        ):
            path = self.root / name
            path.write_text("unreviewed evidence\n")
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(ValueError, "fresh_prepared_slot"),
            ):
                self.stage_images()
            self.assertFalse((self.root / "image-stage-started.json").exists())
            path.unlink()
        self.start()
        with self.assertRaisesRegex(ValueError, "fresh_prepared_slot"):
            self.stage_images()
        self.assertFalse((self.root / "image-stage-started.json").exists())

    def test_image_stage_does_not_adopt_orphan_service_containers(self):
        self.containers = [{"Id": "a" * 64}]
        with self.assertRaisesRegex(ValueError, "fresh_prepared_slot"):
            self.stage_images()
        self.assertFalse((self.root / "image-stage-started.json").exists())

    def test_image_stage_receipt_mutations_are_rejected_without_rebuilding(
        self,
    ):
        result = self.stage_images()
        for mutation in (
            lambda value: value.update(schema_version=True),
            lambda value: value.update(services_started=0),
            lambda value: value.update(active_changed=0),
            lambda value: value.update(revision="9" * 40),
            lambda value: value.update(extra=True),
            lambda value: value["images"]["opensearch-search"].update(
                image_id="sha256:" + "9" * 64
            ),
        ):
            changed = copy.deepcopy(result)
            mutation(changed)
            execution.write_record(
                self.root, "image-stage-complete.json", changed, replace=True
            )
            with (
                self.subTest(mutation=mutation),
                self.assertRaisesRegex(ValueError, "stage_receipt_changed"),
            ):
                self.stage_images()
        execution.write_record(
            self.root, "image-stage-complete.json", result, replace=True
        )
        started = json.loads(
            (self.root / "image-stage-started.json").read_text()
        )
        started["schema_version"] = True
        execution.write_record(
            self.root, "image-stage-started.json", started, replace=True
        )
        with self.assertRaisesRegex(ValueError, "stage_receipt_changed"):
            self.start()
        self.assertFalse((self.root / "start-started.json").exists())
        self.assertEqual(
            1, sum(argv[:2] == ["docker", "build"] for argv, _ in self.calls)
        )

    def test_invalid_prebuilt_source_or_shape_is_rejected_before_intent(self):
        valid = self.prebuilt_receipt()
        mutations = (
            lambda value: value.update(revision="9" * 40),
            lambda value: value.update(project="different-project"),
            lambda value: value.update(schema_version=True),
            lambda value: value.update(extra=True),
            lambda value: value["images"].pop("opensearch-search"),
            lambda value: value["images"]["opensearch-search"].update(
                image_id="mutable:tag"
            ),
            lambda value: value["images"]["opensearch-search"][
                "sources"
            ].update(
                {
                    next(
                        iter(value["images"]["opensearch-search"]["sources"])
                    ): "0" * 64
                }
            ),
        )
        for mutation in mutations:
            supplied = copy.deepcopy(valid)
            mutation(supplied)
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(ValueError),
            ):
                self.start(prebuilt_images=supplied)
            self.assertFalse((self.root / "start-started.json").exists())
            self.assertFalse((self.root / "start-failure.json").exists())
            self.assertFalse((self.root / "images.json").exists())
        self.assertFalse(any("up" in argv for argv, _ in self.calls))

    def test_prebuilt_missing_image_has_no_build_or_pull_fallback(self):
        prebuilt = self.prebuilt_receipt()
        reference = prebuilt["images"]["opensearch-search"]["reference"]
        del self.images[reference]
        with self.assertRaisesRegex(commands.BackendError, "command failed"):
            self.start(prebuilt_images=prebuilt)
        self.assertFalse((self.root / "start-started.json").exists())
        self.assertFalse((self.root / "start-failure.json").exists())
        self.assertFalse(
            any(
                argv[1] in {"build", "pull", "tag"} or "up" in argv
                for argv, _ in self.calls
                if argv[0] == "docker"
            )
        )

    def test_prebuilt_actual_source_labels_and_registry_digest_are_required(
        self,
    ):
        prebuilt = self.prebuilt_receipt()
        fess = self.images[prebuilt["images"]["opensearch-search"]["image_id"]]
        labels = copy.deepcopy(fess["Config"]["Labels"])
        for key in (
            runtime.LABEL_PREFIX + "revision",
            runtime.LABEL_PREFIX + "project",
        ):
            with self.subTest(label=key):
                fess["Config"]["Labels"] = {**labels, key: "wrong"}
                with self.assertRaisesRegex(
                    ValueError, "source_labels_changed"
                ):
                    self.start(prebuilt_images=prebuilt)
                self.assertFalse((self.root / "start-started.json").exists())
        fess["Config"]["Labels"] = labels
        ollama = self.images[
            prebuilt["images"]["ollama-embedding"]["image_id"]
        ]
        ollama["RepoDigests"] = ["ollama/ollama@sha256:" + "0" * 64]
        with self.assertRaisesRegex(
            ValueError, "ollama_registry_digest_changed"
        ):
            self.start(prebuilt_images=prebuilt)
        self.assertFalse((self.root / "start-started.json").exists())

    def test_prebuilt_image_change_at_startup_is_quarantined(self):
        prebuilt = self.prebuilt_receipt()
        reference = prebuilt["images"]["opensearch-search"]["reference"]
        self.startup_mutation = lambda: self.images[reference].update(
            Id="sha256:" + "9" * 64
        )
        with self.assertRaisesRegex(ValueError, "identity_changed"):
            self.start(prebuilt_images=prebuilt)
        self.assertTrue((self.root / "start-started.json").exists())
        self.assertTrue((self.root / "start-failure.json").exists())
        self.assertFalse((self.root / "runtime.json").exists())
        self.assertEqual(2, len(self.containers))

    def test_prebuilt_cannot_replace_or_bypass_existing_runtime_choice(self):
        prebuilt = self.prebuilt_receipt()
        self.start(prebuilt_images=prebuilt)
        changed = copy.deepcopy(prebuilt)
        new_id = "sha256:" + "9" * 64
        original = changed["images"]["opensearch-search"]["image_id"]
        reference = changed["images"]["opensearch-search"]["reference"]
        changed["images"]["opensearch-search"]["image_id"] = new_id
        self.images[new_id] = {**self.images[original], "Id": new_id}
        self.images[reference] = self.images[new_id]
        observations = 0

        def restore_original_tag(image):
            nonlocal observations
            if image["Id"] == new_id:
                observations += 1
                if observations == 2:
                    # The supplied image proves locally valid, then another
                    # actor restores the sealed runtime's tag before reuse.
                    self.images[reference] = self.images[original]

        self.image_metadata_mutation = restore_original_tag
        with self.assertRaisesRegex(
            ValueError, "prebuilt_images_differ_from_runtime"
        ):
            self.start(prebuilt_images=changed)
        self.assertEqual(1, sum("up" in argv for argv, _ in self.calls))
        self.assertFalse((self.root / "start-failure.json").exists())
        self.assertEqual(original, self.images[reference]["Id"])

    def test_prebuilt_manifest_mutation_does_not_change_validated_selection(
        self,
    ):
        prebuilt = self.prebuilt_receipt()
        original = copy.deepcopy(prebuilt)

        def mutate_caller_manifest(image):
            prebuilt["images"]["opensearch-search"]["image_id"] = (
                "sha256:" + "9" * 64
            )

        self.image_metadata_mutation = mutate_caller_manifest
        receipt = self.start(prebuilt_images=prebuilt)
        self.assertEqual(
            original, json.loads((self.root / "images.json").read_text())
        )
        self.assertEqual(
            original["images"]["opensearch-search"]["image_id"],
            receipt["image_ids"]["opensearch-search"],
        )

    def test_memory_malformed_or_changed_values_are_rejected_for_every_service(
        self,
    ):
        self.start()
        images = json.loads((self.root / "images.json").read_text())["images"]
        for index, original in enumerate(self.containers):
            name = original["Config"]["Labels"]["com.docker.compose.service"]
            for actual, expected in (
                ("Memory", "mem_limit"),
                ("MemorySwap", "memswap_limit"),
            ):
                rows = copy.deepcopy(self.containers)
                rows[index]["HostConfig"][actual] += 1
                with (
                    self.subTest(service=name, field=actual, changed=True),
                    self.assertRaisesRegex(
                        runtime.RuntimeError, "resource_policy_changed"
                    ),
                ):
                    validate_runtime(
                        self.plan, self.compose, images, rows, self.network
                    )
                for value in (
                    True,
                    float(original["HostConfig"][actual]),
                    "8589934592 ",
                    None,
                ):
                    for side in ("actual", "expected", "both"):
                        rows, compose = (
                            copy.deepcopy(self.containers),
                            copy.deepcopy(self.compose),
                        )
                        if side != "expected":
                            rows[index]["HostConfig"][actual] = value
                        if side != "actual":
                            compose["services"][name][expected] = value
                        with (
                            self.subTest(
                                service=name,
                                field=actual,
                                side=side,
                                value=value,
                            ),
                            self.assertRaisesRegex(
                                runtime.RuntimeError, "memory_bytes_invalid"
                            ),
                        ):
                            validate_runtime(
                                self.plan, compose, images, rows, self.network
                            )

    def test_shared_core_proof_makes_no_network_peer_or_runtime_receipt_claim(
        self,
    ):
        self.create_services()
        images = {
            row["Config"]["Labels"]["com.docker.compose.service"]: {
                "image_id": row["Image"]
            }
            for row in self.containers
        }
        before = copy.deepcopy(
            (self.plan, self.compose, images, self.containers)
        )
        result = validate_core_containers(
            self.plan, self.compose, images, self.containers
        )
        self.assertEqual(
            {
                "opensearch-search": "b" * 64,
                "ollama-embedding": "c" * 64,
            },
            result,
        )
        self.assertEqual(
            before, (self.plan, self.compose, images, self.containers)
        )
        self.assertNotIn("network_id", result)
        self.assertNotIn("status", result)

    def test_shared_core_proof_still_requires_every_and_only_three_roles(self):
        self.create_services()
        images = {
            row["Config"]["Labels"]["com.docker.compose.service"]: {
                "image_id": row["Image"]
            }
            for row in self.containers
        }
        for rows in (
            self.containers[:-1],
            self.containers + [self.containers[0]],
        ):
            with self.subTest(count=len(rows)):
                with self.assertRaisesRegex(
                    runtime.RuntimeError, "runtime_service_inventory_changed"
                ):
                    validate_core_containers(
                        self.plan, self.compose, images, rows
                    )
        rows = copy.deepcopy(self.containers)
        rows[0]["Config"]["Labels"]["com.docker.compose.service"] = (
            "conversation-api"
        )
        with self.assertRaisesRegex(runtime.RuntimeError, "identity_changed"):
            validate_core_containers(self.plan, self.compose, images, rows)

    def test_named_index_core_proof_uses_actual_volume_name_driver_and_nocopy(
        self,
    ):
        self.create_services()
        compose = self.compose
        rows = copy.deepcopy(self.containers)
        row = next(
            value
            for value in rows
            if value["Config"]["Labels"]["com.docker.compose.service"]
            == "opensearch-search"
        )
        mount = next(
            value
            for value in row["Mounts"]
            if value["Destination"] == "/usr/share/opensearch/data"
        )
        volume_name = self.plan["project"] + "-index"
        mount.update(
            Type="volume",
            Name=volume_name,
            Driver="local",
            Source="/docker/volumes/opaque/_data",
        )
        row["HostConfig"]["Mounts"] = [
            {
                "Type": "volume",
                "Source": volume_name,
                "Target": "/usr/share/opensearch/data",
                "VolumeOptions": {"NoCopy": True},
            }
        ]
        images = {
            value["Config"]["Labels"]["com.docker.compose.service"]: {
                "image_id": value["Image"]
            }
            for value in rows
        }
        self.assertEqual(
            set(runtime.SERVICES),
            set(validate_core_containers(self.plan, compose, images, rows)),
        )
        for field, value in (
            ("Name", volume_name + "-other"),
            ("Driver", "nfs"),
            ("RW", False),
            ("Source", "relative"),
        ):
            with self.subTest(field=field):
                old = mount[field]
                mount[field] = value
                with self.assertRaises(runtime.RuntimeError):
                    validate_core_containers(self.plan, compose, images, rows)
                mount[field] = old
        host_mount = row["HostConfig"]["Mounts"][0]
        for field, value in (
            ("VolumeOptions", {}),
            ("VolumeOptions", {"NoCopy": 1}),
            ("VolumeOptions", {"NoCopy": True, "Subpath": "other"}),
            ("ReadOnly", True),
            ("Source", volume_name + "-other"),
        ):
            with self.subTest(host_field=field, value=value):
                old = dict(host_mount)
                host_mount[field] = value
                with self.assertRaises(runtime.RuntimeError):
                    validate_core_containers(self.plan, compose, images, rows)
                host_mount.clear()
                host_mount.update(old)

    def test_baseline_cannot_hide_extra_peers_via_shared_core_proof(self):
        self.create_services()
        images = {
            row["Config"]["Labels"]["com.docker.compose.service"]: {
                "image_id": row["Image"]
            }
            for row in self.containers
        }
        expected = validate_runtime(
            self.plan, self.compose, images, self.containers, self.network
        )
        self.network["Containers"]["f" * 64] = {}
        self.assertEqual(
            expected["container_ids"],
            validate_core_containers(
                self.plan, self.compose, images, self.containers
            ),
        )
        with self.assertRaisesRegex(
            runtime.RuntimeError, "network_peers_changed"
        ):
            validate_runtime(
                self.plan, self.compose, images, self.containers, self.network
            )

    def test_changed_healthcheck_duration_is_rejected_for_every_service(self):
        self.start()
        images = json.loads((self.root / "images.json").read_text())["images"]
        for index, original in enumerate(self.containers):
            name = original["Config"]["Labels"]["com.docker.compose.service"]
            for field in (
                "Interval",
                "Timeout",
                "StartPeriod",
                "StartInterval",
            ):
                rows = copy.deepcopy(self.containers)
                rows[index]["Config"]["Healthcheck"][field] += 1
                with (
                    self.subTest(service=name, field=field),
                    self.assertRaisesRegex(
                        runtime.RuntimeError, "healthcheck_changed"
                    ),
                ):
                    validate_runtime(
                        self.plan, self.compose, images, rows, self.network
                    )

    def test_changed_resource_or_port_rejects_existing_runtime(self):
        self.start()
        original = copy.deepcopy(self.containers)
        mutations = (
            lambda row: row["HostConfig"].update(Memory=1),
            lambda row: row["HostConfig"].update(
                DeviceRequests=[{"Driver": "nvidia"}]
            ),
            lambda row: row["HostConfig"].update(
                PortBindings={"8080/tcp": [{"HostPort": "8080"}]}
            ),
            lambda row: row["Config"].update(Cmd=["sh"]),
            lambda row: row["Mounts"][0].update(RW=True),
        )
        for mutation in mutations:
            self.containers = copy.deepcopy(original)
            mutation(self.containers[0])
            with (
                self.subTest(mutation=mutation),
                self.assertRaises(runtime.RuntimeError),
            ):
                self.start()

    def test_start_failure_is_quarantined_without_deleting_containers(self):
        self.startup_mutation = lambda: self.network.update(Internal=False)
        with self.assertRaises(runtime.RuntimeError):
            self.start()
        failure = json.loads((self.root / "start-failure.json").read_text())
        self.assertEqual("quarantined", failure["status"])
        self.assertEqual(2, len(self.containers))
        with self.assertRaisesRegex(runtime.RuntimeError, "quarantined"):
            self.start()
        self.assertFalse(
            any(
                "down" in argv or argv[1] == "rm"
                for argv, _ in self.calls
                if argv[0] == "docker"
            )
        )

    def test_retagged_image_rejected_on_every_start(self):
        self.start()
        reference = self.plan["project"] + "-opensearch-search:1"
        self.images[reference] = {
            **self.images[reference],
            "Id": "sha256:" + "5" * 64,
        }
        with self.assertRaisesRegex(runtime.RuntimeError, "identity_changed"):
            self.start()

    def test_image_receipt_cannot_drop_a_required_source(self):
        self.start()
        path = self.root / "images.json"
        value = json.loads(path.read_text())
        value["images"]["opensearch-search"]["sources"] = {}
        path.write_text(json.dumps(value))
        with self.assertRaises(runtime.RuntimeError):
            self.start()

    def test_namespace_peer_sharing_and_nonrunc_are_rejected_for_every_service(
        self,
    ):
        self.start()
        original = copy.deepcopy(self.containers)
        for index in range(len(self.containers)):
            for field in ("PidMode", "IpcMode", "UTSMode", "UsernsMode"):
                for value in ("host", "container:" + "f" * 64):
                    self.containers = copy.deepcopy(original)
                    self.containers[index]["HostConfig"][field] = value
                    with (
                        self.subTest(service=index, field=field, value=value),
                        self.assertRaisesRegex(
                            runtime.RuntimeError, "resource_policy_changed"
                        ),
                    ):
                        self.start()
            self.containers = copy.deepcopy(original)
            self.containers[index]["HostConfig"]["Runtime"] = "nvidia"
            with (
                self.subTest(service=index),
                self.assertRaisesRegex(
                    runtime.RuntimeError, "resource_policy_changed"
                ),
            ):
                self.start()

    def test_wrong_canonical_registry_digest_cannot_start_services(self):
        reference = self.compose["services"]["ollama-embedding"]["image"]
        self.images[reference]["RepoDigests"] = [
            "ollama/ollama@sha256:" + "0" * 64
        ]
        with self.assertRaisesRegex(
            runtime.RuntimeError, "registry_digest_changed"
        ):
            self.start()
        self.assertFalse(self.containers)

    def test_secret_changed_during_build_prevents_compose_up(self):
        secret = (
            Path(self.plan["data_root"]) / "secrets/opensearch_admin_password"
        )
        self.after_build_mutation = lambda: secret.write_text("f" * 64 + "\n")
        with self.assertRaisesRegex(
            runtime.RuntimeError, "security_material_changed"
        ):
            self.start()
        self.assertFalse(any("up" in argv for argv, _ in self.calls))
        self.assertFalse((self.root / "runtime.json").exists())

    def test_runtime_receipt_bool_schema_or_image_proof_change_is_rejected(
        self,
    ):
        self.start()
        path = self.root / "runtime.json"
        original = json.loads(path.read_text())
        for mutation in (
            lambda value: value.update(schema_version=True),
            lambda value: value.update(images_sha256="0" * 64),
            lambda value: value.update(active_changed=True),
        ):
            altered = copy.deepcopy(original)
            mutation(altered)
            path.write_text(json.dumps(altered))
            with (
                self.subTest(mutation=mutation),
                self.assertRaisesRegex(
                    runtime.RuntimeError, "receipt_changed"
                ),
            ):
                self.start()


class CatalogVolumeStartTests(unittest.TestCase):
    def test_start_index_and_reuse_with_the_exact_embedding_volume(self):
        catalog = CatalogRuntimeTests()
        self.addCleanup(catalog.doCleanups)
        digests = ModelDigests(*(["0" * 64] * 3))
        observed = embedding_inspect(model_volume_name(digests))
        with patch.object(
            model_volume, "admit", return_value={"status": "verified"}
        ):
            catalog.setUp(model_digests=digests)
            catalog.startup_mutation = (
                lambda: catalog.set_observed_embedding_mount(observed)
            )
            receipt = catalog.start_index()
            self.assertEqual(receipt["status"], "running")
            self.assertEqual(catalog.start_index(), receipt)
            self.assertEqual(sum("up" in argv for argv, _ in catalog.calls), 1)
            observed["Mounts"][0]["RW"] = True
            with self.assertRaisesRegex(
                ValueError, "catalog_runtime_volume_binding_changed"
            ):
                catalog.start_index()


class CatalogCoreProfileTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CatalogRuntimeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.create_services()
        images = {
            row["Config"]["Labels"]["com.docker.compose.service"]: {
                "image_id": row["Image"]
            }
            for row in self.fixture.containers
        }
        self.values = (
            self.fixture.plan,
            self.fixture.compose,
            images,
            self.fixture.containers,
        )

    def test_catalog_predecessor_runtime_matches_sealed_logging(self):
        for driver, options in (
            ("json-file", {"max-size": "10m", "max-file": "5"}),
            ("journald", {"tag": "{{.Name}}"}),
        ):
            plan, compose, images, rows = copy.deepcopy(self.values)
            for row in rows:
                role = row["Config"]["Labels"]["com.docker.compose.service"]
                compose["services"][role]["logging"] = {
                    "driver": driver,
                    "options": options,
                }
                row["HostConfig"]["LogConfig"] = {
                    "Type": driver,
                    "Config": options,
                }
            self.assertEqual(
                len(validate_core_containers(plan, compose, images, rows)), 2
            )
            rows[0]["HostConfig"]["PidsLimit"] += 1
            with self.assertRaisesRegex(
                runtime.RuntimeError, "resource_policy_changed"
            ):
                validate_core_containers(plan, compose, images, rows)

    def test_role_order_and_inherited_environment_are_preserved(self):
        rows = self.values[3]
        for row in rows:
            row["Config"]["Env"].append("INHERITED_FIXTURE=yes")
        before = copy.deepcopy(self.values)
        for indices in ((0, 1), (1, 0)):
            ordered = [rows[index] for index in indices]
            result = validate_core_containers(*self.values[:3], ordered)
            self.assertEqual(
                {
                    "opensearch-search": "b" * 64,
                    "ollama-embedding": "c" * 64,
                },
                result,
            )
            self.assertEqual(
                [
                    row["Config"]["Labels"]["com.docker.compose.service"]
                    for row in ordered
                ],
                list(result),
            )
            self.assertEqual(before, self.values)

    def test_first_failure_keeps_profile_and_cross_row_order(self):
        named = next(
            index
            for index, row in enumerate(self.values[3])
            if row["Config"]["Labels"]["com.docker.compose.service"]
            == "opensearch-search"
        )

        def memory(rows):
            rows[0]["HostConfig"].update(Memory=True)

        def unhealthy(rows):
            rows[0]["State"]["Health"].update(Status="unhealthy")

        def port(rows):
            rows[0]["HostConfig"].update(PortBindings={"1/tcp": [{}]})

        def duplicate(rows):
            rows[0]["Config"]["Env"].append(rows[0]["Config"]["Env"][0])

        def mount(rows):
            rows[named]["Mounts"][0].update(Destination="/unexpected")

        def driver(rows):
            next(
                value
                for value in rows[named]["Mounts"]
                if value["Type"] == "volume"
            ).update(Driver="nfs")

        cases = (
            (
                lambda rows: rows[0]["Config"]["Labels"].update(
                    {"com.docker.compose.project": "other"}
                ),
                memory,
                "catalog_runtime_identity_changed",
            ),
            (memory, unhealthy, "catalog_runtime_memory_bytes_invalid"),
            (unhealthy, port, "catalog_runtime_not_healthy"),
            (port, duplicate, "catalog_runtime_publishes_a_port"),
            (duplicate, mount, "catalog_runtime_duplicate_environment"),
            (mount, driver, "catalog_runtime_mounts_changed"),
            (
                driver,
                lambda rows: rows[named]["HostConfig"]["Mounts"][0].update(
                    VolumeOptions={"NoCopy": False}
                ),
                "catalog_runtime_volume_driver_changed",
            ),
            (
                lambda rows: rows[0]["HostConfig"].update(NetworkMode="other"),
                lambda rows: rows[-1]["HostConfig"].update(Memory=1),
                "catalog_runtime_resource_policy_changed",
            ),
        )
        for first, second, expected in cases:
            values = copy.deepcopy(self.values)
            first(values[3])
            second(values[3])
            before = copy.deepcopy(values)
            with self.subTest(expected=expected):
                with self.assertRaises(runtime.RuntimeError) as caught:
                    validate_core_containers(*values)
                self.assertEqual((expected,), caught.exception.args)
                self.assertIsNone(caught.exception.__cause__)
                self.assertIsNone(caught.exception.__context__)
                self.assertEqual(before, values)

    def test_environment_keeps_native_and_duplicate_error_types(self):
        for entry, expected, args in (
            (
                "UNUSED=first",
                runtime.RuntimeError,
                ("catalog_runtime_duplicate_environment",),
            ),
            (
                "MISSING_SEPARATOR",
                ValueError,
                ("not enough values to unpack (expected 2, got 1)",),
            ),
            (7, AttributeError, ("'int' object has no attribute 'split'",)),
        ):
            values = copy.deepcopy(self.values)
            values[3][0]["Config"]["Env"].append(entry)
            if entry == "UNUSED=first":
                values[3][0]["Config"]["Env"].append("UNUSED=second")
            with self.subTest(entry=entry):
                with self.assertRaises(expected) as caught:
                    validate_core_containers(*values)
                self.assertIs(type(caught.exception), expected)
                self.assertEqual(args, caught.exception.args)
                self.assertIsNone(caught.exception.__cause__)
                self.assertIsNone(caught.exception.__context__)

    def test_duplicate_mounts_and_missing_secret_binds_are_rejected(self):
        for index, row in enumerate(self.values[3]):
            values = copy.deepcopy(self.values)
            values[3][index]["Mounts"].append(row["Mounts"][0])
            with self.subTest(index=index, duplicate=True):
                with self.assertRaisesRegex(
                    runtime.RuntimeError, "^catalog_runtime_mounts_changed$"
                ):
                    validate_core_containers(*values)
            for secret in (
                mount
                for mount in row["Mounts"]
                if mount["Destination"].startswith("/run/secrets/")
            ):
                values = copy.deepcopy(self.values)
                values[3][index]["Mounts"].remove(secret)
                with self.subTest(index=index, secret=secret["Destination"]):
                    with self.assertRaisesRegex(
                        runtime.RuntimeError,
                        "^catalog_runtime_mounts_changed$",
                    ):
                        validate_core_containers(*values)

    def test_container_and_row_shapes_keep_exact_type_checks(self):
        class Rows(list):
            pass

        class Row(dict):
            pass

        for rows in (Rows(self.values[3]), tuple(self.values[3]), []):
            with self.subTest(container_type=type(rows)):
                with self.assertRaisesRegex(
                    runtime.RuntimeError,
                    "^catalog_runtime_service_inventory_changed$",
                ):
                    validate_core_containers(*self.values[:3], rows)
        for row in (None, Row(self.values[3][0])):
            values = copy.deepcopy(self.values)
            values[3][0] = row
            with self.subTest(row_type=type(row)):
                with self.assertRaisesRegex(
                    runtime.RuntimeError, "^catalog_runtime_identity_changed$"
                ):
                    validate_core_containers(*values)


class CatalogCanonicalResourceTests(unittest.TestCase):
    def test_bundle_target_preserves_the_strict_content_addressed_basename(
        self,
    ):
        bundle_id = "a" * 64
        self.assertEqual(
            "/catalog/sha256-" + bundle_id, catalog_bundle_target(bundle_id)
        )

    def test_bundle_target_rejects_noncanonical_or_pathlike_identities(self):
        for value in (
            None,
            True,
            1,
            "",
            "a" * 63,
            "a" * 65,
            "A" * 64,
            "../" + "a" * 64,
            "a" * 64 + "\n",
            "a" * 64 + "/file",
        ):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    runtime.RuntimeError, "bundle_id_invalid"
                ),
            ):
                catalog_bundle_target(value)

    def test_memory_bytes_accepts_positive_canonical_int_or_decimal_strings(
        self,
    ):
        for number in (1, 8589934592, 2**63 - 1):
            for value in (number, str(number)):
                with self.subTest(value=value):
                    result = _memory_bytes(value)
                    self.assertIs(type(result), int)
                    self.assertEqual(number, result)

    def test_memory_bytes_rejects_noncanonical_malformed_and_out_of_bounds(
        self,
    ):
        for value in (
            0,
            -1,
            True,
            False,
            1.0,
            float("inf"),
            float("nan"),
            None,
            "",
            "0",
            "01",
            "00",
            "-1",
            "+1",
            "1.0",
            "1e9",
            "8g",
            "8GiB",
            " 1",
            "1 ",
            "1\n",
            "\t1",
            "1_000",
            "١",
            "９",
            2**63,
            str(2**63),
            "9" * 1000,
            [],
            {},
        ):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    runtime.RuntimeError, "memory_bytes_invalid"
                ),
            ):
                _memory_bytes(value)

    def test_duration_accepts_ordered_compounds_and_bounded_nanoseconds(self):
        for value, expected in (
            ("0s", 0),
            ("1ns", 1),
            ("1us", 1000),
            ("1ms", 10**6),
            ("20s", 20 * 10**9),
            ("2m0s", 120 * 10**9),
            ("1m30s", 90 * 10**9),
            ("1h2m3s4ms5us6ns", 3723004005006),
            ("9223372036854775807ns", 2**63 - 1),
            ("9223372036s854775807ns", 2**63 - 1),
        ):
            with self.subTest(value=value):
                self.assertEqual(expected, _duration(value))

    def test_duration_rejects_malformed_repeated_reordered_and_overflow(self):
        for value in (
            None,
            1,
            True,
            1.0,
            "",
            "1",
            " 1s",
            "1s ",
            "1s\n",
            "-1s",
            "+1s",
            "1.5s",
            "NaNs",
            "infs",
            "01s",
            "1m00s",
            "1e9ns",
            "1s1s",
            "1s1m",
            "1ms1s",
            "1us1ms",
            "1ns1us",
            "١s",
            "1µs",
            "9223372036854775808ns",
            "9223372036s854775808ns",
            "9999999999999999999h",
            "9" * 1000 + "ns",
            "0s" * 7,
        ):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(
                    runtime.RuntimeError, "healthcheck_duration_invalid"
                ),
            ):
                _duration(value)


if __name__ == "__main__":
    unittest.main()
