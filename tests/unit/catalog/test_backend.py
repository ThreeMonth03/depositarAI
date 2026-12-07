"""Isolated catalog preparation uses sealed sources and no running services."""

from __future__ import annotations

import copy
import ast
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.catalog.build import builder
from search.catalog.errors import CatalogError
from search.operations import lifecycle, model_volume
from search.operations.catalog import backend, commands, execution
from search.operations.config import (
    GPUConfig,
    ModelDigests,
    ProductConfig,
    model_volume_name,
)
from search.operations.deployment import cutover
from search.operations.state import locked_state
from tests.test_validate_catalog_compose import (
    CATALOG_ROOT,
    RUNTIME_GID,
    RUNTIME_UID,
    valid_config,
)
from tests.unit.operations.test_metadata_sync import dataset


ROOT = Path(__file__).resolve().parents[3]
REVISION = "a" * 40
HASH_IMAGE_ID = "sha256:" + "c" * 64
RECEIPT_WRITE_REVISIONS = (
    "1c17aed5fff5dee19c76aa952519f11d34a70f37",
    "cbc99f97187bd7aefddff59db24fa67f1525cc2d",
)


def adapted_config(data_root, project):
    original = valid_config()
    raw = json.dumps(original)
    raw = raw.replace(CATALOG_ROOT, str(data_root))
    raw = raw.replace(
        f"{RUNTIME_UID}:{RUNTIME_GID}", f"{os.geteuid()}:{os.getegid()}"
    )
    raw = raw.replace(f"uid={RUNTIME_UID}", f"uid={os.geteuid()}")
    raw = raw.replace(f"gid={RUNTIME_GID}", f"gid={os.getegid()}")
    config = json.loads(raw)
    config["name"] = project
    config["volumes"]["catalog-index"]["name"] = project + "-index"
    config["networks"]["search_backend"]["name"] = project + "_search_backend"
    config["networks"]["search_backend"]["attachable"] = False
    config["networks"]["search_backend"]["ipam"] = {}
    for name, value in config["secrets"].items():
        value["name"] = project + "_" + name
    return config


class CatalogBackendTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-backend-test-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        roots = {}
        for name in (
            "state",
            "api-models",
            "embedding-models",
            "reranker-models",
        ):
            roots[name] = self.root / name
            roots[name].mkdir(mode=0o700)
        uuids = tuple(
            f"GPU-0000000{i}-0000-4000-8000-000000000001" for i in range(4)
        )
        self.config = ProductConfig(
            2,
            roots["state"],
            roots["api-models"],
            roots["embedding-models"],
            roots["reranker-models"],
            GPUConfig(uuids[0], (uuids[1], uuids[2]), uuids[3]),
        )
        source = self.root / "snapshot.jsonl"
        source.write_text(json.dumps(dataset()) + "\n")
        bundles = self.root / "bundles"
        bundles.mkdir(mode=0o700)
        self.bundle = builder.build_bundle(source, bundles)
        self.calls = []
        self.compose_mutation = None
        self.fail_bootstrap = False
        self.fail_hash_build = False
        self.hash_metadata_mutation = None
        self.hash_context_mutation = False
        self.dirty_source = None
        self.original_sources = {}
        self.missing_history = False
        self.missing_origin_files = set()
        self.unreadable_origin_files = set()

    def runner(self, argv, *, timeout):
        self.calls.append((argv, timeout))
        handlers = (
            (argv[:1] == ["git"], self.run_git),
            (argv[:1] == ["bash"], self.run_bootstrap),
            (argv[:2] == ["docker", "build"], self.run_hash_build),
            (argv[:3] == ["docker", "image", "inspect"], self.run_inspect),
            (argv[:2] == ["docker", "compose"], self.run_compose_config),
        )
        for matches, handler in handlers:
            if matches:
                return handler(argv, timeout)
        self.fail("unexpected runtime command: " + repr(argv))

    def run_git(self, argv, timeout):
        if "ls-tree" in argv:
            return self.run_git_tree(argv)
        revision, relative = argv[-1].split(":", 1)
        if self.missing_history and revision == REVISION:
            return subprocess.CompletedProcess(
                argv, 1, "", "missing old object"
            )
        if revision == REVISION and relative in self.unreadable_origin_files:
            return subprocess.CompletedProcess(
                argv, 1, "", "unreadable old blob"
            )
        content = self.original_sources.get(
            (revision, relative), (ROOT / relative).read_text()
        )
        if relative == self.dirty_source:
            content += "\n# Not committed\n"
        return subprocess.CompletedProcess(argv, 0, content, "")

    def run_git_tree(self, argv):
        if self.missing_history:
            return subprocess.CompletedProcess(argv, 1, "", "missing old tree")
        paths = (
            *backend.STAGED_FILES,
            *backend.BUILD_FILES,
            *backend.DATA_FILES,
        )
        listing = "\0".join(
            p for p in paths if p not in self.missing_origin_files
        )
        return subprocess.CompletedProcess(argv, 0, listing + "\0", "")

    def run_bootstrap(self, argv, timeout):
        receipt = json.loads(
            (Path(argv[3]).parents[2] / "hash-image.json").read_text()
        )
        self.assertEqual(argv[7], receipt["reference"])
        self.assertEqual(argv[9], receipt["image_id"])
        if self.fail_bootstrap:
            return subprocess.CompletedProcess(argv, 1, "", "private failure")
        self.assertEqual("--isolated-project", argv[4])
        tooling = Path(argv[3]).parents[1]
        values = dict(
            line.split("=", 1)
            for line in (tooling / ".env.catalog").read_text().splitlines()
            if line and not line.startswith("#")
        )
        self.assertEqual(argv[5], values["COMPOSE_PROJECT_NAME"])
        self.assertEqual("--hash-image", argv[6])
        self.assertRegex(
            argv[7], r"\Adepositar-opensearch-search-hash:[0-9a-f]{40}\Z"
        )
        self.assertEqual(argv[5].rsplit("-", 1)[1], argv[7].split(":")[1][:12])
        model_option = (
            []
            if self.config.model_volume is None
            else ["--external-model-volume"]
        )
        self.assertEqual(
            ["--hash-image-id", HASH_IMAGE_ID, *model_option], argv[8:]
        )
        self.write_bootstrap_data(Path(values["SEARCH_CATALOG_DATA_ROOT"]))
        return subprocess.CompletedProcess(argv, 0, "isolated bootstrap\n", "")

    def write_bootstrap_data(self, data):
        data.mkdir(mode=0o700)
        for name in ("state", "secrets", "opensearch", "opensearch/config"):
            (data / name).mkdir(mode=0o700)
        (data / "state/operations.lock").touch(mode=0o600)
        for number, name in enumerate(backend.SECRET_NAMES, 1):
            secret = data / "secrets" / name
            secret.write_text(
                str(number) * (32 if name == "fess_app_cipher_key" else 64)
                + "\n"
            )
            secret.chmod(0o600)
        for name in (*backend.SECURITY_FILES, "security-material.sha256"):
            target = data / "opensearch/config" / name
            target.write_text(
                "nonsecret fake bootstrap material: " + name + "\n"
            )
            target.chmod(0o600 if name.endswith(".sha256") else 0o400)

    def run_hash_build(self, argv, timeout):
        self.assertEqual(300, timeout)
        self.assertIn("--network=none", argv)
        self.assertIn("--pull=false", argv)
        context = Path(argv[-1])
        self.assertEqual(
            str(context / "Dockerfile"), argv[argv.index("--file") + 1]
        )
        self.assertEqual(
            "OPENSEARCH_BASE_IMAGE=" + backend.APPROVED_OPENSEARCH_BASE,
            argv[argv.index("--build-arg") + 1],
        )
        self.assertEqual("tooling", context.parents[2].name)
        for name in (
            "Dockerfile",
            ".dockerignore",
            "opensearch_healthcheck.py",
        ):
            self.assertEqual(
                (ROOT / "deploy/docker/opensearch" / name).read_bytes(),
                (context / name).read_bytes(),
            )
        if self.hash_context_mutation:
            (context / "Dockerfile").write_text("unsealed build source\n")
        return subprocess.CompletedProcess(
            argv, int(self.fail_hash_build), "", "private build failure"
        )

    def run_inspect(self, argv, timeout):
        revision = argv[-1].split(":", 1)[1]
        metadata = {"id": HASH_IMAGE_ID, "revision": revision}
        if self.hash_metadata_mutation:
            self.hash_metadata_mutation(metadata)
        return subprocess.CompletedProcess(argv, 0, json.dumps(metadata), "")

    def run_compose_config(self, argv, timeout):
        self.assertEqual(["config", "--format", "json"], argv[-3:])
        env = Path(argv[argv.index("--env-file") + 1])
        project = argv[argv.index("--project-name") + 1]
        config = adapted_config(env.parent.parent / "data", project)
        if self.compose_mutation:
            self.compose_mutation(config)
        return subprocess.CompletedProcess(argv, 0, json.dumps(config), "")

    def prepare(self, **options):
        return backend.prepare(
            self.config,
            repo_root=ROOT,
            bundle_path=Path(self.bundle["bundle_path"]),
            manifest_sha256=self.bundle["manifest_sha256"],
            revision=options.pop("revision", REVISION),
            runner=self.runner,
            **options,
        )

    def test_prepares_sealed_cpu_slot_without_starting_or_switching(self):
        result = self.prepare()
        name = self.bundle["bundle_id"][:12] + "-" + REVISION[:12]
        self.assertEqual("depositar-ai-catalog-" + name, result["project"])
        self.assertEqual(
            self.config.state_root / "catalogs" / name,
            Path(result["work_root"]),
        )
        self.assertEqual(
            (1, "prepared", 1),
            (
                result["schema_version"],
                result["status"],
                result["document_count"],
            ),
        )
        self.assertEqual(
            result,
            json.loads((Path(result["work_root"]) / "plan.json").read_text()),
        )
        self.assertEqual(
            set((*backend.STAGED_FILES, *backend.BUILD_FILES)),
            set(result["source_sha256"]),
        )
        compose = json.loads(Path(result["compose_file"]).read_text())
        self.assertTrue(compose["networks"]["search_backend"]["internal"])
        self.assertFalse((self.config.state_root / "active.json").exists())
        self.assertEqual(1, sum(argv[0] == "bash" for argv, _ in self.calls))
        self.assertEqual(3, sum(argv[0] == "docker" for argv, _ in self.calls))
        self.assertEqual(
            900,
            next(timeout for argv, timeout in self.calls if argv[0] == "bash"),
        )
        for name in (*backend.STAGED_FILES, *backend.BUILD_FILES):
            staged = Path(result["tooling_root"]) / name
            self.assertEqual((ROOT / name).read_bytes(), staged.read_bytes())
            self.assertEqual(0o600, staged.stat().st_mode & 0o777)

    def test_repeat_verifies_sealed_plan_without_bootstrap_or_render(self):
        first = self.prepare()
        self.calls.clear()
        self.assertEqual(first, self.prepare())
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_seals_one_external_index_without_creating_a_volume(self):
        with patch.object(Path, "home", return_value=self.root):
            plan = self.prepare()
            self.calls.clear()
            self.assertEqual(plan, self.prepare())
        compose = json.loads(Path(plan["compose_file"]).read_text())
        self.assertEqual(
            {
                "catalog-index": {
                    "name": plan["project"] + "-index",
                    "external": True,
                }
            },
            compose["volumes"],
        )
        mount = next(
            value
            for value in compose["services"]["opensearch-search"]["volumes"]
            if value["target"] == "/usr/share/opensearch/data"
        )
        self.assertEqual(
            {
                "type": "volume",
                "source": "catalog-index",
                "target": "/usr/share/opensearch/data",
                "volume": {"nocopy": True},
            },
            mount,
        )
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))
        self.assertFalse((Path(plan["work_root"]) / "volume.json").exists())
        self.config = replace(
            self.config, schema_version=1, catalog_storage="bind"
        )
        with self.assertRaises(ValueError):
            self.prepare()

    def test_rejects_changed_bootstrap_index_volume(self):
        def change_data_mount(compose):
            mount = next(
                value
                for value in compose["services"]["opensearch-search"][
                    "volumes"
                ]
                if value["target"] == "/usr/share/opensearch/data"
            )
            mount["source"] = "/etc/opensearch/data"

        self.compose_mutation = change_data_mount
        with self.assertRaises(ValueError):
            self.prepare()

    def test_hash_receipt_seals_sources_and_build_identity(
        self,
    ):
        prepared = self.prepare()
        receipt = Path(prepared["work_root"]) / "hash-image.json"
        sources = (
            "deploy/docker/opensearch/Dockerfile",
            "deploy/docker/opensearch/.dockerignore",
            "deploy/docker/opensearch/opensearch_healthcheck.py",
        )
        self.assertEqual(
            {
                "image_id": HASH_IMAGE_ID,
                "reference": "depositar-opensearch-search-hash:" + REVISION,
                "revision": REVISION,
                "base": backend.APPROVED_OPENSEARCH_BASE,
                "sources": {
                    name: hashlib.sha256(
                        (ROOT / name).read_bytes()
                    ).hexdigest()
                    for name in sources
                },
            },
            json.loads(receipt.read_text()),
        )
        self.assertEqual(0o600, receipt.stat().st_mode & 0o777)

    def test_loading_legacy_slot_does_not_fabricate_hash_image_receipt(self):
        prepared = self.prepare()
        receipt = Path(prepared["work_root"]) / "hash-image.json"
        receipt.unlink()
        self.calls.clear()
        self.assertEqual(prepared, self.load_prepared())
        self.assertEqual(prepared, self.prepare())
        self.assertFalse(receipt.exists())
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def load_prepared(self):
        return backend.load_prepared(
            self.config,
            repo_root=ROOT,
            bundle_path=Path(self.bundle["bundle_path"]),
            manifest_sha256=self.bundle["manifest_sha256"],
            revision=REVISION,
            runner=self.runner,
        )

    def test_readonly_load_never_creates_a_missing_slot(self):
        with self.assertRaisesRegex(commands.BackendError, "must be prepared"):
            self.load_prepared()
        self.assertFalse((self.config.state_root / "catalogs").exists())
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_readonly_load_reuses_exact_repeat_validation(self):
        prepared = self.prepare()
        self.calls.clear()
        self.assertEqual(prepared, self.load_prepared())
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))
        staged = Path(prepared["tooling_root"]) / backend.STAGED_FILES[0]
        staged.write_bytes(staged.read_bytes() + b"# unsealed\n")
        with self.assertRaisesRegex(commands.BackendError, "source changed"):
            self.load_prepared()

    def test_update_context_probes_and_removes_helper_under_catalog_lock(self):
        digests = ModelDigests(*(["1" * 64] * 3))
        self.config = replace(
            self.config,
            model_volume=model_volume_name(digests),
            model_digests=digests,
        )
        with locked_state(self.config, create=True, inspect_models=False):
            pass
        with patch.object(model_volume, "admit", return_value={}):
            plan = self.prepare()
        catalog = {"data": Path(plan["data_root"])}
        runner = SimpleNamespace(
            repo=ROOT, catalog=self.runner, deadline=time.monotonic() + 60
        )
        checks = cutover._Checks({"checks": {}}, preserve=True)
        calls = []

        def docker(argv, _deadline):
            with self.assertRaises(BlockingIOError):
                with execution.operation_lock(catalog):
                    self.fail("catalog probe ran without its lock")
            calls.append(argv)
            result = b'{"status":"verified"}' if argv[0] == "start" else b""
            return subprocess.CompletedProcess(argv, 0, result, b"")

        with (
            locked_state(self.config, inspect_models=False) as store,
            ExitStack() as stack,
            patch.object(lifecycle, "_candidate", return_value=plan),
            patch.object(
                execution, "require_clean_revision", return_value=REVISION
            ),
            patch.object(
                model_volume, "_inspect", return_value={"CreatedAt": "fixture"}
            ),
            patch.object(model_volume, "_call", side_effect=docker),
        ):
            store.write("index-candidate.json", plan)
            context, verify_lock = lifecycle._checked_update_context(
                self.config, store, REVISION, runner, checks, stack
            )
            self.assertEqual(plan, context["plan"])
            verify_lock()
        create, start, remove = calls
        self.assertIn("NVIDIA_VISIBLE_DEVICES=void", create)
        self.assertEqual("embedding-pins", create[-2])
        self.assertEqual(["start", "--attach", create[2]], start)
        self.assertEqual(["container", "rm", "--force", create[2]], remove)

    def test_readonly_load_cannot_reuse_a_quarantined_slot(self):
        self.fail_bootstrap = True
        with self.assertRaises(commands.BackendError):
            self.prepare()
        self.calls.clear()
        with self.assertRaisesRegex(commands.BackendError, "quarantined"):
            self.load_prepared()
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_repeat_detects_valid_hex_secret_changed_with_unchanged_manifest(
        self,
    ):
        result = self.prepare()
        directory = Path(result["data_root"])
        manifest = directory / "opensearch/config/security-material.sha256"
        original_manifest = manifest.read_bytes()
        secret = directory / "secrets/fess_initial_admin_password"
        secret.write_text("f" * 64 + "\n")
        with self.assertRaisesRegex(
            commands.BackendError, "security material digest mismatch"
        ):
            self.load_prepared()
        self.assertEqual(original_manifest, manifest.read_bytes())
        self.assertNotIn(
            "f" * 64, (Path(result["work_root"]) / "plan.json").read_text()
        )

    def test_repeat_detects_static_security_file_byte_replacement(self):
        result = self.prepare()
        path = (
            Path(result["data_root"]) / "opensearch/config/roles_mapping.yml"
        )
        path.chmod(0o600)
        path.write_text("different role bindings\n")
        path.chmod(0o400)
        with self.assertRaisesRegex(
            commands.BackendError, "security material digest mismatch"
        ):
            self.load_prepared()

    def test_security_material_fifo_symlink_and_extra_entries_fail_closed(
        self,
    ):
        result = self.prepare()
        data = Path(result["data_root"])
        path = data / "opensearch/config/node.pem"
        raw = path.read_bytes()
        path.unlink()
        os.mkfifo(path, 0o400)
        with self.assertRaisesRegex(
            commands.BackendError, "security material is unsafe"
        ):
            self.load_prepared()
        path.unlink()
        path.symlink_to(data / "opensearch/config/root-ca.pem")
        with self.assertRaisesRegex(
            commands.BackendError, "security material is unsafe"
        ):
            self.load_prepared()
        path.unlink()
        path.write_bytes(raw)
        path.chmod(0o400)
        extra = data / "secrets/unexpected"
        extra.write_text("not a reviewed secret\n")
        extra.chmod(0o600)
        with self.assertRaisesRegex(
            commands.BackendError, "security material is unsafe"
        ):
            self.load_prepared()

    def test_new_revision_uses_a_different_slot_and_project(self):
        first = self.prepare()
        second = self.prepare(revision="b" * 40)
        self.assertNotEqual(first["project"], second["project"])
        self.assertNotEqual(first["work_root"], second["work_root"])
        self.assertTrue(Path(first["compose_file"]).exists())

    def complete_hint(self, plan):
        """Selection fixture only; runtime/vector authority is tested
        separately."""
        root = Path(plan["work_root"])
        backend._write_file(root / "runtime.json", b"{}\n")
        vectors = root / "vector-operations"
        vectors.mkdir(mode=0o700)
        backend._write_file(vectors / "recipe.json", b"{}\n")
        run = vectors / ("1" * 32)
        run.mkdir(mode=0o700)
        (run / "events").mkdir(mode=0o700)
        for name in ("started.json", "container.json"):
            backend._write_file(run / name, b"{}\n")
        backend._write_file(
            run / "complete.json",
            json.dumps(
                {
                    "result": {
                        "status": "complete-clean",
                        "done_count": plan["document_count"],
                        "pending_count": 0,
                    }
                }
            ).encode(),
        )

    def test_complete_catalog_survives_unrelated_commit_without_docker(
        self,
    ):
        first = self.prepare()
        self.complete_hint(first)
        plan_path = Path(first["work_root"]) / "plan.json"
        before = plan_path.read_bytes()
        self.calls.clear()
        second = self.prepare(revision="b" * 40)
        self.assertEqual(first, second)
        self.assertEqual(before, plan_path.read_bytes())
        self.assertEqual(REVISION, second["revision"])
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))
        self.assertEqual(
            1, len(list((self.config.state_root / "catalogs").iterdir()))
        )

    def test_query_and_storage_changes_keep_catalog_and_original_provenance(
        self,
    ):
        first = self.prepare()
        self.complete_hint(first)
        plan_path = Path(first["work_root"]) / "plan.json"
        before = plan_path.read_bytes()
        for relative in (
            "search/api/retrieval/index.py",
            "search/api/retrieval/pipeline.py",
            "search/api/retrieval/query.py",
            "search/operations/catalog/volumes.py",
            "search/operations/catalog/volume_policy.py",
        ):
            with self.subTest(relative=relative):
                self.original_sources.clear()
                self.original_sources[(REVISION, relative)] = (
                    ROOT / relative
                ).read_text() + "\n# Different storage lifecycle helper\n"
                self.calls.clear()
                loaded = backend.load_prepared(
                    self.config,
                    repo_root=ROOT,
                    bundle_path=Path(first["bundle_path"]),
                    manifest_sha256=first["manifest_sha256"],
                    revision="b" * 40,
                    runner=self.runner,
                )
                self.assertEqual(first, loaded)
                self.assertEqual(REVISION, loaded["revision"])
                self.assertEqual(before, plan_path.read_bytes())
                self.assertTrue(
                    all(argv[0] == "git" for argv, _ in self.calls)
                )
                self.assertEqual(
                    1,
                    len(list((self.config.state_root / "catalogs").iterdir())),
                )

    def test_auto_selection_skips_partial_slots_and_keeps_current_partial_slot(
        self,
    ):
        first = self.prepare()
        complete = self.prepare(revision="c" * 40)
        self.complete_hint(complete)
        self.calls.clear()
        self.assertEqual(complete, self.prepare(revision="b" * 40))
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))
        current = self.prepare(revision="b" * 40, catalog_revision="b" * 40)
        self.assertNotEqual(first["work_root"], current["work_root"])
        self.assertNotEqual(complete["work_root"], current["work_root"])
        self.calls.clear()
        self.assertEqual(current, self.prepare(revision="b" * 40))
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_data_closure_covers_every_importer_image_source(self):
        from search.operations.catalog.administration import ADMIN_FILES

        self.assertLessEqual(set(ADMIN_FILES), set(backend.DATA_FILES))

    def test_new_checkout_reuses_completed_catalog_compose(
        self,
    ):
        first = self.prepare()
        self.complete_hint(first)
        relocated = self.root / "new-checkout"
        relocated.mkdir(mode=0o700)
        for relative in (
            *backend.STAGED_FILES,
            *backend.BUILD_FILES,
            *backend.DATA_FILES,
        ):
            path = relocated / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / relative).read_bytes())
        compose_path = Path(first["compose_file"])
        before = compose_path.read_bytes()
        self.calls.clear()
        loaded = backend.load_prepared(
            self.config,
            repo_root=relocated,
            bundle_path=Path(first["bundle_path"]),
            manifest_sha256=first["manifest_sha256"],
            revision="b" * 40,
            runner=self.runner,
        )
        self.assertEqual(first, loaded)
        self.assertEqual(before, compose_path.read_bytes())
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_retained_compose_build_root_must_be_normalized_and_coherent(self):
        first = self.prepare()
        compose = json.loads(Path(first["compose_file"]).read_text())
        arguments = dict(
            repo_root=ROOT,
            data_root=Path(first["data_root"]),
            project=first["project"],
            uid=os.geteuid(),
            gid=os.getegid(),
            policy_source=(
                ROOT / "scripts/validate_catalog_compose.py"
            ).read_bytes(),
        )
        for path in ("relative", "/tmp/source/../other", "/tmp//source", True):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(commands.BackendError, "build root"),
            ):
                backend.validate_compose(
                    compose, **arguments, sealed_build_root=path
                )
        changed = copy.deepcopy(compose)
        changed["services"]["opensearch-search"]["build"]["context"] = (
            "/different"
        )
        with self.assertRaisesRegex(ValueError, "build context changed"):
            backend.validate_compose(
                changed, **arguments, sealed_build_root=str(ROOT)
            )

    def test_data_model_mapping_or_image_change_misses_the_old_catalog(self):
        for relative in (
            "search/catalog/bundle.py",
            "search/catalog/embedding.py",
            "search/operations/catalog/projection.py",
            "search/operations/catalog/administration.py",
            "search/operations/catalog/backend.py",
            "search/operations/metadata/storage.py",
            "deploy/docker/fess/Dockerfile",
            "deploy/compose/compose.catalog.yaml",
        ):
            with self.subTest(relative=relative):
                # Restore a new empty state root for each independent recipe.
                with tempfile.TemporaryDirectory(dir=self.root) as directory:
                    config = self.config
                    self.config = ProductConfig(
                        **{**config.__dict__, "state_root": Path(directory)}
                    )
                    try:
                        first = self.prepare()
                        self.complete_hint(first)
                        self.original_sources[(REVISION, relative)] = (
                            ROOT / relative
                        ).read_text() + "\n# Different original recipe\n"
                        second = self.prepare(revision="b" * 40)
                        self.assertNotEqual(
                            first["project"], second["project"]
                        )
                    finally:
                        self.config = config
                        self.original_sources.clear()

    def test_explicit_origin_can_prepare_a_fresh_compatible_package_slot(self):
        result = self.prepare(revision="b" * 40, catalog_revision=REVISION)
        self.assertEqual(REVISION, result["revision"])
        self.assertTrue(result["project"].endswith(REVISION[:12]))
        self.assertEqual(
            result, self.prepare(revision="b" * 40, catalog_revision=REVISION)
        )

    def test_vector_source_comment_change_requires_rebuild(self):
        relative = "search/operations/catalog/vectors.py"
        original = (ROOT / relative).read_text()
        self.original_sources[(REVISION, relative)] = (
            original + "\n# Vector orchestration comment\n"
        )
        with self.assertRaises(backend.IncompatibleCatalog):
            backend.validate_compatibility(
                {"revision": REVISION},
                repo_root=ROOT,
                revision="b" * 40,
                runner=self.runner,
            )

    def test_compatibility_returns_the_compared_inputs(self):
        first = self.prepare()
        self.assertIsNone(
            backend.validate_compatibility(
                first, repo_root=ROOT, revision=REVISION, runner=self.runner
            )
        )
        proof = backend.validate_compatibility(
            first, repo_root=ROOT, revision="b" * 40, runner=self.runner
        )
        self.assertEqual(
            (REVISION, "b" * 40),
            (proof["from_revision"], proof["to_revision"]),
        )
        inputs = {row["path"]: row for row in proof["inputs"]}
        self.assertEqual(
            list(
                (
                    *backend.STAGED_FILES,
                    *backend.BUILD_FILES,
                    *backend.DATA_FILES,
                )
            ),
            [row["path"] for row in proof["inputs"]],
        )
        self.assertEqual({"bytes"}, {row["mode"] for row in inputs.values()})
        bundle = "search/catalog/bundle.py"
        self.assertEqual(
            hashlib.sha256((ROOT / bundle).read_bytes()).hexdigest(),
            inputs[bundle]["sha256"],
        )

    def compare_private_io(self, original, current):
        relative = "search/operations/shared/private_io.py"
        revision = "b" * 40
        source = self.root / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(current)
        self.original_sources[(REVISION, relative)] = original.decode()
        self.original_sources[(revision, relative)] = current.decode()
        with patch.multiple(
            backend, STAGED_FILES=(), BUILD_FILES=(), DATA_FILES=(relative,)
        ):
            return backend.validate_compatibility(
                {"revision": REVISION},
                repo_root=self.root,
                revision=revision,
                runner=self.runner,
            )

    def test_historical_receipt_option_change_requires_rebuild(self):
        fixtures = Path(__file__).with_name("fixtures") / "private-io"
        original, current = (
            (fixtures / (revision + ".blob")).read_bytes()
            for revision in RECEIPT_WRITE_REVISIONS
        )
        with self.assertRaises(backend.IncompatibleCatalog):
            self.compare_private_io(original, current)

    def test_compose_serialization_change_requires_rebuild(self):
        relative = "search/operations/metadata/source.py"
        original = (ROOT / relative).read_text()
        changed = original.replace("sort_keys=True", "sort_keys=False", 1)
        self.assertNotEqual(original, changed)
        self.original_sources[(REVISION, relative)] = changed
        with self.assertRaises(backend.IncompatibleCatalog):
            backend.validate_compatibility(
                {"revision": REVISION},
                repo_root=ROOT,
                revision="b" * 40,
                runner=self.runner,
            )

    def test_git_blob_comparison_preserves_line_endings(self):
        relative = "recipe.py"
        source = self.root / relative

        def git(*arguments):
            return subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.test",
                    "-c",
                    "core.autocrlf=false",
                    *arguments,
                ],
                cwd=self.root,
                stderr=subprocess.PIPE,
            )

        git("init", "--quiet")
        revisions = []
        for raw in (b"x = 1\r\n", b"x = 1\n"):
            source.write_bytes(raw)
            git("add", "--", relative)
            git("commit", "--quiet", "-m", "Recipe fixture")
            revisions.append(git("rev-parse", "HEAD").decode().strip())

        with (
            patch.multiple(
                backend,
                STAGED_FILES=(),
                BUILD_FILES=(),
                DATA_FILES=(relative,),
            ),
            self.assertRaises(backend.IncompatibleCatalog),
        ):
            backend.validate_compatibility(
                {"revision": revisions[0]},
                repo_root=self.root,
                revision=revisions[1],
            )

    def test_compatibility_documentation_covers_every_recipe_input(self):
        guide = ROOT / "docs/development/PRODUCT_LIFECYCLE.md"
        _, section = guide.read_text(encoding="utf-8").split(
            "#### Catalog 配方輸入\n", 1
        )
        tables = re.findall(
            r"(?m)^##### `([A-Z_]+)`\n[^#]*?\n((?:^\|[^\n]+\n)+)",
            section,
        )
        names = ("STAGED_FILES", "BUILD_FILES", "DATA_FILES")
        self.assertCountEqual(names, [name for name, _ in tables])
        for name, table in tables:
            with self.subTest(group=name):
                inputs = []
                for row in table.splitlines()[2:]:
                    match = re.fullmatch(r"\| `([^`]+)` \| (\S[^|]*) \|", row)
                    self.assertIsNotNone(match, row)
                    inputs.append(match[1])
                self.assertCountEqual(getattr(backend, name), inputs)

    def test_bundle_builder_sources_are_compatibility_inputs(self):
        # A reused staged bundle is only valid while its builder is unchanged.
        from search.catalog.build import identity

        self.assertLessEqual(
            set(identity.SOURCE_FILES),
            {*backend.STAGED_FILES, *backend.BUILD_FILES, *backend.DATA_FILES},
        )

    def test_vector_profile_has_no_unsealed_external_constant_dependency(self):
        tree = ast.parse(
            (ROOT / "search/operations/catalog/vectors.py").read_text()
        )
        recipe = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_recipe"
        )
        local = {argument.arg for argument in recipe.args.args}
        for node in ast.walk(recipe):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                local.add(node.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                local.update(
                    alias.asname or alias.name for alias in node.names
                )
        loaded = {
            node.id
            for node in ast.walk(recipe)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        }
        self.assertEqual({"any", "execution", "RuntimeError"}, loaded - local)

    def test_incompatible_origin_refuses_before_slot_or_docker(
        self,
    ):
        for relative in (
            "search/catalog/embedding.py",
            "search/operations/catalog/administration.py",
        ):
            with self.subTest(relative=relative):
                self.original_sources.clear()
                self.calls.clear()
                self.original_sources[(REVISION, relative)] = (
                    ROOT / relative
                ).read_text() + "\n# Different original recipe\n"
                with self.assertRaisesRegex(
                    backend.IncompatibleCatalog, "recipe changed"
                ):
                    self.prepare(revision="b" * 40, catalog_revision=REVISION)
                self.assertFalse(
                    (self.config.state_root / "catalogs").exists()
                )
                self.assertTrue(
                    all(argv[0] == "git" for argv, _ in self.calls)
                )

    def test_missing_origin_history_cannot_turn_into_a_cache_miss(self):
        first = self.prepare()
        self.complete_hint(first)
        self.missing_history = True
        self.calls.clear()
        with self.assertRaises(commands.BackendError) as error:
            self.prepare(revision="b" * 40)
        self.assertNotIsInstance(error.exception, backend.IncompatibleCatalog)
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))
        self.assertEqual(
            1, len(list((self.config.state_root / "catalogs").iterdir()))
        )

    def test_readable_old_tree_without_new_recipe_input_is_a_cache_miss(self):
        first = self.prepare()
        self.complete_hint(first)
        self.missing_origin_files.add("search/catalog/embedding.py")
        second = self.prepare(revision="b" * 40)
        self.assertNotEqual(first["project"], second["project"])
        self.assertEqual(
            2, len(list((self.config.state_root / "catalogs").iterdir()))
        )

    def test_explicit_old_tree_without_new_recipe_input_requires_rebuild(self):
        self.missing_origin_files.add("search/catalog/embedding.py")
        with self.assertRaisesRegex(
            backend.IncompatibleCatalog, "rebuild required"
        ):
            self.prepare(revision="b" * 40, catalog_revision=REVISION)
        self.assertFalse((self.config.state_root / "catalogs").exists())
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_origin_blob_read_error_is_not_recipe_cache_miss(
        self,
    ):
        first = self.prepare()
        self.complete_hint(first)
        self.unreadable_origin_files.add("search/catalog/embedding.py")
        self.calls.clear()
        with self.assertRaises(commands.BackendError) as error:
            self.prepare(revision="b" * 40)
        self.assertNotIsInstance(error.exception, backend.IncompatibleCatalog)
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))
        self.assertEqual(
            1, len(list((self.config.state_root / "catalogs").iterdir()))
        )

    def test_cached_plan_still_requires_unchanged_security_material(self):
        first = self.prepare()
        self.complete_hint(first)
        path = Path(first["data_root"]) / "opensearch/config/roles_mapping.yml"
        path.chmod(0o600)
        path.write_text("changed role mapping\n")
        path.chmod(0o400)
        self.calls.clear()
        with self.assertRaisesRegex(
            commands.BackendError, "security material digest mismatch"
        ):
            self.prepare(revision="b" * 40)
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_dirty_bootstrap_source_fails_before_any_slot_is_created(self):
        self.dirty_source = "scripts/bootstrap-catalog.sh"
        with self.assertRaisesRegex(commands.BackendError, "commit"):
            self.prepare()
        self.assertFalse((self.config.state_root / "catalogs").exists())
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_dirty_build_source_fails_before_bootstrap(self):
        self.dirty_source = "deploy/docker/opensearch/Dockerfile"
        with self.assertRaisesRegex(commands.BackendError, "commit"):
            self.prepare()
        self.assertFalse((self.config.state_root / "catalogs").exists())

    def test_bootstrap_failure_is_quarantined_and_cannot_be_reused(self):
        self.fail_bootstrap = True
        with self.assertRaises(commands.BackendError):
            self.prepare()
        slot = next((self.config.state_root / "catalogs").iterdir())
        failure = json.loads((slot / "failure.json").read_text())
        self.assertEqual("quarantined", failure["status"])
        self.assertEqual("bootstrap", failure["phase"])
        self.assertFalse(failure["active_modified"])
        self.assertNotIn(
            "private failure", (slot / "failure.json").read_text()
        )
        self.assertFalse((slot / "plan.json").exists())
        self.assertEqual(
            HASH_IMAGE_ID,
            json.loads((slot / "hash-image.json").read_text())["image_id"],
        )
        self.fail_bootstrap = False
        with self.assertRaisesRegex(commands.BackendError, "quarantined"):
            self.prepare()

    def test_failed_hash_build_is_quarantined_without_bootstrap(self):
        self.fail_hash_build = True
        with self.assertRaises(commands.BackendError):
            self.prepare()
        slot = next((self.config.state_root / "catalogs").iterdir())
        failure = json.loads((slot / "failure.json").read_text())
        self.assertEqual("build_hash_helper", failure["phase"])
        self.assertNotIn("private build failure", json.dumps(failure))
        self.assertTrue(all(argv[0] != "bash" for argv, _ in self.calls))
        self.assertFalse((slot / "plan.json").exists())
        self.assertFalse((slot / "hash-image.json").exists())

    def test_hash_image_identity_and_revision_are_verified_before_bootstrap(
        self,
    ):
        for number, mutation in enumerate(
            (
                lambda value: value.update(revision="b" * 40),
                lambda value: value.update(id="sha256:short"),
                lambda value: value.update(id=True),
                lambda value: value.update(extra="unreviewed"),
            )
        ):
            with self.subTest(mutation=mutation):
                self.hash_metadata_mutation = mutation
                with self.assertRaisesRegex(
                    commands.BackendError, "provenance"
                ):
                    self.prepare(revision=f"{number:012x}" + "0" * 28)
                self.assertTrue(
                    all(argv[0] != "bash" for argv, _ in self.calls)
                )
                self.assertTrue(
                    all(
                        not (slot / "hash-image.json").exists()
                        for slot in (
                            self.config.state_root / "catalogs"
                        ).iterdir()
                    )
                )

    def test_sealed_hash_build_context_is_checked_again_after_build(self):
        self.hash_context_mutation = True
        with self.assertRaisesRegex(commands.BackendError, "source changed"):
            self.prepare()
        self.assertTrue(all(argv[0] != "bash" for argv, _ in self.calls))

    def test_render_rejects_ports_and_retains_failure_evidence(self):
        self.compose_mutation = lambda c: c["services"]["fess-search"].update(
            ports=["8080:8080"]
        )
        with self.assertRaises(ValueError):
            self.prepare()
        slot = next((self.config.state_root / "catalogs").iterdir())
        failure = json.loads((slot / "failure.json").read_text())
        self.assertEqual("validate_compose", failure["phase"])
        self.assertFalse((slot / "plan.json").exists())
        self.assertFalse((slot / "compose.json").exists())

    def quarantined_phase(self):
        slot = next((self.config.state_root / "catalogs").iterdir())
        failure = json.loads((slot / "failure.json").read_text())
        self.assertFalse((slot / "plan.json").exists())
        return slot, failure

    def test_staging_failure_is_quarantined_before_any_build(self):
        with patch.object(backend, "_write_file", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.prepare()
        _, failure = self.quarantined_phase()
        self.assertEqual(
            ("stage_sources", "OSError"),
            (
                failure["phase"],
                failure["error_type"],
            ),
        )
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_render_failure_is_quarantined_without_publishing_compose(self):
        def failing_render(argv, *, timeout):
            if argv[:2] == ["docker", "compose"]:
                return subprocess.CompletedProcess(
                    argv, 1, "", "private render failure"
                )
            return self.runner(argv, timeout=timeout)

        with self.assertRaises(commands.BackendError):
            backend.prepare(
                self.config,
                repo_root=ROOT,
                bundle_path=Path(self.bundle["bundle_path"]),
                manifest_sha256=self.bundle["manifest_sha256"],
                revision=REVISION,
                runner=failing_render,
            )
        slot, failure = self.quarantined_phase()
        self.assertEqual("render_compose", failure["phase"])
        self.assertNotIn("private render failure", json.dumps(failure))
        self.assertFalse((slot / "compose.json").exists())

    def snapshot_tree(self, root):
        entries = {}
        for path in sorted(root.rglob("*")):
            info = path.lstat()
            content = path.read_bytes() if path.is_file() else None
            entries[str(path)] = (info.st_mode, info.st_mtime_ns, content)
        return entries

    def test_repeat_and_readonly_load_leave_the_slot_tree_unchanged(self):
        prepared = self.prepare()
        before = self.snapshot_tree(self.config.state_root)
        self.calls.clear()
        self.assertEqual(prepared, self.load_prepared())
        self.assertEqual(prepared, self.prepare())
        self.assertEqual(before, self.snapshot_tree(self.config.state_root))
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_sealed_plan_and_staged_sources_cannot_be_rewritten(self):
        result = self.prepare()
        path = Path(result["tooling_root"]) / backend.STAGED_FILES[0]
        path.write_bytes(path.read_bytes() + b"\n# mutated\n")
        with self.assertRaisesRegex(commands.BackendError, "source changed"):
            self.prepare()

    def test_repeat_checks_sealed_build_sources_too(self):
        result = self.prepare()
        path = Path(result["tooling_root"]) / backend.BUILD_FILES[0]
        path.write_bytes(path.read_bytes() + b"\n# mutated\n")
        with self.assertRaisesRegex(commands.BackendError, "source changed"):
            self.prepare()

    def test_sealed_environment_cannot_be_rewritten(self):
        result = self.prepare()
        path = Path(result["tooling_root"]) / ".env.catalog"
        path.write_bytes(path.read_bytes() + b"SECRET=not-allowed\n")
        with self.assertRaisesRegex(
            commands.BackendError, "environment changed"
        ):
            self.prepare()

    def test_retained_environment_is_computed_before_staged_file_is_read(self):
        result = self.prepare()
        (Path(result["tooling_root"]) / ".env.catalog").unlink()
        with (
            patch.object(
                backend,
                "_environment",
                side_effect=commands.BackendError(
                    "synthetic approved environment failure"
                ),
            ),
            self.assertRaisesRegex(
                commands.BackendError,
                "synthetic approved environment failure",
            ),
        ):
            self.prepare()

    def test_compose_digest_and_plan_identity_are_verified(self):
        result = self.prepare()
        compose_path = Path(result["compose_file"])
        compose = json.loads(compose_path.read_text())
        compose["services"]["fess-search"]["ports"] = ["8080:8080"]
        compose_path.write_text(json.dumps(compose))
        with self.assertRaisesRegex(commands.BackendError, "digest mismatch"):
            self.prepare()

    def test_plan_schema_requires_exact_integer_not_boolean(self):
        result = self.prepare()
        path = Path(result["work_root"]) / "plan.json"
        original = json.loads(path.read_text())
        for name in ("schema_version", "document_count"):
            altered = {**original, name: True}
            path.write_text(json.dumps(altered))
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(
                    commands.BackendError, "identity mismatch"
                ),
            ):
                self.prepare()

    def test_work_directory_replacement_during_render_cannot_publish_plan(
        self,
    ):
        replaced = []

        def replace_work(config):
            data_root = Path(
                next(
                    mount["source"]
                    for mount in config["services"]["opensearch-search"][
                        "volumes"
                    ]
                    if mount["target"]
                    == "/usr/share/opensearch/config/dictionary"
                )
            ).parents[1]
            work = data_root.parent
            saved = work.with_name(work.name + "-saved")
            work.rename(saved)
            work.mkdir(mode=0o700)
            replaced.extend((work, saved))

        self.compose_mutation = replace_work
        with self.assertRaisesRegex(ValueError, "directory_changed"):
            self.prepare()
        work, saved = replaced
        self.assertFalse((work / "plan.json").exists())
        self.assertFalse((saved / "plan.json").exists())
        self.assertTrue((saved / "failure.json").exists())

    def test_invalid_revision_or_manifest_fails_before_commands(self):
        for revision in ("main", "a" * 39, "A" * 40, True):
            with (
                self.subTest(revision=revision),
                self.assertRaises(commands.BackendError),
            ):
                self.prepare(revision=revision)
        with self.assertRaises(CatalogError):
            backend.prepare(
                self.config,
                repo_root=ROOT,
                bundle_path=Path(self.bundle["bundle_path"]),
                manifest_sha256="0" * 64,
                revision=REVISION,
                runner=self.runner,
            )
        self.assertEqual([], self.calls)

    def test_slot_retention_stops_without_deleting_existing_data(self):
        slots = self.config.state_root / "catalogs"
        slots.mkdir(mode=0o700)
        for number in range(backend.MAX_SLOTS):
            (slots / f"retained-{number}").mkdir(mode=0o700)
        before = set(slots.iterdir())
        with self.assertRaisesRegex(commands.BackendError, "limit"):
            self.prepare()
        self.assertEqual(before, set(slots.iterdir()))
        self.assertTrue(all(argv[0] == "git" for argv, _ in self.calls))

    def test_only_exact_isolated_project_network_secrets_and_cpu_are_accepted(
        self,
    ):
        project = "depositar-ai-catalog-" + "a" * 12 + "-" + "b" * 12
        data = self.root / "data"
        config = adapted_config(data, project)
        policy = (ROOT / "scripts/validate_catalog_compose.py").read_bytes()
        arguments = dict(
            repo_root=ROOT,
            data_root=data,
            project=project,
            uid=os.geteuid(),
            gid=os.getegid(),
            policy_source=policy,
        )
        backend.validate_compose(config, **arguments)
        mutations = (
            lambda c: c.update(name="depositar-catalog"),
            lambda c: c["networks"]["search_backend"].update(internal=False),
            lambda c: c["networks"]["search_backend"].update(
                name="shared-network"
            ),
            lambda c: c["networks"]["search_backend"].update(external=True),
            lambda c: c["networks"]["search_backend"].update(attachable=True),
            lambda c: c["networks"]["search_backend"].update(
                ipam={"driver": "custom"}
            ),
            lambda c: next(iter(c["secrets"].values())).update(
                name="shared-secret"
            ),
            lambda c: next(iter(c["secrets"].values())).update(
                file="/run/active-secret"
            ),
            lambda c: c["services"]["fess-search"].update(ports=["80:8080"]),
            lambda c: c["services"]["opensearch-search"]["volumes"][0].update(
                source="/run/active-index"
            ),
            lambda c: c["services"]["fess-search"]["build"].update(
                context="/run/other-source"
            ),
            lambda c: c["services"]["opensearch-search"]["environment"].update(
                {"cluster.name": project}
            ),
        )
        for number, mutate in enumerate(mutations):
            altered = copy.deepcopy(config)
            mutate(altered)
            with self.subTest(mutation=number), self.assertRaises(ValueError):
                backend.validate_compose(altered, **arguments)

    def test_compose_checks_keep_their_order_and_diagnostics(self):
        project = "depositar-ai-catalog-" + "a" * 12 + "-" + "b" * 12
        data = self.root / "data"
        config = adapted_config(data, project)
        # A stub policy isolates the checks owned by validate_compose itself.
        accepting = (
            "def validate(config):\n    pass\n\n\n"
            f"def derive_catalog_root(service):\n    return {str(data)!r}\n"
        ).encode()
        rejecting = (
            b"def validate(config):\n    raise RuntimeError('policy')\n"
        )

        def check(altered, policy=accepting):
            backend.validate_compose(
                altered,
                repo_root=ROOT,
                data_root=data,
                project=project,
                uid=os.geteuid(),
                gid=os.getegid(),
                policy_source=policy,
            )

        check(config)
        bind = next(
            mount
            for service in config["services"].values()
            for mount in service.get("volumes", [])
            if mount["type"] != "volume"
        )
        fess = "fess-search"
        cases = (
            (
                "project identity mismatch",
                lambda c: c.update(name="depositar-catalog"),
            ),
            (
                "network must be unique",
                lambda c: c["networks"]["search_backend"].update(
                    internal=False
                ),
            ),
            (
                "CPU-only",
                lambda c: c["services"][fess].update(ports=["80:8080"]),
            ),
            (
                "CPU-only",
                lambda c: c["services"][fess].update(privileged=True),
            ),
            ("CPU-only", lambda c: c["services"][fess].update(user="0:0")),
            (
                "CPU-only",
                lambda c: c["services"][fess].update(devices=["/dev/gpu"]),
            ),
            ("CPU-only", lambda c: c["services"][fess].update(gpus="all")),
            (
                "CPU-only",
                lambda c: c["services"][fess].update(
                    deploy={"resources": {"reservations": {"devices": [{}]}}}
                ),
            ),
            (
                "mount escapes",
                lambda c: next(
                    mount
                    for service in c["services"].values()
                    for mount in service.get("volumes", [])
                    if mount["source"] == bind["source"]
                ).update(source="/run/active"),
            ),
            (
                "secret points outside",
                lambda c: next(iter(c["secrets"].values())).update(
                    file="/run/active-secret"
                ),
            ),
        )
        for number, (message, mutate) in enumerate(cases):
            altered = copy.deepcopy(config)
            mutate(altered)
            with self.subTest(case=number):
                with self.assertRaisesRegex(commands.BackendError, message):
                    check(altered)
        moved = (
            "def validate(config):\n    pass\n\n\n"
            "def derive_catalog_root(service):\n    return '/other'\n"
        ).encode()
        with self.assertRaisesRegex(
            commands.BackendError, "data root changed"
        ):
            check(config, moved)
        # Order: network, then sealed policy, then services, then data root.
        altered = copy.deepcopy(config)
        altered["networks"]["search_backend"]["internal"] = False
        with self.assertRaisesRegex(commands.BackendError, "network"):
            check(altered, rejecting)
        altered = copy.deepcopy(config)
        altered["services"][fess]["ports"] = ["80:8080"]
        with self.assertRaisesRegex(RuntimeError, "policy"):
            check(altered, rejecting)
        with self.assertRaisesRegex(commands.BackendError, "CPU-only"):
            check(altered, moved)

    def test_repository_source_reader_refuses_fifo_before_blocking(self):
        path = self.root / "repository-source"
        os.mkfifo(path, 0o600)
        real_open = os.open

        def guarded_open(name, flags, *args, **kwargs):
            if Path(name).name == path.name:
                self.assertTrue(flags & os.O_NONBLOCK)
            return real_open(name, flags, *args, **kwargs)

        with patch.object(os, "open", side_effect=guarded_open):
            with self.assertRaisesRegex(commands.BackendError, "unsafe"):
                backend._source_bytes(path)

    def test_repository_sources_refuse_links_and_writable_files(self):
        path = self.root / "repository-source"
        path.write_bytes(b"sealed source\n")
        path.chmod(0o666)
        with self.assertRaises(commands.BackendError):
            backend._source_bytes(path)
        path.chmod(0o600)
        linked = self.root / "hardlink"
        os.link(path, linked)
        with self.assertRaises(commands.BackendError):
            backend._source_bytes(path)
        linked.unlink()
        linked.symlink_to(path)
        with self.assertRaises(OSError):
            backend._source_bytes(linked)


if __name__ == "__main__":
    unittest.main()
