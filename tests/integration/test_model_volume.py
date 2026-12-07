"""Exercise model publication and subpath admission on the CPU Docker host."""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import uuid

from search.operations import model_integrity, model_mount, model_volume, state
from search.operations.catalog import policy
from search.operations.config import ModelDigests, model_volume_name
from search.operations.deployment.gpu import collect, snapshot
from search.operations.deployment.release import runtime as release_runtime
from search.operations.doctor import PROBE_IMAGE
from search.operations.shared import private_io
from tests.unit.catalog import test_runtime as catalog_fixture
from tests.unit.deployment.release import test_runtime as release_fixture
from tests.unit.operations.test_model_cache import ModelFixture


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
