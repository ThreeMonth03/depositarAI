"""Package planning keeps its closed file and image admission rules."""

import copy
import hashlib
import unittest

import pytest

from search.catalog.bundle import ARTIFACT_NAMES, MANIFEST_NAME
from search.operations.deployment.payload import contract
from search.operations.deployment.payload import plan as package_plan
from search.reranker.model import MODEL_HASHES

pytestmark = pytest.mark.integration

REVISION = "a" * 40


def record(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


class ProductPackageTests(unittest.TestCase):
    def setUp(self):
        names = package_plan.source_names(REVISION)
        self.source = {name: record(name.encode()) for name in names[:2]}
        self.source["SOURCE_REVISION"] = record((REVISION + "\n").encode())
        self.source["SHA256SUMS"] = record(
            "".join(
                self.source[name]["sha256"] + "  " + name + "\n"
                for name in names[:-1]
            ).encode()
        )
        files = {
            name: record(name.encode())
            for name in (*ARTIFACT_NAMES, MANIFEST_NAME)
        }
        self.metadata = {
            "bundle_id": "b" * 64,
            "manifest_sha256": files[MANIFEST_NAME]["sha256"],
            "document_count": 1,
            "files": files,
        }
        self.catalog = {
            "project": "depositar-ai-catalog-"
            + "b" * 12
            + "-"
            + REVISION[:12],
            "revision": REVISION,
            "bundle_id": self.metadata["bundle_id"],
            "manifest_sha256": self.metadata["manifest_sha256"],
            "compose_sha256": "c" * 64,
            "image_receipt_sha256": "d" * 64,
        }
        self.models = {
            role: {"weights/model.bin": record(role.encode())}
            for role in package_plan.MODEL_ROLES
        }
        self.images = {
            role: self.image_record(role) for role in package_plan.IMAGE_ROLES
        }

    def image_record(self, role):
        digest = record(role.encode())["sha256"]
        registry = package_plan.REGISTRY_IMAGES
        return {
            "image_id": "sha256:" + digest,
            "image_environment_sha256": "e" * 64,
            **(
                {"reference": registry[role]}
                if role in registry
                else {"revision": REVISION, "source_sha256": digest}
            ),
        }

    def make_plan(self, **options):
        return package_plan.create(
            REVISION,
            source=self.source,
            images=self.images,
            models=self.models,
            metadata=self.metadata,
            catalog=self.catalog,
            **options,
        )

    def test_missing_image_role_mixed_source_and_unreviewed_registry_rejected(
        self,
    ):
        for mutation in (
            lambda: self.images.pop("opensearch-hash"),
            lambda: self.images["web"].update(revision="f" * 40),
            lambda: self.images["ollama"].update(reference="ollama:latest"),
        ):
            previous = copy.deepcopy(self.images)
            mutation()
            with self.assertRaises(contract.ProductPackageError):
                self.make_plan()
            self.images = previous

    def test_catalog_project_must_bind_the_same_bundle_and_revision(self):
        self.catalog["project"] = (
            "depositar-ai-catalog-" + "f" * 12 + "-" + REVISION[:12]
        )
        with self.assertRaisesRegex(
            contract.ProductPackageError, "catalog_identity_mismatch"
        ):
            self.make_plan()

    def test_unknown_fields_cannot_smuggle_credentials_into_manifest(self):
        self.catalog["password"] = "private-sentinel"
        with self.assertRaises(contract.ProductPackageError) as error:
            self.make_plan()
        self.assertNotIn("private-sentinel", str(error.exception))

    def test_unsafe_model_relative_paths_rejected(self):
        for name in (
            "../model.bin",
            "/model.bin",
            ".env",
            "secrets/key",
            "config\\model.bin",
        ):
            self.models["api"] = {name: record(b"fixture")}
            with self.assertRaises(contract.ProductPackageError):
                self.make_plan()

    def test_pinned_reranker_inventory_accepts_reviewed_tokenizer_metadata(
        self,
    ):
        self.models["reranker"] = {
            name: {"bytes": 1, "sha256": digest}
            for name, digest in MODEL_HASHES.items()
        }
        plan = self.make_plan()
        self.assertEqual(
            self.models["reranker"], plan["models"]["files"]["reranker"]
        )
        self.assertIn(
            "special_tokens_map.json", plan["models"]["files"]["reranker"]
        )

    def test_reviewed_model_name_exception_requires_exact_role_path_and_digest(
        self,
    ):
        original = copy.deepcopy(self.models)
        for role, name, digest in (
            (
                "api",
                "special_tokens_map.json",
                MODEL_HASHES["special_tokens_map.json"],
            ),
            ("reranker", "special_tokens_map.json", "f" * 64),
            (
                "reranker",
                "other/special_tokens_map.json",
                MODEL_HASHES["special_tokens_map.json"],
            ),
        ):
            with self.subTest(role=role, name=name, digest=digest):
                self.models = copy.deepcopy(original)
                self.models[role] = {name: {"bytes": 1, "sha256": digest}}
                with self.assertRaisesRegex(
                    contract.ProductPackageError, "asset_name_invalid"
                ):
                    self.make_plan()
        # Archive/source paths retain the general secret-name policy.
        with self.assertRaisesRegex(
            contract.ProductPackageError, "asset_name_invalid"
        ):
            contract.relative("special_tokens_map.json")

    def test_credential_token_filenames_still_rejected_in_every_model_role(
        self,
    ):
        original = copy.deepcopy(self.models)
        for role in package_plan.MODEL_ROLES:
            for name in (
                "credentials.json",
                "token.json",
                "tokens.json",
                "access_token.json",
                "refresh-token.json",
                "private_key.pem",
                "api_key.json",
                "tokens/model.bin",
            ):
                with self.subTest(role=role, name=name):
                    self.models = copy.deepcopy(original)
                    self.models[role] = {name: record(b"private-sentinel")}
                    with self.assertRaisesRegex(
                        contract.ProductPackageError, "asset_name_invalid"
                    ):
                        self.make_plan()
