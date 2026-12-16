"""Prove completed image authority against real private staging receipts."""

import copy
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

from search.operations.deployment import (
    inference,
    runtime_docker,
    source_bundle,
)
from search.operations.deployment.gateway import activation
from search.operations.deployment.images import authority as image_authority
from search.operations.deployment.images import build as image_build
from search.operations.deployment.images import staging
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.deployment.images.fixtures import (
    FakeDocker,
    ImageStagingFixture,
    fixture_tree,
)


ROOT = Path(__file__).resolve().parents[4]


class ImageAuthorityBoundaryTests(unittest.TestCase):
    def test_image_authority_uses_the_shared_runtime_error(self):
        self.assertIs(
            image_authority.InferenceError, runtime_docker.InferenceError
        )
        self.assertIs(inference.InferenceError, image_authority.InferenceError)

    def test_fresh_import_does_not_load_controllers_or_model_dependencies(
        self,
    ):
        script = (
            "\n"
            "import subprocess\n"
            "import sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "def forbidden_process(*args, **kwargs):\n"
            '    raise AssertionError("image authority import started a '
            'process")\n'
            "subprocess.Popen = forbidden_process\n"
            "from search.operations.deployment.images import authority as "
            "image_authority\n"
            "from search.operations.deployment.runtime_docker import "
            "InferenceError\n"
            "assert image_authority.InferenceError is InferenceError\n"
            "for name in (\n"
            '    "search.operations.deployment.inference",\n'
            '    "search.operations.deployment.release",\n'
            '    "search.operations.deployment.gateway",\n'
            '    "search.operations.deployment.gateway.activation",\n'
            '    "search.operations.deployment.payload",\n'
            '    "search.operations.deployment.inference_runtime",\n'
            '    "search.operations.deployment.gpu",\n'
            '    "search.operations.doctor", "search.reranker.model",\n'
            '    "search.operations.models.preparation", "search.api",\n'
            '    "torch", "fastapi", "django", "rest_framework", '
            '"adrf", "pydantic",\n'
            "):\n"
            "    assert not any(\n"
            '        loaded == name or loaded.startswith(name + ".") for '
            "loaded in sys.modules\n"
            "    ), name\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", script, str(ROOT)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)


class CompletedImageAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ImageStagingFixture(self)
        self.fixture.invoke()
        self.fixture.docker.calls.clear()

    def read(self):
        with locked_state(self.fixture.config) as store:
            return image_authority.read_completed_images(
                self.fixture.config, store, self.fixture.plan
            )

    def current_plan(self, *, changed="web/src/main.tsx"):
        sources = dict(self.fixture.sources)
        sources[changed] += b"\n# new source\n"
        tree = fixture_tree(sources)
        tree["search/catalog/query.py"]["mode"] = "100755"
        return source_bundle.plan_source_bundle("f" * 40, tree, sources)

    def read_origin(self, current):
        with locked_state(self.fixture.config) as store:
            return image_authority.read_completed_images_at_revision(
                self.fixture.config, store, current, self.fixture.revision
            )

    def test_ui_change_preserves_original_build_revision(
        self,
    ):
        current = self.current_plan()
        paths = list(self.fixture.config.state_root.rglob("*.json"))
        before = {
            path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in paths
        }
        original, authority = self.read_origin(current)
        self.assertEqual(self.fixture.plan, original)
        self.assertEqual(self.fixture.revision, authority["revision"])
        self.assertEqual(self.fixture.read("image-complete"), authority)
        self.assertEqual(
            before,
            {
                path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in paths
            },
        )
        image = self.fixture.docker.images["reranker"]
        proof = source_bundle.validate_compatible_built_image(
            current, "reranker", self.fixture.revision, image["Id"], image
        )
        self.assertEqual(authority["images"]["reranker"], proof)
        with self.assertRaises(source_bundle.SourceBundleError):
            source_bundle.validate_built_image(
                current, "reranker", image["Id"], image
            )

    def test_new_website_recipe_preserves_original_manifest(
        self,
    ):
        path = source_bundle.RECIPES["web"]["dockerfile"]
        sources = dict(self.fixture.sources)
        sources[path] += b"\n# changed UI recipe\n"
        recipes = copy.deepcopy(source_bundle.RECIPES)
        recipes["web"]["dockerfile_sha256"] = hashlib.sha256(
            sources[path]
        ).hexdigest()
        tree = fixture_tree(sources)
        tree["search/catalog/query.py"]["mode"] = "100755"
        with mock.patch.object(source_bundle, "RECIPES", recipes):
            current = source_bundle.plan_source_bundle("f" * 40, tree, sources)
            with self.assertRaises(source_bundle.SourceBundleError):
                source_bundle._verified_plan(self.fixture.plan)
            original, authority = self.read_origin(current)
        self.assertEqual(self.fixture.plan, original)
        self.assertEqual(self.fixture.revision, authority["revision"])

    def test_reranker_changes_cannot_reuse_origin(
        self,
    ):
        for path in (
            "search/reranker/server.py",
            "search/reranker/requirements.lock",
        ):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(
                    image_authority.InferenceError,
                    "inference_origin_reranker_source_changed",
                ),
            ):
                self.read_origin(self.current_plan(changed=path))

    def test_origin_build_receipts_and_context_are_freshly_authenticated(self):
        current = self.current_plan()
        record = self.fixture.read("image-complete")
        record["source_manifest_sha256"] = "f" * 64
        self.fixture.change_record("image-complete", record)
        with self.assertRaisesRegex(
            image_authority.InferenceError, "inference_source_receipt_changed"
        ):
            self.read_origin(current)

    def test_application_revision_cannot_replace_origin_labels(
        self,
    ):
        current = self.current_plan()
        image = copy.deepcopy(self.fixture.docker.images["reranker"])
        image["Config"]["Labels"]["org.opencontainers.image.revision"] = (
            current["revision"]
        )
        with self.assertRaisesRegex(
            source_bundle.SourceBundleError,
            "source_bundle_image_labels_changed",
        ):
            source_bundle.validate_compatible_built_image(
                current, "reranker", self.fixture.revision, image["Id"], image
            )

    def test_completed_authority_reads_real_receipts_without_writes_or_docker(
        self,
    ):
        paths = list(self.fixture.config.state_root.rglob("*.json"))
        before = {
            path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in paths
        }
        with mock.patch.object(
            subprocess,
            "Popen",
            side_effect=AssertionError("unexpected process"),
        ):
            authority = self.read()
        self.assertEqual(self.fixture.read("image-complete"), authority)
        self.assertEqual(set(image_build.SERVICES), set(authority["images"]))
        self.assertEqual(
            before,
            {
                path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in paths
            },
        )
        self.assertEqual([], self.fixture.docker.calls)

    def test_candidate_and_stage_completion_cannot_attest_changed_identity(
        self,
    ):
        with locked_state(self.fixture.config) as store:
            candidate = store.read("image-candidate.json")
            store.write(
                "image-candidate.json",
                {**candidate, "extra": True},
                replace=True,
            )
        with self.assertRaisesRegex(
            image_authority.InferenceError,
            "^inference_image_candidate_changed$",
        ):
            self.read()
        with locked_state(self.fixture.config) as store:
            store.write("image-candidate.json", candidate, replace=True)
        record = self.fixture.read("image-complete")
        record["images_sha256"] = "f" * 64
        self.fixture.change_record("image-complete", record)
        with self.assertRaisesRegex(
            image_authority.InferenceError,
            "^inference_source_receipt_changed$",
        ):
            self.read()

    def test_own_build_is_read_after_another_build_became_the_candidate(
        self,
    ):
        """The previous release of a switch was built before the latest
        image candidate; its own sealed completion is still checked."""
        own = self.fixture.read("image-complete")
        with locked_state(self.fixture.config) as store:
            store.write(
                "image-candidate.json",
                {**own, "revision": "f" * 40},
                replace=True,
            )
            self.assertEqual(
                own,
                image_authority.read_completed_images(
                    self.fixture.config, store, self.fixture.plan, own=True
                ),
            )
        with self.assertRaises(image_authority.InferenceError):
            self.read()
        record = dict(own, images_sha256="f" * 64)
        self.fixture.change_record("image-complete", record)
        with locked_state(self.fixture.config) as store:
            with self.assertRaisesRegex(
                image_authority.InferenceError,
                "^inference_source_receipt_changed$",
            ):
                image_authority.read_completed_images(
                    self.fixture.config, store, self.fixture.plan, own=True
                )

    def test_per_image_receipt_must_match_the_completed_authority(self):
        path = self.fixture.slot / "images/reranker/complete.json"
        record = image_build._json(path.read_bytes())
        record["image"]["image_environment_sha256"] = "f" * 64
        path.write_bytes(private_io.canonical(record))
        with self.assertRaisesRegex(
            image_authority.InferenceError,
            "^inference_built_image_receipt_changed$",
        ):
            self.read()

    def test_rollback_rechecks_inference_from_its_original_build(self):
        # Both releases use the same inference slot. Rollback routes the
        # release whose build originally started that slot.
        fixture = self.fixture
        original = self.read()
        revision = fixture.revision
        project = "depositar-ai-inference-" + "a" * 12
        slot = (
            fixture.config.state_root
            / "inference"
            / project.removeprefix("depositar-ai-")
        )
        slot.mkdir(mode=0o700, parents=True)
        slot.parent.chmod(0o700)
        self.write_inference_slot(slot, original, fixture.plan)
        newer = self.stage_newer_web_image()
        self.assertNotEqual(revision, newer["revision"])

        compose = {"name": project}
        auth = SimpleNamespace(
            images=original,
            own_images=True,
            source_plan=fixture.plan,
            gpu=original,
            key={},
            catalog={},
        )
        runtime = SimpleNamespace(
            gpu_compose=compose,
            gpu_images={},
            catalog_images={},
            catalog_inspections={},
            docker=mock.Mock(),
            verify_models=mock.Mock(),
            images={"web": {}, "conversation-api": {}},
        )
        with locked_state(fixture.config) as store:
            # The older gateway selected the latest candidate here by SHA
            # equality, even after opening the slot's own sealed build.
            with self.assertRaisesRegex(
                staging.ImageStagingError,
                "^image_staging_image_proof_changed$",
            ):
                inference._refresh_authority(
                    fixture.config, store, fixture.plan, original
                )
            self.recheck_gateway(fixture, store, auth, runtime)
            self.assertEqual(newer, store.read("image-candidate.json"))

    def recheck_gateway(self, fixture, store, auth, runtime):
        with (
            mock.patch.object(
                activation.query, "read_authority", return_value={}
            ),
            mock.patch.object(
                activation.credentials,
                "read_api_key_authority",
                return_value={},
            ),
            mock.patch.object(
                activation.execution, "load_images", return_value={}
            ),
            mock.patch.object(inference, "_images", return_value={}),
            mock.patch.object(
                activation.release, "_images", return_value=runtime.images
            ),
            mock.patch.object(activation, "_gateway_image", return_value={}),
        ):
            activation._check_authorities(
                fixture.config, store, {}, fixture.revision, auth, runtime, {}
            )

    @staticmethod
    def write_inference_slot(slot, original, plan):
        files = {
            "started.json": {
                "schema_version": 2,
                "revision": original["revision"],
                "inference_source_sha256": plan["services"]["reranker"][
                    "source_sha256"
                ],
            },
            "compose.json": {},
            "complete.json": {},
        }
        fd = private_io.open_directory(slot)
        try:
            for name, value in files.items():
                private_io.write_json(fd, name, value, max_bytes=4096)
        finally:
            os.close(fd)

    def stage_newer_web_image(self):
        fixture = self.fixture
        page = fixture.repo / "web/src/main.tsx"
        page.write_bytes(page.read_bytes() + b"\n// new release\n")
        fixture.git("add", "web/src/main.tsx")
        fixture.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@invalid",
            "commit",
            "--quiet",
            "-m",
            "Upgrade web assets",
        )
        revision = fixture.git("rev-parse", "HEAD").strip()
        plan = source_bundle.committed_source_plan(fixture.repo, revision)
        docker = FakeDocker(fixture.parent / ("source-" + revision), plan)
        with locked_state(fixture.config) as store:
            staging.stage_product_images(
                fixture.config,
                store,
                revision,
                repo_root=fixture.repo,
                docker_runner=docker,
            )
            return store.read("image-candidate.json")

    def test_staged_source_tamper_keeps_source_bundle_error_classification(
        self,
    ):
        path = self.fixture.slot / "context/search/reranker/server.py"
        path.write_bytes(b"changed staged source\n")
        with self.assertRaises(source_bundle.SourceBundleError):
            self.read()

    def test_missing_and_malformed_receipts_keep_underlying_exception_types(
        self,
    ):
        phase = self.fixture.record("stage-complete")
        raw = phase.read_bytes()
        phase.unlink()
        with self.assertRaises(FileNotFoundError):
            self.read()
        phase.write_bytes(raw)
        phase.chmod(0o600)
        path = self.fixture.slot / "images/reranker/complete.json"
        path.write_bytes(b'{"identity":1,"identity":2}')
        with self.assertRaisesRegex(
            image_build.ImageBuildError, "^image_build_json_invalid$"
        ) as caught:
            self.read()
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual([], self.fixture.docker.calls)
