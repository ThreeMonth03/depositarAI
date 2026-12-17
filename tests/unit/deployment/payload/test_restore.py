"""Offline product consumer tests: real Git, metadata, archives and model
pins.
"""

from __future__ import annotations

import copy
import io
import json
import os
import stat
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import pytest

from search.catalog import embedding as embedding_policy
from search.catalog.build import builder, identity
from search.catalog.bundle import ARTIFACT_NAMES, MANIFEST_NAME, CatalogBundle
from search.operations import doctor
from search.operations.deployment import composition, source_bundle
from search.operations.deployment.images import build as image_build
from search.operations.deployment.payload import archive as image_archive
from search.operations.deployment.payload import plan as package_plan
from search.operations.deployment.payload import restore as product_restore
from search.operations.models import preparation as prepare_search_models
from search.operations.shared import private_io
from search.reranker import model as reranker_model
from tests.unit.deployment.payload.fixtures import FakeDocker, record
from tests.unit.operations.test_metadata_sync import dataset

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]

ROOT = Path(__file__).resolve().parents[4]
APP_PATHS = {role: "fixture/" + role + ".py" for role in image_build.SERVICES}
CATALOG_PATHS = {
    "opensearch-search": ("fixture/opensearch.py",),
    "opensearch-hash": ("fixture/opensearch.py",),
}

# This tiny historical policy deliberately has different inputs from the
# consumer's RECIPES. Its subprocess still reads real committed Git objects.
HISTORICAL_SOURCE = (
    "\n"
    "import hashlib, subprocess\n"
    "from pathlib import Path\n"
    "from search.operations.shared import private_io\n"
    "from search.operations.shared.source_identity import "
    "require_clean_revision\n"
    "MAX_FILE_BYTES = 2 * 1024**2\n"
    "APP_PATHS = %r\n"
    "def _runner(argv, *, timeout):\n"
    '    if argv[0] != "/usr/bin/env" or "git" not in argv:\n'
    '        raise ValueError("fixture_git_only")\n'
    "    return subprocess.run(argv, capture_output=True, "
    "stdin=subprocess.DEVNULL,\n"
    "        timeout=timeout, check=False)\n"
    "class _Git:\n"
    "    def __init__(self, repo, runner):\n"
    "        self.repo, self.runner = Path(repo), runner\n"
    "    def raw(self, argv, *, max_bytes=2 * 1024**2):\n"
    "        result = self.runner(argv, timeout=10)\n"
    "        if result.returncode or len(result.stdout) > max_bytes:\n"
    '            raise ValueError("fixture_git_failed")\n'
    "        return result.stdout\n"
    "    def tree(self, revision):\n"
    '        rows = self.raw(["git", "-C", str(self.repo), '
    '"ls-tree", "-rz", revision])\n'
    "        result = {}\n"
    '        for row in rows.split(b"\\0"):\n'
    "            if row:\n"
    '                metadata, name = row.split(b"\\t", 1)\n'
    "                mode, kind, object_id = metadata.decode().split()\n"
    '                result[name.decode()] = {"mode": mode, "type": '
    'kind, "object": object_id}\n'
    "        return result\n"
    "    def clean(self, revision):\n"
    "        def text(argv, *, timeout):\n"
    "            raw = self.raw(argv)\n"
    "            return subprocess.CompletedProcess(argv, 0, "
    'raw.decode(), "")\n'
    "        if require_clean_revision(self.repo, runner=text) != "
    "revision:\n"
    '            raise ValueError("fixture_not_clean")\n'
    "def committed_source_plan(root, revision, runner=None):\n"
    "    git = _Git(root, runner)\n"
    "    git.clean(revision)\n"
    "    tree, services = git.tree(revision), {}\n"
    "    for role, path in APP_PATHS.items():\n"
    '        raw = git.raw(["git", "-C", str(root), "show", '
    'revision + ":" + path])\n'
    '        sources = {path: {"mode": tree[path]["mode"], "size": '
    "len(raw),\n"
    '            "sha256": hashlib.sha256(raw).hexdigest()}}\n'
    '        services[role] = {"source_sha256": '
    "hashlib.sha256(private_io.canonical(sources)).hexdigest()}\n"
    '    return {"services": services}\n'
) % APP_PATHS

HISTORICAL_BACKEND = (
    "\n"
    "DATA_FILES = %r\n"
    "def validate_compatibility(plan, *, repo_root, revision, runner=None):\n"
    '    origin = plan["revision"]\n'
    "    for path in DATA_FILES:\n"
    "        def blob(sha):\n"
    '            result = runner(["git", "-C", str(repo_root), "show", '
    'sha + ":" + path], timeout=10)\n'
    "            if result.returncode:\n"
    '                raise ValueError("fixture_missing_history")\n'
    "            return result.stdout\n"
    "        if blob(origin) != blob(revision):\n"
    '            raise ValueError("fixture_catalog_incompatible")\n'
) % (
    identity.SOURCE_FILES
    + tuple(sorted({paths[0] for paths in CATALOG_PATHS.values()})),
)


class ProductRestoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-product-restore-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "historical-source"
        self.repo.mkdir(mode=0o700)
        self.package = self.root / "payload"
        self.package.mkdir(mode=0o700)
        self.destination = self.root / "restored"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self._source_fixture()
        self._metadata_fixture()
        self._model_fixture()
        self._package_fixture()

    def write(self, root, name, raw):
        path = root / name
        for parent in reversed(path.parent.parents):
            if root == parent or root in parent.parents:
                parent.mkdir(mode=0o700, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_bytes(raw)
        path.chmod(0o600)
        return path

    def git(self, *arguments):
        result = subprocess.run(
            [
                "git",
                "--no-replace-objects",
                "-C",
                str(self.repo),
                *map(str, arguments),
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=False,
            env={
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
            },
        )
        self.assertEqual(result.returncode, 0, "fixture Git command failed")
        return result.stdout

    def commit(self):
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@invalid",
            "commit",
            "--quiet",
            "-m",
            "Synthetic historical source",
        )
        return self.git("rev-parse", "HEAD").decode().strip()

    def _source_fixture(self):
        files = {
            "README.md": b"Historical committed source fixture.\n",
            "search/serialization.py": (
                ROOT / "search/serialization.py"
            ).read_bytes(),
            "search/operations/deployment/source_bundle.py": (
                HISTORICAL_SOURCE.encode()
            ),
            "search/operations/deployment/product_package.py": (
                "MAX_RECORD_BYTES = 1024**2\nCATALOG_ROLES = "
                + repr(package_plan.CATALOG_ROLES)
                + "\n"
            ).encode(),
            "search/operations/catalog/backend.py": (
                HISTORICAL_BACKEND.encode()
            ),
            "search/operations/catalog/execution.py": (
                "import hashlib\n"
                "from search.operations.shared import private_io\n"
                "def digest_record(value):\n"
                "    return hashlib.sha256("
                "private_io.canonical(value)).hexdigest()\n"
                "def service_sources(role):\n"
                "    return ('fixture/opensearch.py',) if role == "
                "'opensearch-search' else ('fixture/fess.py',)\n"
            ).encode(),
            "search/operations/catalog/administration.py": (
                b"ADMIN_FILES = ('fixture/admin.py',)\n"
            ),
            "search/operations/shared/private_io.py": (
                ROOT / "search/operations/shared/private_io.py"
            ).read_bytes(),
            "search/operations/shared/source_identity.py": (
                ROOT / "search/operations/shared/source_identity.py"
            ).read_bytes(),
            "scripts/depositarai.py": (
                "import argparse\n"
                "parser = argparse.ArgumentParser()\n"
                "parser.add_argument('--config', required=True)\n"
                "parser.parse_args()\n"
            ).encode(),
        }
        for name in (
            "search/operations/__init__.py",
            "search/operations/shared/__init__.py",
            "search/operations/catalog/__init__.py",
            "search/operations/deployment/__init__.py",
        ):
            files[name] = b'"""Synthetic historical package."""\n'
        for name in identity.SOURCE_FILES:
            files[name] = (ROOT / name).read_bytes()
        for name in (
            *APP_PATHS.values(),
            *(paths[0] for paths in CATALOG_PATHS.values()),
        ):
            files[name] = ("# historical committed " + name + "\n").encode()
        for name, raw in files.items():
            self.write(self.repo, name, raw)
        self.git("init", "--quiet")
        self.catalog_revision = self.commit()
        self.write(
            self.repo,
            APP_PATHS["web"],
            b"# application changed after catalog\n",
        )
        self.revision = self.commit()
        self.source_tree = (
            self.git("rev-parse", "HEAD^{tree}").decode().strip()
        )
        archive, bundle, revision = package_plan.source_names(self.revision)[
            :-1
        ]
        source = self.package / "source"
        source.mkdir(mode=0o700)
        self.git(
            "archive",
            "--format=tar.gz",
            "--prefix=depositar-ai/",
            "--output=" + str(source / archive),
            self.revision,
        )
        self.git("bundle", "create", source / bundle, "HEAD")
        self.write(source, revision, (self.revision + "\n").encode())
        for name in (archive, bundle):
            (source / name).chmod(0o600)
        sums = "".join(
            record((source / name).read_bytes())["sha256"] + "  " + name + "\n"
            for name in (archive, bundle, revision)
        )
        self.write(source, "SHA256SUMS", sums.encode())

    def _metadata_fixture(self):
        snapshot = self.write(
            self.root,
            "snapshot.jsonl",
            (json.dumps(dataset()) + "\n").encode(),
        )
        bundles = self.root / "bundles"
        bundles.mkdir(mode=0o700)
        built = builder.build_bundle(snapshot, bundles)
        sealed = Path(built["bundle_path"])
        self.metadata = {
            "bundle_id": built["bundle_id"],
            "manifest_sha256": built["manifest_sha256"],
            "document_count": 1,
            "files": {},
        }
        for name in (
            *ARTIFACT_NAMES,
            MANIFEST_NAME,
        ):
            raw = (sealed / name).read_bytes()
            self.write(self.package, "metadata/" + name, raw)
            self.metadata["files"][name] = record(raw)

    def _ollama_fixture(self, role, *, model=None, legacy=False):
        model = model or "fixture-" + role + ":unit"
        blobs = [(role + " config").encode(), (role + " model layer").encode()]
        descriptors = [
            {"digest": "sha256:" + record(raw)["sha256"], "size": len(raw)}
            for raw in blobs
        ]
        raw = private_io.canonical(
            {
                "schemaVersion": 2,
                "config": descriptors[0],
                "layers": descriptors[1:],
            }
        )
        inventory = {
            "manifests/registry.ollama.ai/library/"
            + model.replace(":", "/"): raw
        }
        if role == "embedding" and not legacy:
            v2 = prepare_search_models.embedding_manifest_paths(model)[1]
            inventory[v2] = raw
        inventory.update(
            {"blobs/sha256-" + record(blob)["sha256"]: blob for blob in blobs}
        )
        for name, value in inventory.items():
            self.write(self.package, "models/" + role + "/" + name, value)
        return (
            model,
            record(raw)["sha256"],
            {name: record(value) for name, value in inventory.items()},
        )

    def _model_fixture(self):
        api, api_digest, api_files = self._ollama_fixture("api")
        embedding, embedding_digest, embedding_files = self._ollama_fixture(
            "embedding"
        )
        raw = b"small fixed reranker weights"
        self.write(self.package, "models/reranker/model.safetensors", raw)
        self.models = {
            "api": api_files,
            "embedding": embedding_files,
            "reranker": {"model.safetensors": record(raw)},
        }
        self.stack.enter_context(
            mock.patch.object(prepare_search_models, "PINS", {api: api_digest})
        )
        self.stack.enter_context(
            mock.patch.object(embedding_policy, "MODEL", embedding)
        )
        self.stack.enter_context(
            mock.patch.object(
                embedding_policy, "MODEL_DIGEST", embedding_digest
            )
        )
        self.stack.enter_context(
            mock.patch.object(
                reranker_model,
                "MODEL_HASHES",
                {"model.safetensors": record(raw)["sha256"]},
            )
        )

    def _package_fixture(self):
        sources = {
            name: record((self.package / "source" / name).read_bytes())
            for name in package_plan.source_names(self.revision)
        }
        catalog = {
            "project": "depositar-ai-catalog-"
            + self.metadata["bundle_id"][:12]
            + "-"
            + self.catalog_revision[:12],
            "revision": self.catalog_revision,
            "bundle_id": self.metadata["bundle_id"],
            "manifest_sha256": self.metadata["manifest_sha256"],
            "compose_sha256": "c" * 64,
            "image_receipt_sha256": "d" * 64,
        }
        environment_digest = record(
            private_io.canonical({"PATH": "/usr/bin"})
        )["sha256"]
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w"):
            pass
        layer = stream.getvalue()
        images, configs = {}, {}
        for role in package_plan.IMAGE_ROLES:
            digest = None
            if role in APP_PATHS:
                name = APP_PATHS[role]
                raw = self.git("show", self.revision + ":" + name)
                digest = record(
                    private_io.canonical(
                        {
                            name: {
                                "mode": "100644",
                                "size": len(raw),
                                "sha256": record(raw)["sha256"],
                            }
                        }
                    )
                )["sha256"]
            elif role in CATALOG_PATHS:
                digest = record(
                    private_io.canonical(
                        {
                            name: record(
                                self.git(
                                    "show", self.catalog_revision + ":" + name
                                )
                            )["sha256"]
                            for name in CATALOG_PATHS[role]
                        }
                    )
                )["sha256"]
            revision = (
                self.catalog_revision
                if role in CATALOG_PATHS
                else self.revision
            )
            labels = {"fixture-role": role}
            if role not in package_plan.REGISTRY_IMAGES:
                labels["org.opencontainers.image.revision"] = revision
            if role in APP_PATHS:
                labels[source_bundle.LABEL_PREFIX + "sha256"] = digest
            if role in CATALOG_PATHS and role != "opensearch-hash":
                labels.update(
                    {
                        "io.depositar.ai.catalog.project": catalog["project"],
                        "io.depositar.ai.catalog.source-sha256": digest,
                    }
                )
            config = private_io.canonical(
                {
                    "architecture": "amd64",
                    "os": "linux",
                    "config": {
                        "Env": ["PATH=/usr/bin"],
                        "Labels": labels,
                    },
                    "rootfs": {
                        "type": "layers",
                        "diff_ids": ["sha256:" + record(layer)["sha256"]],
                    },
                }
            )
            identifier = "sha256:" + record(config)["sha256"]
            configs[identifier] = config
            images[role] = {
                "image_id": identifier,
                "image_environment_sha256": environment_digest,
            }
            images[role].update(
                {"reference": package_plan.REGISTRY_IMAGES[role]}
                if role in package_plan.REGISTRY_IMAGES
                else {
                    "revision": revision,
                    "source_sha256": digest,
                }
            )
        plan = package_plan.create(
            self.revision,
            source=sources,
            images=images,
            models=self.models,
            metadata=self.metadata,
            catalog=catalog,
        )
        self.docker = FakeDocker(
            plan, {identifier: {} for identifier in configs}, configs, layer
        )
        self.make_archive()
        self.manifest = {
            **plan,
            "status": "packaged",
            "image_archive": {
                "path": "images.tar",
                **record((self.package / "images.tar").read_bytes()),
                "format": "docker-save-classic",
            },
            "catalog_image_receipt": None,
        }
        self.publish_manifest()

    def make_archive(self):
        client = self.root / "empty-docker-client"
        client.mkdir(mode=0o700, exist_ok=True)
        target = self.package / "images.tar"
        target.unlink(missing_ok=True)
        self.docker(
            [
                "docker",
                "--host",
                "fixture-never-executed",
                "--config",
                str(client),
                "image",
                "save",
                "--output",
                str(target),
                *self.docker.images,
            ],
            timeout=1,
            environment={
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
            },
        )
        target.chmod(0o600)

    def publish_manifest(self):
        raw = private_io.canonical(self.manifest)
        self.write(self.package, "package.json", raw)
        self.anchor = record(raw)["sha256"]
        records = {
            "package.json": self.anchor,
            "images.tar": self.manifest["image_archive"]["sha256"],
        }
        for category in ("source", "metadata"):
            records.update(
                {
                    category + "/" + name: value["sha256"]
                    for name, value in self.manifest[category]["files"].items()
                }
            )
        for role, files in self.manifest["models"]["files"].items():
            records.update(
                {
                    "models/" + role + "/" + name: value["sha256"]
                    for name, value in files.items()
                }
            )
        self.write(
            self.package,
            "SHA256SUMS",
            "".join(
                digest + "  " + name + "\n"
                for name, digest in sorted(records.items())
            ).encode(),
        )

    def restore(self, **overrides):
        arguments = {
            "expected_revision": self.revision,
            "expected_manifest_sha256": self.anchor,
            "destination": self.destination,
        }
        arguments.update(overrides)
        return product_restore.restore_product(self.package, **arguments)

    def rejected(self, code=None, **overrides):
        with self.assertRaises(product_restore.ProductRestoreError) as caught:
            self.restore(**overrides)
        message = str(caught.exception)
        self.assertIn(message, product_restore.ERROR_CODES)
        if code:
            self.assertEqual(message, "product_restore_" + code)
        self.assertNotIn(str(self.root), message)
        self.assertFalse((self.destination / "restore.json").exists())

    def test_real_offline_restore_uses_packaged_policy_and_sanitized_children(
        self,
    ):
        original_popen = subprocess.Popen
        commands = []

        def spawn(argv, **kwargs):
            commands.append(argv)
            self.assertEqual(argv[:2], ["/usr/bin/env", "-i"])
            self.assertIn("GIT_CONFIG_GLOBAL=/dev/null", argv)
            self.assertIn("GIT_NO_REPLACE_OBJECTS=1", argv)
            self.assertNotIn("docker", argv)
            return original_popen(argv, **kwargs)

        with (
            mock.patch.object(subprocess, "Popen", side_effect=spawn),
            mock.patch.object(source_bundle, "RECIPES", {}),
            mock.patch.dict(
                os.environ,
                {
                    "GIT_DIR": "/must-not-be-used",
                    "PYTHONPATH": "/must-not-be-imported",
                },
            ),
            mock.patch.object(
                doctor, "_ollama_files", wraps=doctor._ollama_files
            ) as model_check,
        ):
            result = self.restore()
        self.assertEqual(sum("-I" in command for command in commands), 2)
        self.assertEqual(model_check.call_count, 2)
        self.assertEqual(result["status"], "package_restored")
        self.assertEqual(result["source_tree"], self.source_tree)
        self.assertEqual(result["catalog_revision"], self.catalog_revision)
        self.assertNotEqual(self.catalog_revision, self.revision)
        self.assertEqual(
            json.loads((self.destination / "restore.json").read_bytes()),
            result,
        )
        self.assertEqual(result["source_restore"]["status"], "restored")
        self.assertEqual(
            (self.destination / "source" / APP_PATHS["web"]).read_bytes(),
            b"# application changed after catalog\n",
        )
        bundle = CatalogBundle.load(
            Path(result["metadata_directory"]),
            expected_manifest_sha256=self.metadata["manifest_sha256"],
        )
        self.assertEqual(len(bundle.documents), 1)
        self.assertEqual(
            stat.S_IMODE(Path(result["metadata_directory"]).stat().st_mode),
            0o500,
        )
        for field in (
            "payload_verified",
            "image_archive_verified",
            "pinned_models_verified",
            "source_closures_verified",
            "package_dependency_revalidation_required",
        ):
            self.assertIs(result[field], True)
        for field in (
            "payload_assets_copied",
            "image_imported",
            "registry_identity_restore_verified",
            "runtime_install_verified",
            "install_complete",
            "deployment_performed",
            "active_changed",
        ):
            self.assertIs(result[field], False)
        self.assertEqual(result["retained_package"], str(self.package))
        self.assertFalse((self.destination / "models").exists())
        self.assertFalse((self.destination / "images.tar").exists())

    def test_granite_direct_writer_package_restores_without_inference_role(
        self,
    ):
        # Model bytes are synthetic. Keep the legacy manifest layout and both
        # image roles' historical meaning.
        import shutil

        shutil.rmtree(self.package / "models" / "embedding")
        _, digest, files = self._ollama_fixture(
            "embedding", model="granite-embedding:278m", legacy=True
        )
        self.manifest["models"]["files"]["embedding"] = files
        images = self.manifest["images"]
        old_inference = images.pop("inference-ollama")
        retired = images["ollama"]["image_id"]
        images["ollama"] = old_inference
        self.assertEqual(composition.OLLAMA_IMAGE, old_inference["reference"])
        self.docker.images.pop(retired)
        self.docker.configs.pop(retired)
        self.make_archive()
        self.manifest["image_archive"].update(
            record((self.package / "images.tar").read_bytes())
        )
        self.publish_manifest()
        with mock.patch.object(
            package_plan, "GRANITE_MODEL_DIGEST", digest, create=True
        ):
            result = self.restore()
        self.assertTrue(result["pinned_models_verified"])

    def test_gemma_package_requires_inference_ollama(self):
        images = self.manifest["images"]
        images.pop("inference-ollama")
        raw = private_io.canonical(self.manifest)
        with self.assertRaisesRegex(
            product_restore.ProductRestoreError,
            "product_restore_manifest_invalid",
        ):
            product_restore._manifest(raw, self.revision)

    def test_external_anchor_is_checked_before_json_or_assets(self):
        self.write(self.package, "package.json", b"invalid json sentinel")
        self.rejected("manifest_digest_mismatch")
        self.assertFalse(self.destination.exists())

    def test_invalid_anchor_or_revision_never_creates_destination(self):
        for arguments in (
            {"expected_revision": "bad"},
            {"expected_manifest_sha256": "bad"},
            {"expected_revision": "f" * 40},
        ):
            with self.subTest(arguments=arguments):
                self.rejected(**arguments)
                self.assertFalse(self.destination.exists())

    def test_closed_manifest_rejects_extra_fields_and_install_claims(self):
        original = copy.deepcopy(self.manifest)
        for field, value in (
            ("unexpected", "sentinel"),
            ("install_complete", True),
            ("runtime_install_verified", True),
        ):
            with self.subTest(field=field):
                self.manifest = {**copy.deepcopy(original), field: value}
                self.publish_manifest()
                self.rejected("manifest_invalid")
                self.assertFalse(self.destination.exists())

    def test_external_models_are_explicitly_unsupported(self):
        self.manifest["models"]["delivery"] = "external"
        self.manifest["payload_self_contained"] = False
        self.publish_manifest()
        self.rejected("external_models_unsupported")
        self.assertFalse(self.destination.exists())

    def test_unknown_or_missing_payload_is_rejected(self):
        unexpected = self.write(self.package, "extra.bin", b"unexpected")
        self.rejected("inventory_invalid")
        unexpected.unlink()
        (self.package / "source/SOURCE_REVISION").unlink()
        self.rejected("asset_missing")
        self.assertFalse(self.destination.exists())

    def test_missing_completion_manifest_is_not_adopted(self):
        (self.package / "package.json").unlink()
        self.rejected()
        self.assertFalse(self.destination.exists())

    def test_tampered_asset_is_rejected_even_with_valid_manifest_anchor(self):
        target = self.package / "models/reranker/model.safetensors"
        self.write(
            self.package,
            str(target.relative_to(self.package)),
            b"x" * target.stat().st_size,
        )
        self.rejected("asset_digest_mismatch")
        self.assertFalse(self.destination.exists())

    def test_symlink_and_hardlink_assets_are_not_followed(self):
        target = self.package / "models/reranker/model.safetensors"
        raw = target.read_bytes()
        outside = self.write(self.root, "outside-weights", raw)
        target.unlink()
        target.symlink_to(outside)
        self.rejected("asset_unsafe")
        target.unlink()
        os.link(outside, target)
        self.rejected("asset_unsafe")
        self.assertEqual(outside.read_bytes(), raw)
        self.assertFalse(self.destination.exists())

    def test_nonprivate_file_and_directory_modes_are_rejected(self):
        target = self.package / "models/reranker/model.safetensors"
        target.chmod(0o644)
        self.rejected("asset_unsafe")
        target.chmod(0o600)
        target.parent.chmod(0o750)
        self.rejected()
        self.assertFalse(self.destination.exists())

    def test_checksums_cannot_add_duplicate_records(self):
        target = self.package / "SHA256SUMS"
        target.write_bytes(
            target.read_bytes()
            + target.read_bytes().splitlines(keepends=True)[0]
        )
        self.rejected("checksums_invalid")
        self.assertFalse(self.destination.exists())

    def test_archive_content_is_verified_beyond_its_outer_digest(self):
        self.docker.corrupt_layer = True
        self.make_archive()
        self.manifest["image_archive"].update(
            record((self.package / "images.tar").read_bytes())
        )
        self.publish_manifest()
        self.rejected("archive_invalid")
        self.assertFalse(self.destination.exists())

    def replace_web_config(self, **changes):
        """Re-save the classic archive with a changed web config and ID."""
        entry = self.manifest["images"]["web"]
        config = json.loads(self.docker.configs.pop(entry["image_id"]))
        del self.docker.images[entry["image_id"]]
        config.update(changes)
        raw = private_io.canonical(config)
        entry["image_id"] = "sha256:" + record(raw)["sha256"]
        self.docker.configs[entry["image_id"]] = raw
        self.docker.images[entry["image_id"]] = {}
        self.make_archive()
        self.manifest["image_archive"].update(
            record((self.package / "images.tar").read_bytes())
        )

    def test_classic_archive_identity_matches_the_manifest_images(self):
        descriptor = os.open(self.package / "images.tar", os.O_RDONLY)
        try:
            self.assertEqual(
                "docker-save-classic",
                image_archive.check_archive(
                    descriptor, self.manifest["images"]
                ),
            )
        finally:
            os.close(descriptor)

    def test_reanchored_classic_archive_identity_mismatch_is_rejected(self):
        self.manifest["images"]["web"]["image_environment_sha256"] = "0" * 64
        self.publish_manifest()
        self.rejected("archive_invalid")
        self.assertFalse(self.destination.exists())

        for label, changes in (
            ("architecture", {"architecture": "arm64"}),
            ("os", {"os": "windows"}),
        ):
            with self.subTest(change=label):
                self.manifest["images"]["web"]["image_environment_sha256"] = (
                    record(private_io.canonical({"PATH": "/usr/bin"}))[
                        "sha256"
                    ]
                )
                self.replace_web_config(
                    **{"architecture": "amd64", "os": "linux", **changes}
                )
                self.publish_manifest()
                self.rejected("archive_invalid")
                self.assertFalse(self.destination.exists())

    def test_real_ollama_pin_validation_rejects_reanchored_bad_manifest(self):
        name = next(
            name
            for name in self.models["api"]
            if name.startswith("manifests/")
        )
        raw = b'{"schemaVersion":0}'
        self.write(self.package, "models/api/" + name, raw)
        self.manifest["models"]["files"]["api"][name] = record(raw)
        self.publish_manifest()
        self.rejected("models_invalid")
        self.assertFalse(self.destination.exists())

    def test_metadata_semantics_are_checked_after_outer_hashes(self):
        name = ARTIFACT_NAMES[0]
        raw = b"not a gzip metadata artifact"
        self.write(self.package, "metadata/" + name, raw)
        self.manifest["metadata"]["files"][name] = record(raw)
        self.publish_manifest()
        self.rejected("metadata_invalid")
        self.assertTrue(self.destination.exists())
        self.assertFalse((self.destination / "source").exists())

    def test_late_source_failure_preserves_partial_output(
        self,
    ):
        def fail(*_args):
            raise ValueError("private-subprocess-output-sentinel")

        self.rejected("source_restore_failed", source_restorer=fail)
        self.assertTrue(self.destination.exists())
        self.assertTrue((self.destination / "metadata").exists())
        self.rejected("destination_exists")

    def test_child_restore_report_is_closed_before_proof_or_publication(self):
        original = product_restore._restore_source
        for variant in (
            "extra",
            "missing_count",
            "missing_flag",
            "bool_count",
            "error",
        ):
            with self.subTest(variant=variant):
                self.destination = self.root / ("restore-child-" + variant)

                def changed(package, revision, destination):
                    if variant == "error":
                        raise product_restore.ProductRestoreError(
                            "product_restore_anchors_invalid"
                        )
                    result = original(package, revision, destination)
                    if variant == "extra":
                        result["extra"] = False
                    elif variant == "missing_count":
                        result.pop("tracked_file_count")
                    elif variant == "missing_flag":
                        result.pop("digests_verified")
                    else:
                        result["tracked_file_count"] = True
                    return result

                with mock.patch.object(
                    product_restore,
                    "_source_proof",
                    wraps=product_restore._source_proof,
                ) as proof:
                    self.rejected(
                        "source_restore_failed", source_restorer=changed
                    )
                proof.assert_not_called()
                self.assertTrue(self.destination.exists())

    def test_source_hash_claim_must_match_packaged_committed_policy(self):
        self.manifest["images"]["web"]["source_sha256"] = "f" * 64
        self.publish_manifest()
        self.rejected("source_closure_invalid")
        self.assertTrue((self.destination / "source/.git").exists())

    def test_metadata_closure_hashes_git_blobs_without_importing_digest_code(
        self,
    ):
        guard = """
import sys
class RejectBuilder:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "search.catalog.build.identity":
            raise RuntimeError("packaged_digest_code_must_not_execute")
sys.meta_path.insert(0, RejectBuilder())
"""
        proof = product_restore._python(
            [
                "-c",
                guard + product_restore.SOURCE_PROOF,
                self.repo,
                self.package,
                self.anchor,
                self.revision,
            ],
            timeout=300,
        )
        self.assertEqual(
            proof["metadata_builder_sha256"], identity.source_digest()
        )
        self.assertEqual(proof["catalog_revision"], self.catalog_revision)

    def test_dependency_mutation_after_source_restore_prevents_receipt(self):
        def mutate(package, revision, destination):
            result = product_restore._restore_source(
                package, revision, destination
            )
            target = self.package / "models/reranker/model.safetensors"
            target.write_bytes(b"x" * target.stat().st_size)
            return result

        self.rejected("dependency_changed", source_restorer=mutate)
        self.assertTrue((self.destination / "source/.git").exists())

    def test_source_mutation_after_historical_proof_prevents_receipt(self):
        original = product_restore._source_proof

        def mutate(source, *arguments):
            result = original(source, *arguments)
            (source / "README.md").write_bytes(b"Late tracked source drift.\n")
            return result

        with mock.patch.object(
            product_restore, "_source_proof", side_effect=mutate
        ):
            self.rejected()
        self.assertTrue((self.destination / "source/.git").exists())

    def test_sealed_metadata_mutation_after_proof_prevents_receipt(self):
        original = product_restore._source_proof

        def mutate(*arguments):
            result = original(*arguments)
            target = (
                self.destination
                / "metadata"
                / ("sha256-" + self.metadata["bundle_id"])
                / ARTIFACT_NAMES[0]
            )
            target.chmod(0o600)
            target.write_bytes(b"x" * target.stat().st_size)
            target.chmod(0o400)
            return result

        with mock.patch.object(
            product_restore, "_source_proof", side_effect=mutate
        ):
            self.rejected("dependency_changed")

    def test_publication_failure_never_claims_completed_restore(self):
        with mock.patch.object(
            private_io,
            "write_json",
            side_effect=OSError("private-publication-output-sentinel"),
        ):
            self.rejected()
        self.assertTrue((self.destination / "source/.git").exists())

    def test_linked_package_directory_is_not_followed(self):
        target = self.package / "models/reranker"
        outside = self.root / "outside-reranker"
        target.rename(outside)
        target.symlink_to(outside, target_is_directory=True)
        self.rejected()
        self.assertEqual(
            (outside / "model.safetensors").read_bytes(),
            b"small fixed reranker weights",
        )
        self.assertFalse(self.destination.exists())

    def test_fifo_asset_is_rejected_without_opening_or_blocking(self):
        target = self.package / "models/reranker/model.safetensors"
        target.unlink()
        os.mkfifo(target, 0o600)
        with mock.patch.object(
            product_restore, "_open_asset", wraps=product_restore._open_asset
        ) as opened:
            self.rejected("asset_unsafe")
        opened.assert_not_called()
        self.assertFalse(self.destination.exists())

    def test_archive_replacement_between_hash_and_parser_is_rejected(self):
        original = product_restore._open_asset
        archive = self.package / "images.tar"
        opened = 0

        def replace(root_fd, name):
            nonlocal opened
            if name == "images.tar":
                opened += 1
                if opened == 2:
                    raw = archive.read_bytes()
                    archive.rename(self.root / "original-images.tar")
                    self.write(self.package, "images.tar", raw)
            return original(root_fd, name)

        with (
            mock.patch.object(
                product_restore, "_open_asset", side_effect=replace
            ),
            mock.patch.object(
                image_archive,
                "inspect_archive",
                wraps=image_archive.inspect_archive,
            ) as parsed,
        ):
            self.rejected("dependency_changed")
        parsed.assert_not_called()
        self.assertEqual(opened, 2)
        self.assertFalse(self.destination.exists())

    def test_parser_identity_drift_closes_fds_before_destination_creation(
        self,
    ):
        original = image_archive.inspect_archive
        archive = self.package / "images.tar"
        for parser_error, code in (
            (False, "dependency_changed"),
            (True, "archive_invalid"),
        ):
            with self.subTest(parser_error=parser_error):
                self.destination = self.root / (
                    "restore-parser-" + str(parser_error)
                )
                observed = []

                def parse(descriptor, images):
                    package_fd = opened.call_args.args[0]
                    observed.append(
                        (descriptor, package_fd, len(closed.call_args_list))
                    )
                    self.assertFalse(self.destination.exists())
                    report = original(descriptor, images)
                    os.fstat(package_fd)
                    os.fchmod(descriptor, 0o400)
                    if parser_error:
                        raise ValueError("synthetic parser failure")
                    return report

                try:
                    with (
                        mock.patch.object(
                            product_restore,
                            "_open_asset",
                            wraps=product_restore._open_asset,
                        ) as opened,
                        mock.patch.object(
                            os, "close", wraps=os.close
                        ) as closed,
                        mock.patch.object(
                            image_archive, "inspect_archive", side_effect=parse
                        ),
                        mock.patch.object(
                            product_restore,
                            "_models",
                            wraps=product_restore._models,
                        ) as models,
                    ):
                        self.rejected(code)
                    self.assertEqual(1, len(observed))
                    descriptor, package_fd, start = observed[0]
                    closing = [
                        call.args[0] for call in closed.call_args_list[start:]
                    ]
                    self.assertEqual([descriptor, package_fd], closing[-2:])
                    self.assertEqual(1, closing.count(descriptor))
                    self.assertEqual(1, closing.count(package_fd))
                    for fd in (descriptor, package_fd):
                        with self.assertRaises(OSError):
                            os.fstat(fd)
                    models.assert_not_called()
                    self.assertFalse(self.destination.exists())
                finally:
                    archive.chmod(0o600)

    def test_existing_destination_and_package_overlap_are_rejected(self):
        self.destination.mkdir(mode=0o700)
        sentinel = self.write(
            self.destination, "keep", b"preserve existing output"
        )
        self.rejected("destination_exists")
        self.assertEqual(sentinel.read_bytes(), b"preserve existing output")
        self.rejected(
            "destination_unsafe", destination=self.package / "restored"
        )
        self.assertFalse((self.package / "restored").exists())

    def test_concurrent_destination_creation_is_never_adopted(self):
        original = product_restore._models
        sentinel = b"Concurrent owner output must be preserved.\n"

        def create(root, manifest):
            original(root, manifest)
            self.destination.mkdir(mode=0o700)
            self.write(self.destination, "sentinel", sentinel)

        with mock.patch.object(product_restore, "_models", side_effect=create):
            self.rejected("destination_exists")
        self.assertEqual(
            set(self.destination.iterdir()), {self.destination / "sentinel"}
        )
        self.assertEqual(
            (self.destination / "sentinel").read_bytes(), sentinel
        )

    def _source_layout(self, layout):
        legacy = "search/operations/deployment/product_package.py"
        prefix = "search/operations/deployment/payload/"
        original = self.git("show", self.catalog_revision + ":" + legacy)
        self.write(self.repo, legacy, original)
        for name in ("contract", "plan", "archive", "export"):
            (self.repo / (prefix + name + ".py")).unlink(missing_ok=True)
        if layout != "mixed":
            (self.repo / legacy).unlink()
        if layout != "unknown":
            self.write(self.repo, prefix + "__init__.py", b'"""Payload."""\n')
            self.write(
                self.repo,
                prefix + "contract.py",
                b"MAX_RECORD_BYTES = 1024**2\n",
            )
            self.write(
                self.repo,
                prefix + "plan.py",
                (
                    "CATALOG_ROLES = " + repr(package_plan.CATALOG_ROLES)
                ).encode(),
            )
            if layout != "partial":
                for name in ("archive", "export"):
                    self.write(self.repo, prefix + name + ".py", b"\n")
        self.revision = self.commit()
        self.source_tree = (
            self.git("rev-parse", "HEAD^{tree}").decode().strip()
        )
        source = self.package / "source"
        for path in source.iterdir():
            path.unlink()
        archive, bundle, revision = package_plan.source_names(self.revision)[
            :-1
        ]
        self.git(
            "archive",
            "--format=tar.gz",
            "--prefix=depositar-ai/",
            "--output=" + str(source / archive),
            self.revision,
        )
        self.git("bundle", "create", source / bundle, "HEAD")
        self.write(source, revision, (self.revision + "\n").encode())
        for name in (archive, bundle):
            (source / name).chmod(0o600)
        self.write(
            source,
            "SHA256SUMS",
            "".join(
                record((source / name).read_bytes())["sha256"]
                + "  "
                + name
                + "\n"
                for name in (archive, bundle, revision)
            ).encode(),
        )
        self._package_fixture()

    def test_canonical_packaged_policy_survives_real_child_restore(self):
        self._source_layout("canonical")
        result = self.restore()
        self.assertEqual(result["status"], "package_restored")
        self.assertEqual(result["source_tree"], self.source_tree)
        self.assertTrue(result["source_closures_verified"])

    def test_unknown_partial_and_mixed_source_layouts_are_rejected(self):
        for layout in ("unknown", "partial", "mixed"):
            with self.subTest(layout=layout):
                self._source_layout(layout)
                self.destination = self.root / ("restore-" + layout)
                self.rejected("source_closure_invalid")


if __name__ == "__main__":
    unittest.main()
