"""Exercise model volume admission and the CPU catalog lifecycle."""

from dataclasses import replace
import datetime
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch
import uuid

from search import vector_journal
from search.catalog import embedding
from search.catalog.admin import AdminAccess
from search.catalog.vectors import VectorBuilder
from search.operations import doctor, lifecycle
from search.operations import model_integrity, model_mount, model_volume, state
from search.operations.catalog import backend, execution, policy, query, reuse
from search.operations.config import ModelDigests, model_volume_name
from search.operations.deployment.gpu import collect, snapshot
from search.operations.deployment.release import runtime as release_runtime
from search.operations.doctor import PROBE_IMAGE
from search.operations.shared import private_io
from search.tests.catalog_fixtures import (
    FakeTransport,
    ManualClock,
    NONCE,
    PASSWORD,
)
from tests.unit.catalog.test_query import QueryClient
from tests.unit.catalog import test_runtime as catalog_fixture
from tests.unit.catalog.volume_fixtures import embedding_inspect
from tests.unit.deployment.release import test_runtime as release_fixture
from tests.unit.operations.test_model_cache import ModelFixture


class CatalogStageDockerFixture:
    def __init__(self, runtime):
        self.runtime = runtime

    def use_plan(self, plan):
        self.runtime.use_plan(plan)
        self.runtime.startup_mutation = self.observe_peers_and_mount
        self.runtime.docker_commands = {
            **self.runtime.docker_commands,
            ("start", "--attach"): self.start_attach_command,
        }

    def observe_peers_and_mount(self):
        catalog = self.runtime
        name = catalog.fixture.config.model_volume
        if name is not None:
            catalog.set_observed_embedding_mount(embedding_inspect(name))
        peers = {row["Id"]: row for row in catalog.containers}
        network = catalog.network
        for identifier, address in zip(
            sorted(network["Containers"]),
            ("172.19.0.2", "172.19.0.3"),
            strict=True,
        ):
            row = peers[identifier]
            row["NetworkSettings"]["Networks"][network["Name"]] = {
                "IPAddress": address,
                "NetworkID": network["Id"],
            }
            network["Containers"][identifier]["IPv4Address"] = address + "/16"

    def start_attach_command(self, catalog, argv, timeout):
        helper = catalog.helpers[argv[-1]]
        operation = helper["Config"]["Labels"][
            policy.LABEL_PREFIX + "admin-operation"
        ]
        if operation == "import":
            result = catalog.start_attach_command(argv, timeout)
            self.import_documents(catalog.helper_bundle_loads[-1][2])
            return result
        catalog.assertEqual("vector-pass", operation)
        report = self.vector_pass(helper)
        helper["State"] = {"Status": "exited", "Running": False, "ExitCode": 0}
        return catalog.completed(argv, private_io.canonical(report).decode())

    def import_documents(self, bundle):
        self.client = QueryClient(bundle)
        self.native = {}
        for row in self.client.projection.rows:
            source = row["_source"]
            self.native[source["url"]] = {
                name: source.pop(name) for name in reuse.NATIVE_FIELDS
            }
            source["content"] = self.native[source["url"]]["content"][0]

    def vector_pass(self, helper):
        bundle = self.client.projection.bundle
        transport = FakeTransport()
        transport.documents = {
            row["url"]: dict(row) for row in bundle.documents
        }
        clock = ManualClock()
        builder = VectorBuilder(
            bundle,
            AdminAccess(
                "http://127.0.0.1:8080",
                transport=transport,
                clock=clock,
                sleep=clock.sleep,
                utcnow=lambda: datetime.datetime(
                    2026, 9, 9, 12, tzinfo=datetime.timezone.utc
                ),
            ),
        )
        (mount,) = [
            mount
            for mount in helper["Mounts"]
            if mount["Destination"] == "/vector-journal"
        ]
        directory = Path(mount["Source"])
        started = execution.read_record(directory.parent, "started.json")
        with vector_journal.DurableVectorJournal(
            directory, query.vectors._journal_identity(started)
        ) as journal:
            report = builder.build_vector_pass(
                "admin",
                PASSWORD,
                journal=journal,
                run_id=started["run_id"],
                recipe_sha256=started["recipe_sha256"],
                nonce=NONCE,
            )
        for row in self.client.projection.rows:
            source = row["_source"]
            if (
                transport.documents[source["url"]]["content_chunk_status"]
                == "done"
            ):
                source.update(self.native[source["url"]])
        return report.as_dict()


class ModelVolumeCatalogTests(ModelFixture):
    def setUp(self):
        super().setUp()
        self.catalog = catalog_fixture.CatalogRuntimeTests()
        self.addCleanup(self.catalog.doCleanups)
        self.catalog.prepare_backend()
        self.staging = CatalogStageDockerFixture(self.catalog)
        self.config = replace(
            self.config, state_root=self.catalog.fixture.config.state_root
        )
        self.catalog.fixture.config = self.config
        self.seed_model()

    def start_patch(self, owner, name, **options):
        patcher = patch.object(owner, name, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def seed_model(self):
        root = self.config.embedding_model_root
        shutil.rmtree(root / "nested")
        (root / "empty").rmdir()
        payload = b"fixture embedding layer"
        digest = hashlib.sha256(payload).hexdigest()
        (root / "blobs").mkdir(mode=0o700)
        self.blob = Path("blobs") / ("sha256-" + digest)
        (root / self.blob).write_bytes(payload)
        (root / self.blob).chmod(0o400)
        layer = {"digest": "sha256:" + digest, "size": len(payload)}
        raw = private_io.canonical(
            {"schemaVersion": 2, "config": layer, "layers": [layer]}
        )
        manifest = (
            root
            / "manifests/registry.ollama.ai/library"
            / embedding.MODEL.replace(":", "/")
        )
        manifest.parent.mkdir(mode=0o700, parents=True)
        for parent in manifest.relative_to(root).parents:
            (root / parent).chmod(0o700)
        manifest.write_bytes(raw)
        manifest.chmod(0o400)
        self.start_patch(
            embedding, "MODEL_DIGEST", new=hashlib.sha256(raw).hexdigest()
        )

    def use_volume(self):
        report = self.copy()
        self.digests = ModelDigests(**report["model_digests"])
        self.published = self.cache / report["generation"]
        fd = private_io.open_directory(self.cache)
        try:
            model_volume._record_seal(fd, self.published, self.digests)
        finally:
            os.close(fd)
        self.config = replace(
            self.config,
            api_model_root=None,
            embedding_model_root=None,
            reranker_model_root=None,
            model_volume=model_volume_name(self.digests),
            model_digests=self.digests,
        )
        self.catalog.fixture.config = self.config
        self.start_patch(model_volume, "PUBLISHED", new=self.published)
        self.start_patch(
            model_volume, "_helper", side_effect=self.volume_worker
        )
        self.start_patch(
            model_volume, "_inspect", return_value={"CreatedAt": "fixture"}
        )

    def volume_worker(self, mounts, args, _deadline):
        self.assertEqual(
            [
                model_volume._volume(
                    self.config.model_volume, "/tmp", readonly=True
                )
            ],
            mounts,
        )
        return model_volume._worker(args)

    def runner(self, argv, *, timeout):
        if hasattr(self.catalog, "plan") or argv[0] == "git":
            return self.catalog.runner(argv, timeout=timeout)
        result = self.catalog.fixture.runner(argv, timeout=timeout)
        if argv[0] == "bash":
            root = Path(argv[3]).parents[2] / "data/ollama/models"
            if "--external-model-volume" in argv:
                root.mkdir(mode=0o700, parents=True)
            else:
                shutil.copytree(self.config.embedding_model_root, root)
        return result

    def stage(self):
        prepare = backend.prepare

        def observe_plan(*args, **kwargs):
            plan = prepare(*args, **kwargs)
            self.staging.use_plan(plan)
            return plan

        self.start_patch(
            lifecycle, "revision", return_value=catalog_fixture.REVISION
        )
        self.start_patch(backend, "prepare", side_effect=observe_plan)
        self.start_patch(
            reuse,
            "seed",
            new=partial(reuse.seed, opensearch_factory=self.client),
        )
        self.start_patch(
            query,
            "provision",
            new=partial(query.provision, opensearch_factory=self.client),
        )
        return lifecycle.stage_catalog(
            self.config,
            snapshot=self.catalog.fixture.root / "snapshot.jsonl",
            repo_root=catalog_fixture.ROOT,
            runner=self.runner,
        )

    def client(self, _peer, _ca, _admin):
        return self.staging.client

    def test_stage_catalog_and_prepare_query_with_empty_slot_model_directory(
        self,
    ):
        self.use_volume()
        result = self.stage()
        self.assertEqual("vectors-complete", result["status"])
        local_models = Path(self.catalog.plan["data_root"]) / "ollama/models"
        self.assertEqual([], list(local_models.iterdir()))
        resumed = lifecycle.build_vectors(
            self.config, repo_root=catalog_fixture.ROOT, runner=self.runner
        )
        self.assertEqual("vectors-complete", resumed["status"])
        self.assertEqual(0, resumed["passes_this_invocation"])
        report = lifecycle.prepare_query(
            self.config, repo_root=catalog_fixture.ROOT, runner=self.runner
        )
        self.assertEqual("query-ready", report["status"])
        self.assertTrue(report["permissions_verified"])
        self.assertEqual("exported", report["vector_cache"]["status"])
        self.assertEqual(result["bundle_id"], report["bundle_id"])
        self.assertTrue(
            (self.config.state_root / "query-candidate.json").is_file()
        )

    def test_build_vectors_rejects_changes_to_sealed_volume_content(self):
        self.use_volume()
        path = self.published / "embedding" / self.blob
        self.reject_volume_change(
            path,
            b"x" * path.stat().st_size,
            "product_model_cache_inventory_mismatch",
        )

    def test_build_vectors_rejects_a_different_embedding_digest(self):
        self.use_volume()
        path = self.published / model_integrity.MANIFEST
        manifest = json.loads(path.read_bytes())
        manifest["embedding"][str(self.blob)][1] = "0" * 64
        self.reject_volume_change(
            path,
            private_io.canonical(manifest),
            "product_model_digest_mismatch",
        )

    def reject_volume_change(self, path, payload, code):
        build = lifecycle._vectors_locked

        def corrupt_after_import(*args, **kwargs):
            path.chmod(0o600)
            path.write_bytes(payload)
            path.chmod(0o400)
            return build(*args, **kwargs)

        with (
            patch.object(
                lifecycle, "_vectors_locked", side_effect=corrupt_after_import
            ),
            self.assertRaisesRegex(ValueError, code),
        ):
            self.stage()
        self.assertFalse((self.catalog.root / "vector-operations").exists())

    def test_build_vectors_still_deep_verifies_the_slot_bind(self):
        with patch.object(
            doctor, "_embedding_model", wraps=doctor._embedding_model
        ) as verify:
            self.assertEqual("vectors-complete", self.stage()["status"])
        verify.assert_called_once_with(
            Path(self.catalog.plan["data_root"]) / "ollama/models", deep=True
        )


class ModelVolumeDockerTests(ModelFixture):
    def setUp(self):
        self.require_docker_idle()
        if (
            os.environ.get("GITHUB_ACTIONS") != "true"
            and os.environ.get("DEPOSITAR_TEST_MODEL_VOLUME") != "1"
        ):
            self.skipTest(
                "set DEPOSITAR_TEST_MODEL_VOLUME=1 to use CPU Docker"
            )
        super().setUp()
        self.fixture = uuid.uuid4().hex
        for role, root in self.config.model_roots().items():
            (root / "nested/model").write_text(f"{self.fixture}-{role}")
        self.digests = model_integrity.model_digests(self.config)
        self.volume = model_volume_name(self.digests)
        paths = {
            role: str(path) for role, path in self.config.model_roots().items()
        }
        key = private_io.canonical([os.geteuid(), paths])
        stage = "depositar-model-stage-" + hashlib.sha256(key).hexdigest()
        self.addCleanup(self.docker, "volume", "rm", stage, check=False)
        self.addCleanup(self.docker, "volume", "rm", self.volume, check=False)
        if self.docker(
            "image", "inspect", PROBE_IMAGE, check=False
        ).returncode:
            self._pull_image()
        call = model_volume._call

        def checked_call(args, deadline):
            self.require_docker_idle()
            result = call(args, deadline)
            if args[0] in {"create", "start"} and result.returncode:
                diagnostic = result.stderr.decode(errors="replace")
                for path in (self.root, model_volume.ROOT):
                    diagnostic = diagnostic.replace(str(path), "<fixture>")
                self.fail(f"CPU helper {args[0]} failed: {diagnostic[:512]}")
            return result

        mock = patch.object(model_volume, "_call", side_effect=checked_call)
        mock.start()
        self.addCleanup(mock.stop)

    def require_docker_idle(self):
        if (Path.home() / ".config/depositarai/site-busy").exists():
            self.skipTest("site-busy prohibits Docker commands")

    def _pull_image(self):
        if os.environ.get("GITHUB_ACTIONS") == "true":
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "scripts/ci/registry.py",
                    "pull",
                    PROBE_IMAGE,
                ],
                timeout=260,
                check=True,
            )
        else:
            self.docker("pull", PROBE_IMAGE)

    def docker(self, *args, check=True):
        self.require_docker_idle()
        result = subprocess.run(
            [*model_volume.DOCKER, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
        if check and result.returncode:
            self.fail(f"Docker {args[0]} failed: {result.stderr}")
        return result

    def _compose_service(self, mount):
        project = "modeltest-" + self.fixture[:12]
        plan = self.root / "compose.json"
        plan.write_text(
            json.dumps(
                {
                    "name": project,
                    "volumes": model_mount.compose_volumes(self.volume),
                    "services": {
                        "modeltest": {
                            "image": PROBE_IMAGE,
                            "network_mode": "none",
                            "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
                            "user": f"{os.geteuid()}:{os.getegid()}",
                            "cap_drop": ["ALL"],
                            "read_only": True,
                            "volumes": [mount],
                            "command": ["sleep", "120"],
                        }
                    },
                }
            )
        )
        compose = ("compose", "--file", str(plan))
        self.addCleanup(self.docker, *compose, "down")
        self.docker(*compose, "up", "--detach", "--pull", "never")
        return self.docker(*compose, "ps", "--quiet").stdout.strip()

    def _mutate(self, command):
        self.docker(
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--env",
            "NVIDIA_VISIBLE_DEVICES=void",
            "--cap-drop=ALL",
            "--read-only",
            "--user",
            f"{os.geteuid()}:{os.getegid()}",
            "--mount",
            f"type=volume,src={self.volume},dst=/cache,volume-nocopy",
            PROBE_IMAGE,
            "python",
            "-c",
            command,
        )

    def test_sync_publish_compose_readonly_and_verify(self):
        with state.locked_state(self.config, create=True):
            report = model_volume.sync(self.config)
        self.assertEqual(
            {
                "status": "published",
                "model_volume": self.volume,
                "model_digests": self.digests.to_dict(),
            },
            report,
        )
        self.assertEqual("reused", model_volume.sync(self.config)["status"])
        value = self.config.to_dict()
        for role in self.config.model_roots():
            del value[f"{role}_model_root"]
        value.update(
            model_volume=self.volume, model_digests=report["model_digests"]
        )
        from search.operations.config import validate_config

        target = validate_config(value)
        self.assertEqual(
            "migrated",
            state.migrate_model_state(self.config, target)["status"],
        )
        with state.locked_state(target):
            pass

        mount = model_mount.compose_mount(self.volume, "embedding", "/models")
        identifier = self._compose_service(mount)
        (row,) = json.loads(self.docker("inspect", identifier).stdout)
        policy._validate_mount_profile(
            {"volumes": model_mount.compose_volumes(self.volume)},
            "ollama-embedding",
            row,
            row["HostConfig"],
            {"volumes": [mount]},
        )
        projected = json.loads(
            self.docker(
                "inspect", "--format", collect.INSPECT_FORMAT, identifier
            ).stdout
        )
        spec, terminal = projected["HostConfig"]["VolumeMounts"]
        self.assertIsNone(terminal)
        (actual,) = projected["Mounts"]
        snapshot._check_volume_subpath(
            actual, spec, (self.volume, "/models", "cache/models/embedding")
        )
        result = self.docker(
            "exec",
            identifier,
            "python",
            "-c",
            "import errno, pathlib, sys\n"
            "target = pathlib.Path('/models/nested/model')\n"
            "assert target.read_text() == sys.argv[1]\n"
            "try:\n"
            "    target.chmod(0o600)\n"
            "except OSError as error:\n"
            "    assert error.errno == errno.EROFS\n"
            "else:\n"
            "    raise AssertionError('writable mount')\n",
            f"{self.fixture}-embedding",
        )
        self.assertEqual(0, result.returncode)
        amended = replace(
            target,
            model_digests=ModelDigests(
                "0" * 64,
                *(
                    getattr(self.digests, role)
                    for role in ("embedding", "reranker")
                ),
            ),
        )
        with self.assertRaisesRegex(
            ValueError, "product_model_volume_metadata_invalid"
        ):
            model_volume.admit(amended)

    def test_catalog_start_index_and_release_lease_use_the_published_volume(
        self,
    ):
        model_volume.sync(self.config)
        catalog = catalog_fixture.CatalogRuntimeTests()
        self.addCleanup(catalog.doCleanups)
        admit = model_volume.admit

        def admit_fixture(config, *, action="inventory", **options):
            # The disposable model bytes have no production Ollama manifest.
            if action == "embedding-pins":
                action = "inventory"
            return admit(config, action=action, **options)

        observed = None

        def start_cpu_embedding():
            nonlocal observed
            service = catalog.compose["services"]["ollama-embedding"]
            (mount,) = service["volumes"]
            identifier = self._compose_service(mount)
            (observed,) = json.loads(self.docker("inspect", identifier).stdout)
            catalog.set_observed_embedding_mount(observed)

        with patch.object(model_volume, "admit", side_effect=admit_fixture):
            catalog.setUp(model_digests=self.digests)
            catalog.startup_mutation = start_cpu_embedding
            receipt = catalog.start_index()
            self.assertEqual(receipt["status"], "running")
            self.assertEqual(catalog.start_index(), receipt)
        self.assertIsNotNone(observed)
        values = release_fixture.volume_evidence(
            self.digests,
            observed,
            catalog_slot=(catalog.fixture.config, catalog.plan, receipt),
        )
        release = release_runtime.validate_runtime(**values)
        catalog_network = values["catalog_network"]["Name"]
        self.assertEqual(
            release["network_ids"][catalog_network], receipt["network_id"]
        )
        self.assertEqual(
            set(release["container_ids"]), release_runtime.SERVICES
        )

    def test_added_and_missing_embedding_files_are_rejected(self):
        model_volume.sync(self.config)
        commands = (
            "extra.write_bytes(b'extra'); extra.chmod(0o400)",
            "extra.unlink(); (root / 'model').unlink()",
        )
        for change in commands:
            self._mutate(
                "from pathlib import Path; "
                "root = Path('/cache/cache/models/embedding/nested'); "
                "extra = root / 'extra'; root.chmod(0o700); "
                f"{change}; root.chmod(0o500)"
            )
            with self.assertRaisesRegex(
                ValueError, "product_model_cache_inventory_mismatch"
            ):
                model_volume.probe(self.volume, self.digests)

    def test_changed_data_is_rejected_and_rollback_uses_legacy_source(self):
        with state.locked_state(self.config, create=True):
            pass
        model_volume.sync(self.config)
        target = replace(
            self.config,
            api_model_root=None,
            embedding_model_root=None,
            reranker_model_root=None,
            model_volume=self.volume,
            model_digests=self.digests,
        )
        state.migrate_model_state(self.config, target)
        self._mutate(
            "from pathlib import Path; "
            "p = Path('/cache/cache/models/embedding/nested/model'); "
            "p.chmod(0o600); p.write_bytes(b'x' * p.stat().st_size); "
            "p.chmod(0o400)"
        )
        with self.assertRaisesRegex(
            ValueError, "product_model_cache_inventory_mismatch"
        ):
            model_volume.admit(target)
        with state.locked_state(target, inspect_models=False):
            pass
        self.assertEqual(
            "rolled-back", state.migrate_model_state(self.config)["status"]
        )
        with state.locked_state(self.config):
            pass
