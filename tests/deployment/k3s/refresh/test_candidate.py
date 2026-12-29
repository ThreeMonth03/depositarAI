"""Require proof of a complete index before provisioning access."""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai.operations.catalog import (
    build_index,
    build_inputs,
)
from depositarai.operations.deployment.refresh import candidate

EMBEDDING_IMAGE = "ollama/ollama@sha256:" + "a" * 64


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.cluster = Mock()
        self.active = {"slot": "old", "bundle_id": "a" * 64}
        self.pending = {"slot": "new", "bundle_id": "b" * 64}

    def test_a_candidate_needs_written_vectors_and_a_known_hit(self):
        self.cluster.get.return_value = {
            "spec": {
                "template": {
                    "spec": {"containers": [{"image": EMBEDDING_IMAGE}]}
                }
            }
        }
        proof = {
            "status": "vectors-complete",
            "write_block": True,
            "known_id_hit": True,
            "vectors_sha256": "a" * 64,
            "reused_documents": 0,
            "over_reuse_limit": 0,
            "index": "candidate",
        }
        cfg = {"admin_password": "key", "ca": "ca", "embedding": {}}
        with (
            patch.object(build_inputs, "service"),
            patch.object(
                build_inputs,
                "service_context",
                return_value={"bundle": None},
            ),
            patch.object(build_index, "build") as build,
            patch.object(candidate, "admin") as admin,
        ):
            for field, value in (
                ("status", "running"),
                ("write_block", False),
                ("known_id_hit", False),
            ):
                build.return_value = {**proof, field: value}
                with self.assertRaises(ValueError):
                    candidate.stage(
                        self.cluster,
                        cfg,
                        self.active,
                        {**self.pending, "generation": "new"},
                        Path(),
                    )
            admin.assert_not_called()
