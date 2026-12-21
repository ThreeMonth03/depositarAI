"""GPU ownership volumes fixtures and regressions."""

from __future__ import annotations

import copy
import unittest
from dataclasses import replace

import pytest

from search.operations.config import ModelDigests, model_volume_name
from search.operations.deployment.gpu import contract as gpu_contract
from search.operations.deployment.gpu import snapshot as gpu_snapshot
from tests.unit.deployment.gpu.fixtures import (
    GPUS,
    INVENTORY,
    SCOPE,
    local_volume_proof,
    scope_container,
    volume_container,
)

pytestmark = pytest.mark.integration


class LocalVolumeOwnershipTests(unittest.TestCase):
    """Fixture hardware only; these tests never establish host GPU
    ownership.
    """

    def validate(self, rows, proofs=(), **options):
        return gpu_snapshot.validate_gpu_ownership(
            GPUS,
            inventory=INVENTORY,
            containers=rows,
            compute_apps="",
            verified_local_volumes=proofs,
            **({"container_pids": {}} | options),
        )

    def test_volume_requires_separate_daemon_evidence(self):
        row = volume_container()
        with self.assertRaisesRegex(
            gpu_contract.GPUOwnershipError, "volume_evidence_invalid"
        ):
            self.validate([row])
        self.assertEqual(
            self.validate([row], (local_volume_proof(),))["status"], "ok"
        )
        self.assertEqual(gpu_snapshot._container(row)[3], ())

    def test_gpu_snapshot_binds_the_model_subpath_to_the_sealed_role(self):
        digests = ModelDigests(*(["0" * 64] * 3))
        name = model_volume_name(digests)
        row = scope_container()
        row["Mounts"] = volume_container(local_volume_proof(name))["Mounts"]
        row["Mounts"][0].update(Destination="/models", RW=False)
        declaration = {
            "Source": name,
            "Target": "/models",
            "ReadOnly": True,
            "NoCopy": True,
            "Subpath": "cache/models/api",
            "DriverConfigPresent": False,
        }
        row["HostConfig"].update(MountSpecsCount=1, VolumeMounts=[declaration])

        proofs = (local_volume_proof(name),)
        options = {
            "model_volume": name,
            "allowed": (SCOPE,),
            "container_pids": {SCOPE.container_id: "PID\n101\n"},
        }
        self.assertEqual(
            self.validate([row], proofs, **options)["status"], "ok"
        )
        declaration["Subpath"] = "cache/models/embedding"
        with self.assertRaisesRegex(
            gpu_contract.GPUOwnershipError,
            "gpu_ownership_mount_inventory_mismatch",
        ):
            self.validate([row], proofs, **options)

    def test_shared_local_volume_is_deduplicated_and_host_binds_match_name(
        self,
    ):
        proof = local_volume_proof()
        row = volume_container()
        row["HostConfig"]["Binds"] = [
            proof.name + ":/usr/share/opensearch/data:rw,nocopy"
        ]
        other = copy.deepcopy(row)
        other["Id"] = "5" * 64
        self.assertEqual(self.validate([row, other], (proof,))["status"], "ok")
        row["HostConfig"]["Binds"] = ["other:/usr/share/opensearch/data:rw"]
        with self.assertRaisesRegex(
            gpu_contract.GPUOwnershipError, "mount_inventory_mismatch"
        ):
            self.validate([row], (proof,))
        row["HostConfig"]["Binds"] = [
            proof.mountpoint + ":/usr/share/opensearch/data:rw"
        ]
        with self.assertRaisesRegex(
            gpu_contract.GPUOwnershipError, "mount_inventory_mismatch"
        ):
            self.validate([row], (proof,))

    def test_only_the_verified_catalog_id_can_mount_the_target_volume(self):
        name = model_volume_name(ModelDigests(*(["0" * 64] * 3)))
        row = volume_container(local_volume_proof(name))
        row["Mounts"][0].update(Destination="/models", RW=False)
        row["HostConfig"].update(
            MountSpecsCount=1,
            VolumeMounts=[
                {
                    "Source": name,
                    "Target": "/models",
                    "ReadOnly": True,
                    "NoCopy": True,
                    "Subpath": "cache/models/embedding",
                    "DriverConfigPresent": False,
                }
            ],
        )
        proofs = (local_volume_proof(name),)
        result = self.validate(
            [row], proofs, target_catalog_model=(row["Id"], name)
        )
        self.assertEqual(result["status"], "ok")
        with self.assertRaisesRegex(
            gpu_contract.GPUOwnershipError,
            "gpu_ownership_mount_inventory_mismatch",
        ):
            self.validate([row], proofs, target_catalog_model=("9" * 64, name))

    def test_invalid_volume_metadata_and_aliases_are_rejected(self):
        class Nonliteral(str):
            pass

        proof = local_volume_proof()
        for field, value in (
            ("driver", "plugin"),
            ("driver", Nonliteral("local")),
            ("scope", "global"),
            ("scope", Nonliteral("local")),
            ("options_empty", False),
            ("options_empty", 1),
            ("created_at", "private-path"),
            ("name", "../dev"),
            ("name", "-option"),
            ("name", "x" * 256),
            ("mountpoint", proof.mountpoint + "/"),
            ("mountpoint", "/var/lib/docker/volumes/other/_data"),
            (
                "mountpoint",
                "/var/lib/docker-other/volumes/catalog-index/_data",
            ),
            ("docker_root_dir", "/var/lib/docker/../dev"),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises(gpu_contract.GPUOwnershipError):
                    self.validate(
                        [volume_container()],
                        (replace(proof, **{field: value}),),
                    )
        for proofs in (
            (proof, proof),
            (proof, local_volume_proof("extra")),
            [proof],
        ):
            with self.assertRaisesRegex(
                gpu_contract.GPUOwnershipError, "volume_evidence_invalid"
            ):
                self.validate([volume_container()], proofs)

    def test_volume_mount_cannot_escape_proof_or_host_target_rules(self):
        proof = local_volume_proof()
        for field, value in (
            ("Source", proof.mountpoint + "-alias"),
            ("Source", "/dev/nvidia0"),
            ("Driver", "plugin"),
            ("Driver", 1),
            ("Name", "other"),
            ("Destination", "/run/tls/key"),
            ("Destination", "/run/secrets/api_key"),
            ("Destination", "/run/index/binding.json"),
            ("Destination", "/proc"),
            ("Destination", "/sys"),
            ("Destination", "/dev"),
            ("Destination", "/private/docker.sock"),
            ("Propagation", "rshared"),
            ("RW", None),
        ):
            with self.subTest(field=field, value=value):
                row = volume_container()
                row["Mounts"][0][field] = value
                with self.assertRaises(gpu_contract.GPUOwnershipError):
                    self.validate([row], (proof,))


if __name__ == "__main__":
    unittest.main()
