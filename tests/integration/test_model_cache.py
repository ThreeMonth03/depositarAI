"""CPU-only model-cache CLI, state, credentials and Compose contract."""

import io
import json
import os
import time
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from unittest.mock import mock_open, patch

import pytest

from search.operations import cli, lifecycle, model_integrity, state
from search.operations import config as product_config
from search.operations.config import NativePublicEntry
from search.operations.deployment import (
    composition,
    credentials,
    inference_runtime,
    teardown,
)
from search.operations.deployment.gpu import collect, snapshot
from search.operations.deployment.release import runtime as release_runtime
from search.operations.shared import private_io
from tests.unit.deployment.gpu.fixtures import bind, container
from tests.unit.deployment.test_composition import REVISION, catalog
from tests.unit.deployment.test_teardown import INFERENCE, FakeDocker
from tests.unit.operations.test_model_cache import ModelFixture

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]


class ModelCacheIntegrationTests(ModelFixture):
    def mountinfo(self, *network_mounts):
        mounts = "1 0 8:1 / / rw - xfs /dev/root rw\n"
        for number, path in enumerate(network_mounts, start=2):
            mounts += f"{number} 1 0:{number} / {path} rw - nfs4 host:/ rw\n"
        return patch.object(
            product_config, "open", mock_open(read_data=mounts), create=True
        )

    def config_file(self, name, config):
        path = self.root / name
        path.write_text(json.dumps(config.to_dict()))
        path.chmod(0o600)
        return str(path)

    def run_cli(self, file, *arguments, status=0):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            result = cli.main(["--config", file, *arguments])
        self.assertEqual(status, result, error.getvalue())
        return json.loads((output if status == 0 else error).getvalue())

    def initialize(self):
        with (
            state.locked_state(self.config, create=True) as store,
            patch.object(
                credentials, "require_clean_revision", return_value=REVISION
            ),
        ):
            credentials.prepare_api_key(
                self.config, store, REVISION, repo_root=self.root
            )
            return credentials.read_api_key_authority(self.config, store)

    def migrate(self):
        original = self.config_file("original.json", self.config)
        report = self.run_cli(
            original, "sync-model-cache", "--destination", str(self.cache)
        )
        target = self.target(report)
        local = self.config_file("local.json", target)
        self.run_cli(original, "migrate-model-state", "--target-config", local)
        return original, target, local

    def test_cli_migration_relocation_and_rollback_preserve_credentials(self):
        authority = self.initialize()
        marker = self.config.state_root / "product.json"
        old_marker = marker.read_bytes()
        secret_root = self.config.state_root / "secrets"
        key = secret_root / credentials.KEY
        before = key.stat().st_ino, key.read_bytes()
        mounts = self.mountinfo(
            self.config.state_root, *self.config.model_roots().values()
        )
        mounts.start()
        self.addCleanup(mounts.stop)
        original, target, local = self.migrate()
        original_api = self.config.api_model_root
        offline = self.root / "offline-original"
        original_api.rename(offline)
        try:
            self.run_cli(local, "status")
            with state.locked_state(target) as store:
                self.assertEqual(
                    authority,
                    credentials.read_api_key_authority(target, store),
                )
        finally:
            offline.rename(original_api)
        # A second identical relocation needs only an edited runtime config.
        moved = self.cache / "relocated"
        target.api_model_root.parent.rename(moved)
        relocated = replace(
            target,
            api_model_root=moved / "api",
            embedding_model_root=moved / "embedding",
            reranker_model_root=moved / "reranker",
        )
        self.run_cli(self.config_file("moved.json", relocated), "status")
        # Rollback remains available when the new cache paths are unavailable.
        self.run_cli(original, "migrate-model-state", "--rollback")
        self.run_cli(original, "status")
        self.assertEqual(old_marker, marker.read_bytes())
        self.assertEqual(before, (key.stat().st_ino, key.read_bytes()))

    def test_rolled_back_status_ignores_stalled_legacy_model_reads(self):
        self.initialize()
        original = self.config_file("original.json", self.config)
        source = (self.config.api_model_root / "nested/model").stat()
        read_attempted = self.root / "legacy-model-read"
        original_read = os.read

        def stall(fd, size):
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) == (
                source.st_dev,
                source.st_ino,
            ):
                read_attempted.touch()
                time.sleep(3)
            return original_read(fd, size)

        with patch.object(os, "read", stall):
            before = self.run_cli(original, "status")
        self.migrate()
        self.run_cli(original, "migrate-model-state", "--rollback")
        with (
            patch.object(os, "read", stall),
            patch.object(model_integrity, "SOURCE_TIMEOUT_SECONDS", 0.5),
        ):
            self.assertEqual(before, self.run_cli(original, "status"))
        self.assertFalse(read_attempted.exists())

    def test_rollback_rejects_changed_original_models(self):
        self.initialize()
        original, _, local = self.migrate()
        model = self.config.embedding_model_root / "nested/model"
        model.write_bytes(b"changed original")
        rejected = self.run_cli(
            original, "migrate-model-state", "--rollback", status=1
        )
        self.assertEqual(
            "product_model_digest_mismatch", rejected["error_code"]
        )
        self.run_cli(local, "status")

    def test_model_migration_with_native_public_entry(self):
        authority = self.initialize()
        entry = NativePublicEntry(
            config_file=self.root / "entry.json",
            subnet="192.168.50.0/29",
            origin="https://public.example.test",
            edge_secret_file=self.root / "edge-key",
            tls_directory=self.root / "tls",
        )
        target = replace(self.target(self.copy()), native_public_entry=entry)
        model = target.api_model_root / "nested/model"
        data = model.read_bytes()
        model.chmod(0o600)
        model.write_bytes(b"0" * len(data))
        model.chmod(0o400)
        with self.assertRaisesRegex(
            model_integrity.ModelIntegrityError,
            "^product_model_digest_mismatch$",
        ):
            state.migrate_model_state(self.config, target)
        model.chmod(0o600)
        model.write_bytes(data)
        model.chmod(0o400)
        self.assertEqual(
            {"status": "migrated"},
            state.migrate_model_state(self.config, target),
        )
        for config in (target, replace(target, native_public_entry=None)):
            with state.locked_state(config) as store:
                self.assertEqual(
                    authority,
                    credentials.read_api_key_authority(config, store),
                )
        changed_gpus = replace(
            target.gpus, scope=target.gpus.reranker, reranker=target.gpus.scope
        )
        with (
            self.assertRaisesRegex(
                state.ProductStateError,
                "^product_state_configuration_mismatch$",
            ),
            state.locked_state(replace(target, gpus=changed_gpus)),
        ):
            self.fail("changed GPU ownership was admitted")

    def test_altered_copy_is_rejected_before_and_after_migration(self):
        self.initialize()
        original = self.config_file("original.json", self.config)
        target = self.target(self.copy())
        local = self.config_file("local.json", target)
        model = target.reranker_model_root / "nested/model"
        data = model.read_bytes()
        model.chmod(0o600)
        model.write_bytes(b"0" * len(data))
        model.chmod(0o400)
        migration = ("migrate-model-state", "--target-config", local)
        rejected = self.run_cli(original, *migration, status=1)
        self.assertEqual(
            "product_model_digest_mismatch", rejected["error_code"]
        )
        self.run_cli(original, "status")
        model.chmod(0o600)
        model.write_bytes(data)
        model.chmod(0o400)
        self.run_cli(original, *migration)
        model.chmod(0o600)
        model.write_bytes(b"1" * len(data))
        rejected = self.run_cli(local, "status", status=1)
        self.assertEqual(
            "product_model_tree_unreadable", rejected["error_code"]
        )

    def test_migration_read_timeout_leaves_marker_and_product_lock_available(
        self,
    ):
        self.initialize()
        marker = self.config.state_root / "product.json"
        before = marker.read_bytes()
        target = self.target(self.copy())
        original = self.config_file("original.json", self.config)
        local = self.config_file("local.json", target)
        source = self.config.api_model_root / "nested/model"
        original_read = os.read

        def stall(fd, size):
            if os.fstat(fd).st_ino == source.stat().st_ino:
                with state.locked_state(self.config):
                    (self.root / "lock-available").touch()
                time.sleep(3)
            return original_read(fd, size)

        with (
            patch.object(os, "read", stall),
            patch.object(model_integrity, "SOURCE_TIMEOUT_SECONDS", 0.5),
        ):
            rejected = self.run_cli(
                original,
                "migrate-model-state",
                "--target-config",
                local,
                status=1,
            )
        self.assertEqual(
            "product_model_source_timeout", rejected["error_code"]
        )
        self.assertTrue((self.root / "lock-available").is_file())
        self.assertEqual(before, marker.read_bytes())
        self.assertFalse(marker.with_name(state.MODEL_MIGRATION).exists())
        self.run_cli(original, "migrate-model-state", "--target-config", local)

    def test_marker_and_migration_reject_gpu_change_and_allow_ttl_change(self):
        self.initialize()
        local = self.target(self.copy())
        original = self.config_file("original.json", self.config)
        changed_gpu = replace(
            self.config.gpus,
            scope="GPU-22222222-2222-2222-2222-222222222222",
        )
        for name, config, file, args in (
            ("legacy", self.config, None, ("status",)),
            (
                "target",
                local,
                original,
                ("migrate-model-state", "--target-config"),
            ),
        ):
            with self.subTest(form=name):
                modified = self.config_file(
                    "wrong-" + name + ".json",
                    replace(config, gpus=changed_gpu),
                )
                result = self.run_cli(
                    modified if file is None else file,
                    *(args if file is None else (*args, modified)),
                    status=1,
                )
                self.assertEqual(
                    "product_state_configuration_mismatch",
                    result["error_code"],
                )
        ttl = self.config_file(
            "local.json", replace(local, cache_ttl_seconds=30)
        )
        self.run_cli(original, "migrate-model-state", "--target-config", ttl)
        self.run_cli(self.config_file("local-default.json", local), "status")
        wrong = self.config_file(
            "wrong.json", replace(local, gpus=changed_gpu)
        )
        rejected = self.run_cli(wrong, "status", status=1)
        self.assertEqual(
            "product_state_configuration_mismatch", rejected["error_code"]
        )

    def test_stop_inference_uses_sealed_slot_with_missing_model_roots(self):
        self.initialize()
        original, target, local = self.migrate()
        project = "depositar-ai-" + INFERENCE
        network = project + "_inference"
        docker = FakeDocker()
        docker.network(network, project)
        ids = docker.run(project, {network}, 3)
        slot = target.state_root / "inference" / INFERENCE
        slot.mkdir(mode=0o700, parents=True)
        slot.parent.chmod(0o700)
        plan = slot / "compose.json"
        plan.write_bytes(
            private_io.canonical(
                {
                    "name": project,
                    "networks": {"inference": {"name": network}},
                }
            )
        )
        plan.chmod(0o600)
        self.cache.rename(self.root / "offline-cache")
        client = teardown._Docker
        with (
            patch.object(lifecycle, "revision", return_value=REVISION),
            patch.object(teardown, "_Docker", lambda _: client(docker)),
        ):
            result = self.run_cli(
                local, "stop-inference", "--inference", INFERENCE
            )
        self.assertEqual("inference_stopped", result["status"])
        self.assertFalse(set(ids) & docker.containers.keys())
        self.assertFalse(slot.exists())
        self.run_cli(original, "migrate-model-state", "--rollback")
        self.run_cli(original, "status")

    def test_migration_backup_survives_interruption_and_retry(self):
        self.initialize()
        target = self.target(self.copy())
        write = state.StateStore.write

        def interrupt(store, name, value, **options):
            if name == "product.json":
                raise OSError("synthetic marker write interruption")
            write(store, name, value, **options)

        with (
            patch.object(state.StateStore, "write", interrupt),
            self.assertRaises(OSError),
        ):
            state.migrate_model_state(self.config, target)
        backup = self.config.state_root / state.MODEL_MIGRATION
        before = backup.read_bytes()
        with state.locked_state(self.config):
            pass
        state.migrate_model_state(self.config, target)
        state.migrate_model_state(self.config, target)
        self.assertEqual(before, backup.read_bytes())

    def test_status_rejects_missing_and_resized_files_and_open_permissions(
        self,
    ):
        self.initialize()
        _, target, local = self.migrate()
        model = target.api_model_root / "nested/model"
        data = model.read_bytes()
        model.parent.chmod(0o755)
        rejected = self.run_cli(local, "status", status=1)
        self.assertEqual(
            "product_model_tree_unreadable", rejected["error_code"]
        )
        model.parent.chmod(0o700)
        model.unlink()
        model.parent.chmod(0o500)
        rejected = self.run_cli(local, "status", status=1)
        self.assertEqual(
            "product_model_cache_inventory_mismatch", rejected["error_code"]
        )
        model.parent.chmod(0o700)
        model.write_bytes(data + b"extra")
        model.chmod(0o400)
        model.parent.chmod(0o500)
        rejected = self.run_cli(local, "status", status=1)
        self.assertEqual(
            "product_model_cache_inventory_mismatch", rejected["error_code"]
        )

    def test_status_and_start_commands_admit_network_state_root(self):
        self.initialize()
        file = self.config_file("original.json", self.config)
        with (
            self.mountinfo(self.config.state_root),
            patch.object(lifecycle, "revision", return_value=REVISION),
        ):
            with self.subTest(command="status"):
                self.run_cli(file, "status")
            for command, runtime in (
                ("start-index", "_index_locked"),
                ("start-inference", "_start_inference_locked"),
                ("start-release", "_start_release_locked"),
            ):
                with (
                    self.subTest(command=command),
                    patch.object(lifecycle, runtime, return_value={}) as run,
                ):
                    self.run_cli(file, command)
                    run.assert_called_once()
                    self.assertEqual(run.call_args.args[0], self.config)

    def test_status_and_migration_refuse_each_network_cache_root(self):
        self.initialize()
        original = self.config_file("original.json", self.config)
        target = self.target(self.copy())
        local = self.config_file("local.json", target)
        for role, model_root in target.model_roots().items():
            with self.subTest(role=role), self.mountinfo(model_root):
                status = self.run_cli(local, "status", status=1)
                migration = self.run_cli(
                    original,
                    "migrate-model-state",
                    "--target-config",
                    local,
                    status=1,
                )
                for report in (status, migration):
                    self.assertEqual(
                        "product_model_cache_storage_not_local",
                        report["error_code"],
                    )

    def test_local_bind_paths_are_exact_readonly_and_metadata_verified(self):
        self.initialize()
        _, config, _ = self.migrate()
        plan = catalog(config)
        planes = composition.render_composition(
            config,
            plan,
            composition.QueryBindingPaths.for_catalog(config, plan),
            REVISION,
            uid=1000,
            gid=1000,
            inference_source_sha256="6" * 64,
        )
        inventory = "\n".join(
            f"{uuid}, {index}"
            for index, uuid in enumerate(config.gpus.all_uuids())
        )
        for plane, service, role, destination in (
            ("inference", "scope-model", "api", "/models"),
            ("inference", "answer-model", "api", "/models"),
            ("inference", "reranker", "reranker", "/model"),
            ("release", "filtered-embedding", "embedding", "/models"),
        ):
            with self.subTest(service=service):
                (mount,) = planes[plane]["services"][service]["volumes"]
                expected = str(config.model_roots()[role])
                self.assertEqual(
                    {
                        "type": "bind",
                        "source": expected,
                        "target": destination,
                        "read_only": True,
                        "bind": {"create_host_path": False},
                    },
                    mount,
                )
                collect.probe_bind_source(expected)
                result = snapshot.validate_gpu_ownership(
                    config.gpus,
                    inventory=inventory,
                    containers=[bind(container(), expected, destination)],
                    compute_apps="",
                    container_pids={},
                    verified_bind_sources=frozenset({expected}),
                )
                self.assertEqual("ok", result["status"])
                self.check_rejected_mounts(
                    plane,
                    planes[plane]["services"][service],
                    expected,
                    destination,
                )

    def check_rejected_mounts(self, plane, service, source, destination):
        if plane == "release":
            validate, error = (
                release_runtime._mounts,
                release_runtime.ReleaseRuntimeError,
            )
        else:
            validate, error = (
                inference_runtime._mounts,
                inference_runtime.InferenceRuntimeError,
            )
        mount = {
            "Type": "bind",
            "Source": source,
            "Destination": destination,
            "RW": False,
            "Propagation": "rprivate",
        }
        validate({"Mounts": [mount]}, service)
        for name, mounts in (
            ("source", [{**mount, "Source": str(self.root / "wrong")}]),
            ("writable", [{**mount, "RW": True}]),
            ("extra", [mount, {**mount, "Destination": "/extra"}]),
        ):
            with (
                self.subTest(case=name),
                self.assertRaisesRegex(error, "runtime_mounts_changed"),
            ):
                validate({"Mounts": mounts}, service)
