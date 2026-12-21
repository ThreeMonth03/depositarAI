from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from search.operations.catalog import backend
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.integration

REPOSITORY = repository_root()
FIXTURES = Path(__file__).resolve().with_name("fixtures") / "catalog_bootstrap"
APPROVED_OS_IMAGE = backend.APPROVED_OPENSEARCH_BASE
HASH_REVISION = "a" * 40
HASH_IMAGE = "depositar-opensearch-search-hash:" + HASH_REVISION
HASH_IMAGE_ID = "sha256:" + "b" * 64
PROJECT = "depositar-ai-catalog-" + "a" * 12 + "-" + "b" * 12
BOOTSTRAP_OPTIONS = (
    "--isolated-project",
    PROJECT,
    "--hash-image",
    HASH_IMAGE,
    "--hash-image-id",
    HASH_IMAGE_ID,
)
SECRET_NAMES = ("opensearch_admin_password",)
MODEL_MANIFEST = (
    "manifests/registry.ollama.ai/library/embeddinggemma-2/270m-q8-local"
)
V2_MANIFEST = "manifests-v2/ollama.com/library/embeddinggemma-2/270m-q8-local"
MODEL_DIGEST = (
    "2188ac1deca4b77dffefd603c2776a9d76d9d74ec01841392982ebb840b09135"
)
CONFIG_DIGEST = (
    "0560717b09fab5091a68f4709daeba91600fcdfa60356244ccaf967478314a66"
)
PARAMS_DIGEST = (
    "80327e62bf3a32475b906d22496ec38e5fc1e1fcde0048ee72e4990027578913"
)


def write_file(path: Path, value: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    path.chmod(mode)


def install_fixture(destination: Path, name: str) -> None:
    shutil.copyfile(FIXTURES / name, destination)
    destination.chmod(0o700)


def sha256(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


class CatalogBootstrapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-bootstrap-test-"
        )
        self.base = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def workspace(self, name: str) -> tuple[Path, Path, Path]:
        workspace = self.base / name
        project = workspace / "project"
        root = workspace / "storage"
        fake_bin = workspace / "fake-bin"
        (project / "scripts").mkdir(parents=True)
        (project / "deploy" / "config").mkdir(parents=True)
        fake_bin.mkdir(parents=True)
        for relative in (
            "scripts/bootstrap-catalog.sh",
            "search/operations/catalog/bootstrap_checks.py",
            "scripts/search-lib.sh",
            "scripts/read_env.py",
            "scripts/search_dictionary_permissions.py",
            "scripts/search_model_source.py",
        ):
            source = REPOSITORY / relative
            destination = project / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        shutil.copytree(
            REPOSITORY / "deploy" / "config" / "opensearch",
            project / "deploy" / "config" / "opensearch",
        )
        env_text = "\n".join(
            (
                "COMPOSE_PROJECT_NAME=" + PROJECT,
                f"SEARCH_CATALOG_DATA_ROOT={root}",
                f"SEARCH_CATALOG_STORAGE_ALLOWED_ROOT={workspace}",
                "SEARCH_CATALOG_STORAGE_REQUIRED_FS_TYPES=",
                f"SEARCH_CATALOG_RUNTIME_UID={os.getuid()}",
                f"SEARCH_CATALOG_RUNTIME_GID={os.getgid()}",
                "SEARCH_CATALOG_MODEL_SOURCE=",
                f"SEARCH_OPENSEARCH_BASE_IMAGE={APPROVED_OS_IMAGE}",
                "",
            )
        )
        write_file(project / ".env.catalog", env_text, 0o600)
        self.write_default_fake_docker(fake_bin)
        return project, root, fake_bin

    @staticmethod
    def write_default_fake_docker(fake_bin: Path) -> None:
        install_fixture(fake_bin / "docker", "docker_unavailable.sh")

    @staticmethod
    def write_fake_openssl(fake_bin: Path) -> None:
        install_fixture(fake_bin / "openssl", "openssl_certificate.sh")

    @staticmethod
    def write_model_sha256_wrapper(fake_bin: Path) -> None:
        install_fixture(fake_bin / "sha256sum", "model_sha256sum.sh")

    @staticmethod
    def prepare_managed_root(root: Path) -> None:
        root.mkdir(parents=True, mode=0o700)
        root.chmod(0o700)
        write_file(
            root / ".depositar-catalog-root",
            f"schema=1\nproject={PROJECT}\nkind=catalog-data\n",
            0o600,
        )

    @staticmethod
    def prepare_secrets(root: Path) -> dict[str, str]:
        secret_dir = root / "secrets"
        secret_dir.mkdir(mode=0o700)
        values = {
            name: character * 64
            for name, character in zip(SECRET_NAMES, "abcd")
        }
        for name, value in values.items():
            write_file(secret_dir / name, value + "\n", 0o600)
        return values

    @staticmethod
    def prepare_security(root: Path, schema: int) -> None:
        config = root / "opensearch" / "config"
        config.mkdir(parents=True, mode=0o700)
        templates = REPOSITORY / "deploy" / "config" / "opensearch"
        for name in ("opensearch.yml", "roles.yml", "roles_mapping.yml"):
            shutil.copyfile(templates / name, config / name)
            (config / name).chmod(0o400)
        internal = (templates / "internal_users.yml.in").read_text(
            encoding="utf-8"
        )
        internal = internal.replace("__ADMIN_HASH__", "$2y$12$" + "A" * 53)
        write_file(config / "internal_users.yml", internal, 0o400)
        for name, value in (
            ("root-ca.pem", "test root ca\n"),
            ("node.pem", "test node certificate\n"),
            ("node-key.pem", "test node key\n"),
        ):
            write_file(config / name, value, 0o400)

        secret_subset = SECRET_NAMES if schema == 2 else SECRET_NAMES[:2]
        lines = [f"schema={schema}"]
        for name in secret_subset:
            lines.append(f"{name}_sha256={sha256(root / 'secrets' / name)}")
        for name in (
            "root-ca.pem",
            "node.pem",
            "node-key.pem",
            "internal_users.yml",
        ):
            lines.append(f"{name}_sha256={sha256(config / name)}")
        write_file(
            config / "security-material.sha256", "\n".join(lines) + "\n", 0o600
        )

    @staticmethod
    def prepare_model(root: Path) -> Path:
        model_root = root / "ollama" / "models"
        manifest = {
            "schemaVersion": 2,
            "config": {"digest": f"sha256:{CONFIG_DIGEST}", "size": 138},
            "layers": [
                {"digest": f"sha256:{MODEL_DIGEST}", "size": 309855456},
                {"digest": f"sha256:{PARAMS_DIGEST}", "size": 17},
            ],
        }
        raw_manifest = json.dumps(manifest, separators=(",", ":"))
        if len(raw_manifest) > 618:
            raise AssertionError(
                "synthetic manifest unexpectedly exceeds the pinned size"
            )
        for relative in (MODEL_MANIFEST, V2_MANIFEST):
            write_file(model_root / relative, raw_manifest.ljust(618), 0o400)
        for digest, size in (
            (MODEL_DIGEST, 309855456),
            (CONFIG_DIGEST, 138),
            (PARAMS_DIGEST, 17),
        ):
            path = model_root / "blobs" / f"sha256-{digest}"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as stream:
                stream.truncate(size)
            path.chmod(0o400)
        for directory in (model_root, *model_root.rglob("*")):
            if directory.is_dir():
                directory.chmod(0o700)
        return model_root

    def run_bootstrap(
        self,
        project: Path,
        fake_bin: Path,
        *arguments: str,
        include_hash_image: bool = True,
        include_project: bool = True,
        fixture_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if include_project and "--isolated-project" not in arguments:
            arguments = ("--isolated-project", PROJECT, *arguments)
        if include_hash_image and "--hash-image" not in arguments:
            arguments = (
                *arguments,
                "--hash-image",
                HASH_IMAGE,
                "--hash-image-id",
                HASH_IMAGE_ID,
            )
        environment = os.environ.copy()
        environment["PATH"] = (
            f"{fake_bin}:{Path(sys.executable).parent}:/usr/bin:/bin"
        )
        if (fake_bin / "sha256sum").exists():
            environment.update(
                FAKE_MODEL_MANIFEST=MODEL_MANIFEST,
                FAKE_V2_MANIFEST=V2_MANIFEST,
                FAKE_MODEL_DIGEST=MODEL_DIGEST,
                FAKE_CONFIG_DIGEST=CONFIG_DIGEST,
                FAKE_PARAMS_DIGEST=PARAMS_DIGEST,
            )
        environment.update(fixture_env or {})
        return subprocess.run(
            [str(project / "scripts" / "bootstrap-catalog.sh"), *arguments],
            cwd=project,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )

    def test_pristine_secrets_are_atomic_and_missing_stays_missing(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("secret-set")
        first = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(first.returncode, 0)
        self.assertIn("working Docker daemon", first.stderr)

        secret_dir = root / "secrets"
        self.assertEqual(
            set(SECRET_NAMES), {entry.name for entry in secret_dir.iterdir()}
        )
        values = []
        for name in SECRET_NAMES:
            path = secret_dir / name
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            value = path.read_text(encoding="ascii").strip()
            self.assertRegex(value, r"^[0-9a-f]{64}$")
            self.assertNotIn(value, first.stdout + first.stderr)
            values.append(value)
        self.assertEqual(len(values), len(set(values)))

        missing = secret_dir / SECRET_NAMES[-1]
        missing.unlink()
        second = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("secrets inventory changed", second.stderr)
        self.assertFalse(
            missing.exists(),
            "bootstrap must never regenerate a missing secret",
        )

    def test_unexpected_secret_is_rejected(self) -> None:
        project, root, fake_bin = self.workspace("unexpected-secret")
        self.prepare_managed_root(root)
        self.prepare_secrets(root)
        write_file(
            root / "secrets" / "unreviewed-secret", "c" * 64 + "\n", 0o600
        )

        result = self.run_bootstrap(project, fake_bin)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "catalog secrets inventory changed",
            result.stderr,
        )

    def test_marker_only_crash_and_unused_deleted_secret_set_are_recoverable(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("marker-only-recovery")
        self.prepare_managed_root(root)

        marker_only = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(marker_only.returncode, 0)
        self.assertIn("working Docker daemon", marker_only.stderr)
        self.assertEqual(
            set(SECRET_NAMES),
            {entry.name for entry in (root / "secrets").iterdir()},
        )

        project, root, fake_bin = self.workspace("deleted-unused-secret-set")
        first = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(first.returncode, 0)
        self.assertIn("working Docker daemon", first.stderr)

        secret_dir = root / "secrets"
        original_values = {
            name: (secret_dir / name).read_text(encoding="ascii")
            for name in SECRET_NAMES
        }
        for name in SECRET_NAMES:
            (secret_dir / name).unlink()
        secret_dir.rmdir()

        second = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("working Docker daemon", second.stderr)
        self.assertEqual(
            set(SECRET_NAMES),
            {entry.name for entry in secret_dir.iterdir()},
        )
        for name in SECRET_NAMES:
            self.assertNotEqual(
                original_values[name],
                (secret_dir / name).read_text(encoding="ascii"),
            )

    def test_absent_secret_set_is_blocked_when_any_managed_state_is_used(
        self,
    ) -> None:
        mutations = {
            "opensearch-data": ("opensearch/data/node-state", "used\n"),
            "opensearch-config": ("opensearch/config/config.yml", "used\n"),
            "opensearch-dictionary": (
                "opensearch/dictionary/words.txt",
                "used\n",
            ),
            "fess-data": ("fess/data/fess.db", "used\n"),
            "ollama-model": ("ollama/models/blob", "used\n"),
            "unexpected-state": ("state/unexpected", "used\n"),
            "unexpected-root": ("unexpected", "used\n"),
        }
        for name, (relative, value) in mutations.items():
            with self.subTest(state=name):
                project, root, fake_bin = self.workspace(f"used-{name}")
                self.prepare_managed_root(root)
                write_file(root / relative, value, 0o600)

                result = self.run_bootstrap(project, fake_bin)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "credential initialization state is not pristine",
                    result.stderr,
                )
                self.assertFalse((root / "secrets").exists())

    def test_index_or_unknown_inventory_prevents_secret_regeneration(
        self,
    ):
        for existing in (True, False):
            with self.subTest(existing=existing):
                project, root, fake_bin = self.workspace(
                    f"volume-guard-{existing}"
                )
                log = fake_bin.parent / "docker.log"
                install_fixture(
                    fake_bin / "docker", "docker_volume_inventory.sh"
                )
                result = self.run_bootstrap(
                    project,
                    fake_bin,
                    fixture_env={
                        "FAKE_DOCKER_LOG": str(log),
                        "FAKE_VOLUME_EXISTS": str(int(existing)),
                        "FAKE_INDEX_VOLUME": f"{PROJECT}-index",
                    },
                )
                self.assertNotEqual(result.returncode, 0)
                expected = (
                    "catalog index volume exists"
                    if existing
                    else "working Docker daemon"
                )
                self.assertIn(expected, result.stderr)
                self.assertFalse((root / "secrets").exists())
                self.assertIn(
                    f"volume ls --quiet --filter name={PROJECT}-index",
                    log.read_text(),
                )

    def test_all_product_flags_are_required_before_any_state_creation(self):
        for arguments in (
            (),
            ("--hash-image", HASH_IMAGE, "--hash-image-id", HASH_IMAGE_ID),
            ("--isolated-project", PROJECT),
            ("--isolated-project", PROJECT, "--hash-image", HASH_IMAGE),
            ("--isolated-project", PROJECT, "--hash-image-id", HASH_IMAGE_ID),
            ("--adopt-existing",),
        ):
            with self.subTest(arguments=arguments):
                project, root, fake_bin = self.workspace(
                    "flags-" + str(len(list(self.base.iterdir())))
                )
                result = self.run_bootstrap(
                    project,
                    fake_bin,
                    *arguments,
                    include_hash_image=False,
                    include_project=False,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(root.exists())

    def test_unmanaged_nonempty_root_cannot_be_adopted(self):
        project, root, fake_bin = self.workspace("unmanaged")
        root.mkdir(mode=0o700)
        write_file(root / "existing", "unmanaged\n", 0o600)
        result = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to adopt", result.stderr)
        self.assertFalse((root / ".depositar-catalog-root").exists())
        self.assertFalse((root / "secrets").exists())

    def test_absent_secret_set_is_blocked_when_catalog_container_exists(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("existing-container")
        self.prepare_managed_root(root)
        install_fixture(fake_bin / "docker", "docker_existing_container.sh")

        result = self.run_bootstrap(project, fake_bin)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("a catalog container exists", result.stderr)
        self.assertFalse((root / "secrets").exists())

    def test_isolated_catalog_creates_secrets_beside_running_peer(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("isolated-old-live")
        isolated = PROJECT
        other_project = "depositar-ai-catalog-" + "c" * 12 + "-" + "d" * 12
        log = fake_bin.parent / "docker-arguments.log"
        install_fixture(fake_bin / "docker", "docker_project_inventory.sh")
        old_secret = self.base / "old-live-secret"
        write_file(old_secret, "must remain unchanged\n", 0o600)

        result = self.run_bootstrap(
            project,
            fake_bin,
            "--isolated-project",
            isolated,
            fixture_env={
                "FAKE_DOCKER_LOG": str(log),
                "FAKE_DOCKER_PROJECT": other_project,
            },
        )

        # The fake daemon deliberately stops after the credential check, before
        # any bcrypt helper. New-slot secrets prove the old project did not
        # block.
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("working Docker daemon", result.stderr)
        self.assertNotIn("container exists", result.stderr)
        self.assertEqual(
            set(SECRET_NAMES),
            {entry.name for entry in (root / "secrets").iterdir()},
        )
        self.assertIn(
            "project=" + isolated + "\n",
            (root / ".depositar-catalog-root").read_text(),
        )
        self.assertIn(
            "label=com.docker.compose.project=" + isolated, log.read_text()
        )
        self.assertNotIn(
            "label=com.docker.compose.project=" + other_project,
            log.read_text(),
        )
        self.assertEqual("must remain unchanged\n", old_secret.read_text())

    def test_isolated_catalog_refuses_credentials_when_same_project_exists(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("isolated-new-live")
        isolated = PROJECT
        log = fake_bin.parent / "docker-arguments.log"
        install_fixture(fake_bin / "docker", "docker_project_inventory.sh")

        result = self.run_bootstrap(
            project,
            fake_bin,
            "--isolated-project",
            isolated,
            fixture_env={
                "FAKE_DOCKER_LOG": str(log),
                "FAKE_DOCKER_PROJECT": isolated,
            },
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("container exists", result.stderr)
        self.assertFalse((root / "secrets").exists())
        self.assertIn(
            "label=com.docker.compose.project=" + isolated, log.read_text()
        )

    def test_isolated_project_rejects_unknown_or_duplicate_flags(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("isolated-invalid")
        qualified = "depositar-ai-catalog-" + "a" * 12 + "-" + "b" * 12
        for arguments in (
            ("--isolated-project",),
            ("--isolated-project", "depositar-catalog"),
            ("--isolated-project", qualified.upper()),
            ("--isolated-project", qualified + "-extra"),
            ("--isolated-project", qualified, "--isolated-project", qualified),
        ):
            with self.subTest(arguments=arguments):
                result = self.run_bootstrap(project, fake_bin, *arguments)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--isolated-project", result.stderr)
                self.assertFalse(root.exists())

    def test_missing_sealed_environment_is_rejected_without_creating_it(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("missing-sealed-env")
        env = project / ".env.catalog"
        env.unlink()
        result = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be a regular file", result.stderr)
        self.assertFalse(env.exists())
        self.assertFalse(root.exists())

    def test_absent_secret_set_is_blocked_when_docker_state_cannot_be_proved(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("docker-state-unknown")
        self.prepare_managed_root(root)
        write_file(
            fake_bin / "docker",
            """#!/usr/bin/env bash
exit 46
""",
            0o700,
        )

        result = self.run_bootstrap(project, fake_bin)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "working Docker daemon is required to prove",
            result.stderr,
        )
        self.assertFalse((root / "secrets").exists())

    def test_deleted_secret_set_is_not_recreated_after_security_state_exists(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace(
            "deleted-committed-secret-set"
        )
        self.prepare_managed_root(root)
        self.prepare_secrets(root)
        self.prepare_security(root, schema=2)
        secret_dir = root / "secrets"
        for name in SECRET_NAMES:
            (secret_dir / name).unlink()
        secret_dir.rmdir()

        result = self.run_bootstrap(project, fake_bin)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "credential initialization state is not pristine",
            result.stderr,
        )
        self.assertFalse(secret_dir.exists())

    def test_failed_generation_leaves_no_partial_secret_directory(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("atomic-failure")
        counter = self.base / "openssl-count"
        install_fixture(fake_bin / "openssl", "openssl_generation_failure.sh")
        environment = os.environ.copy()
        environment["PATH"] = (
            f"{fake_bin}:{Path(sys.executable).parent}:/usr/bin:/bin"
        )
        environment["FAKE_OPENSSL_COUNT"] = str(counter)
        result = subprocess.run(
            [
                str(project / "scripts" / "bootstrap-catalog.sh"),
                *BOOTSTRAP_OPTIONS,
            ],
            cwd=project,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((root / "secrets").exists())
        self.assertEqual([], list((root / "state").glob(".secret-set.tmp.*")))

    def test_bcrypt_helper_runs_as_the_validated_invoking_uid_and_gid(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("bcrypt-user")
        docker_log = self.base / "bcrypt-docker.log"
        docker_count = self.base / "bcrypt-docker-count"
        install_fixture(fake_bin / "docker", "docker_bcrypt.sh")
        environment = os.environ.copy()
        environment["PATH"] = (
            f"{fake_bin}:{Path(sys.executable).parent}:/usr/bin:/bin"
        )
        environment["FAKE_DOCKER_LOG"] = str(docker_log)
        environment["FAKE_DOCKER_COUNT"] = str(docker_count)

        result = subprocess.run(
            [
                str(project / "scripts" / "bootstrap-catalog.sh"),
                "--isolated-project",
                PROJECT,
                "--hash-image",
                HASH_IMAGE,
                "--hash-image-id",
                HASH_IMAGE_ID,
            ],
            cwd=project,
            env=environment,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "pinned EmbeddingGemma 2 model is missing", result.stderr
        )
        docker_calls = docker_log.read_text(encoding="utf-8")
        self.assertIn(
            f"\t--user\t{os.getuid()}:{os.getgid()}\t",
            docker_calls,
        )
        for required in (
            "\t--pull=never\t",
            "\t--runtime=runc\t",
            "\t--env\tNVIDIA_VISIBLE_DEVICES=void\t",
            "\t--network\tnone\t",
            "\t--read-only\t",
            "\t--cap-drop\tALL\t",
            "\t--security-opt\tno-new-privileges:true\t",
            "\t--pids-limit\t128\t",
            "\t--memory\t768m\t",
            "\t--cpus\t1\t",
        ):
            self.assertIn(required, docker_calls)
        runs = [
            line
            for line in docker_calls.splitlines()
            if line.startswith("CALL\trun\t")
        ]
        self.assertEqual(1, len(runs))
        for line in runs:
            self.assertIn("\t" + HASH_IMAGE_ID + "\t", line)
            self.assertNotIn(HASH_IMAGE, line)
            self.assertNotIn(APPROVED_OS_IMAGE, line)
        bootstrap_source = (
            project / "scripts" / "bootstrap-catalog.sh"
        ).read_text(encoding="utf-8")
        self.assertNotIn("--user 1000:1000", bootstrap_source)
        self.assertIn(
            '--user "$SEARCH_CATALOG_RUNTIME_UID:$SEARCH_CATALOG_RUNTIME_GID"',
            bootstrap_source,
        )
        for name in SECRET_NAMES:
            secret = (
                (root / "secrets" / name).read_text(encoding="ascii").strip()
            )
            self.assertNotIn(secret, docker_calls)

    def test_new_security_refuses_legacy_upstream_hash_helper_without_flag(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("bcrypt-no-qualified-image")
        result = self.run_bootstrap(
            project, fake_bin, include_hash_image=False
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn(
            "--hash-image and --hash-image-id are required together",
            result.stderr,
        )
        self.assertFalse(
            (root / "opensearch/config/internal_users.yml").exists()
        )

    def test_hash_image_option_rejects_unqualified_or_duplicate_references(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("bcrypt-invalid-image-option")
        for arguments in (
            ("--hash-image",),
            ("--hash-image", APPROVED_OS_IMAGE),
            ("--hash-image", HASH_IMAGE.upper()),
            ("--hash-image", HASH_IMAGE + "-extra"),
            ("--hash-image", HASH_IMAGE, "--hash-image", HASH_IMAGE),
            ("--hash-image", HASH_IMAGE),
            ("--hash-image-id", HASH_IMAGE_ID),
            ("--hash-image-id", "sha256:short"),
        ):
            with self.subTest(arguments=arguments):
                result = self.run_bootstrap(
                    project, fake_bin, *arguments, include_hash_image=False
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn("--hash-image", result.stderr)
                self.assertFalse(root.exists())

    def test_untrusted_hash_image_is_rejected_before_secret_read(
        self,
    ) -> None:
        mutations = (
            {"id": HASH_IMAGE_ID, "revision": "c" * 40},
            {"id": "sha256:" + "c" * 64, "revision": HASH_REVISION},
            {"id": "sha256:short", "revision": HASH_REVISION},
            {"id": True, "revision": HASH_REVISION},
            {
                "id": HASH_IMAGE_ID,
                "revision": HASH_REVISION,
                "extra": "unsafe",
            },
        )
        for number, metadata in enumerate(mutations):
            with self.subTest(metadata=metadata):
                project, root, fake_bin = self.workspace(
                    f"bcrypt-invalid-metadata-{number}"
                )
                install_fixture(fake_bin / "docker", "docker_invalid_image.sh")
                result = self.run_bootstrap(
                    project,
                    fake_bin,
                    fixture_env={"FAKE_IMAGE_METADATA": json.dumps(metadata)},
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn("image provenance mismatch", result.stderr)
                self.assertFalse(
                    (root / "opensearch/config/internal_users.yml").exists()
                )

    def test_schema_one_security_manifest_is_rejected_without_migration(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("schema-one-rejected")
        self.prepare_managed_root(root)
        values = self.prepare_secrets(root)
        self.prepare_security(root, schema=1)
        self.write_fake_openssl(fake_bin)
        manifest = root / "opensearch/config/security-material.sha256"
        original = manifest.read_bytes()
        result = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported schema", result.stderr)
        self.assertEqual(manifest.read_bytes(), original)
        for name in SECRET_NAMES:
            self.assertEqual(
                (root / "secrets" / name).read_text().strip(), values[name]
            )

    def model_workspace(self, name: str) -> tuple[Path, Path, Path, Path]:
        project, root, fake_bin = self.workspace(name)
        self.prepare_managed_root(root)
        self.prepare_secrets(root)
        self.prepare_security(root, schema=2)
        model_root = self.prepare_model(root)
        self.write_fake_openssl(fake_bin)
        self.write_model_sha256_wrapper(fake_bin)
        return project, root, fake_bin, model_root

    def test_exact_model_tree_is_accepted(self) -> None:
        project, root, fake_bin, _model_root = self.model_workspace(
            "model-exact"
        )
        result = self.run_bootstrap(project, fake_bin)
        self.assertEqual(0, result.returncode, result.stderr)
        for path in (root / "catalog", root / "state" / "catalog-imports"):
            self.assertTrue(path.is_dir())
            self.assertFalse(path.is_symlink())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_private_home_subdirectory_is_allowed_without_platform_integration(
        self,
    ):
        project, root, fake_bin, _ = self.model_workspace("private-home")
        root.parent.chmod(0o700)
        # The product helper has no dependency on the base platform dotenv.
        write_file(project / ".env", "DATA_ROOT=" + str(root) + "\n", 0o600)
        with patch.dict(os.environ, {"HOME": str(self.base)}):
            result = self.run_bootstrap(project, fake_bin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        self.assertFalse((project / "search-runtime").is_symlink())

    def test_home_itself_or_nonprivate_parent_is_rejected(self):
        project, root, fake_bin = self.workspace("home-itself")
        with patch.dict(os.environ, {"HOME": str(root)}):
            result = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot be HOME", result.stderr)
        self.assertFalse(root.exists())

        project, root, fake_bin = self.workspace("home-unsafe-parent")
        root.parent.chmod(0o750)
        with patch.dict(os.environ, {"HOME": str(self.base)}):
            result = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "product control state parent must have mode 700", result.stderr
        )
        self.assertFalse(root.exists())

    def test_real_stdlib_helper_seeds_all_pinned_fixture_files(
        self,
    ) -> None:
        project, root, fake_bin = self.workspace("model-source-seeding")
        self.prepare_managed_root(root)
        self.prepare_secrets(root)
        self.prepare_security(root, schema=2)
        self.write_fake_openssl(fake_bin)
        allocated = self.base / "allocated-model-source"
        allocated.mkdir(mode=0o1770)
        allocated.chmod(0o1770)
        source = allocated / "private-models"
        source.mkdir(mode=0o700)
        payloads = ("fixture model", "fixture config", "fixture parameters")
        digests = [
            hashlib.sha256(value.encode()).hexdigest() for value in payloads
        ]
        manifest = {
            "schemaVersion": 2,
            "config": {
                "digest": "sha256:" + digests[1],
                "size": len(payloads[1]),
            },
            "layers": [
                {"digest": "sha256:" + digests[0], "size": len(payloads[0])},
                {"digest": "sha256:" + digests[2], "size": len(payloads[2])},
            ],
        }
        manifest_text = json.dumps(manifest, separators=(",", ":")).ljust(618)
        for relative in (MODEL_MANIFEST, V2_MANIFEST):
            write_file(source / relative, manifest_text, 0o400)
        for digest, value in zip(digests, payloads):
            write_file(source / "blobs" / ("sha256-" + digest), value, 0o400)
        # Replace only this isolated, nonsecret test fixture's authorities. The
        # checked-in production model pins and sizes remain unchanged.
        script = project / "scripts/bootstrap-catalog.sh"
        raw = script.read_text()
        for old, new in (
            (
                "3b190e632ef8093f7118dff7c98d8575e1a8fa70e133e86bf74e77b666f2df31",
                hashlib.sha256(manifest_text.encode()).hexdigest(),
            ),
            (MODEL_DIGEST, digests[0]),
            (CONFIG_DIGEST, digests[1]),
            (PARAMS_DIGEST, digests[2]),
            ("309855456", str(len(payloads[0]))),
            ("138", str(len(payloads[1]))),
            ("17", str(len(payloads[2]))),
        ):
            self.assertIn(old, raw)
            raw = re.sub(r"\b" + old + r"\b", new, raw)
        script.write_text(raw)
        env = project / ".env.catalog"
        env.write_text(
            env.read_text().replace(
                "SEARCH_CATALOG_MODEL_SOURCE=\n",
                f"SEARCH_CATALOG_MODEL_SOURCE={source}\n",
            )
        )

        result = self.run_bootstrap(project, fake_bin)

        self.assertEqual(0, result.returncode, result.stderr)
        destination = root / "ollama/models"
        expected = {
            MODEL_MANIFEST,
            V2_MANIFEST,
            *("blobs/sha256-" + digest for digest in digests),
        }
        for relative in expected:
            copied = destination / relative
            self.assertEqual(
                (source / relative).read_bytes(), copied.read_bytes()
            )
            self.assertEqual(0o400, stat.S_IMODE(copied.stat().st_mode))
            self.assertEqual(1, copied.stat().st_nlink)
        self.assertEqual(0o1770, stat.S_IMODE(allocated.stat().st_mode))
        self.assertEqual(0o700, stat.S_IMODE(source.stat().st_mode))

    def test_roles_mapping_requires_exact_reviewed_bytes(self) -> None:
        project, root, fake_bin, _model_root = self.model_workspace(
            "roles-mapping"
        )
        accepted = self.run_bootstrap(project, fake_bin)
        self.assertEqual(0, accepted.returncode, accepted.stderr)
        roles_mapping = root / "opensearch/config/roles_mapping.yml"
        roles_mapping.chmod(0o600)
        roles_mapping.write_bytes(roles_mapping.read_bytes() + b"\n")
        roles_mapping.chmod(0o400)
        rejected = self.run_bootstrap(project, fake_bin)
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn(
            "rendered roles_mapping.yml differs from its reviewed template",
            rejected.stderr,
        )

    def test_private_catalog_directories_converge_and_reject_symlinks(
        self,
    ) -> None:
        project, root, fake_bin, _model_root = self.model_workspace(
            "catalog-modes"
        )
        (root / "catalog").mkdir(mode=0o750)
        (root / "state").mkdir(mode=0o700)
        (root / "state" / "catalog-imports").mkdir(mode=0o500)

        result = self.run_bootstrap(project, fake_bin)

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            stat.S_IMODE((root / "catalog").stat().st_mode), 0o700
        )
        self.assertEqual(
            stat.S_IMODE((root / "state" / "catalog-imports").stat().st_mode),
            0o700,
        )

        blocked_project, blocked_root, blocked_bin, _ = self.model_workspace(
            "catalog-symlink"
        )
        (blocked_root / "catalog").symlink_to(self.base)
        blocked = self.run_bootstrap(blocked_project, blocked_bin)
        self.assertNotEqual(0, blocked.returncode)
        self.assertIn(
            "runtime path must be a non-symlink directory", blocked.stderr
        )

    def test_model_tree_rejects_extra_file_directory_symlink_and_hardlink(
        self,
    ) -> None:
        mutations = ("file", "directory", "symlink", "hardlink")
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                project, _root, fake_bin, model_root = self.model_workspace(
                    f"model-extra-{mutation}"
                )
                if mutation == "file":
                    write_file(
                        model_root / "unexpected", "unexpected\n", 0o400
                    )
                elif mutation == "directory":
                    (model_root / "unexpected").mkdir(mode=0o700)
                elif mutation == "symlink":
                    (model_root / "unexpected").symlink_to("/dev/null")
                else:
                    os.link(
                        model_root / "blobs" / f"sha256-{CONFIG_DIGEST}",
                        model_root / "unexpected",
                    )
                result = self.run_bootstrap(project, fake_bin)
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(
                    result.stderr,
                    r"model tree|hard link|pinned EmbeddingGemma 2 model file",
                )


if __name__ == "__main__":
    unittest.main()
