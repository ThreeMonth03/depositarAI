"""Fixture-only AC-1 admission checks."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.operations.deployment import k3s_preflight as preflight


NOW = 2_000_000_000
GIB = 1024**3
LIMIT = 64 * GIB
GPUS = [f"GPU-0000000{i}-0000-4000-8000-000000000001" for i in range(5)]


def workload(name, *, gpus=(), mounts=()):
    return {
        "id": f"{name}-identity",
        "workload": f"{name}-workload",
        "team": f"{name}-team",
        "gpu_uuids": list(gpus),
        "mounts": [str(path) for path in mounts],
    }


class PreflightTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        parent = Path(temporary.name)
        self.cache = parent / "cache"
        self.cache.mkdir()
        info = self.cache.stat()
        self.evidence_path = parent / "input.json"
        self.refusal_path = parent / "refusal.json"
        unrestricted = {
            dimension: {"used": 0, "soft": None, "hard": None}
            for dimension in ("bytes", "inodes")
        }
        self.evidence = {
            "version": 1,
            "gpus": GPUS[:4],
            "roots": [str(self.cache)],
            "cache": {
                "root": str(self.cache),
                "device": info.st_dev,
                "inode": info.st_ino,
                "writer_uid": 1000,
                "writer_gid": 1000,
                "other_bytes": 0,
                "copies": [{"bytes": 2 * GIB, "inodes": 9, "count": 1}],
                "quota": {
                    "observed_at": NOW,
                    **{
                        scope: deepcopy(unrestricted)
                        for scope in ("user", "group", "project")
                    },
                },
            },
            "inventory": {
                runtime: {
                    "complete": True,
                    "observed_at": NOW,
                    "workloads": [],
                }
                for runtime in preflight.RUNTIMES
            },
        }
        self.vfs = SimpleNamespace(
            f_flag=0,
            f_frsize=4096,
            f_bavail=4 * GIB // 4096,
            f_favail=100,
            f_files=1000,
        )
        filesystem = patch.object(
            preflight.os, "fstatvfs", lambda _fd: self.vfs
        )
        filesystem.start()
        self.addCleanup(filesystem.stop)

    def check(self, code):
        report, owners = preflight.evaluate(self.evidence, now=NOW)
        self.assertEqual(code, report["code"])
        self.assertEqual(
            "ready" if code == "ok" else "blocked", report["status"]
        )
        return report, owners

    def test_budget_warning_headroom_and_hard_boundaries(self):
        warning = 80 * LIMIT // 100
        headroom = 95 * LIMIT // 100
        for peak, code, warned in (
            (warning, "ok", False),
            (warning + 1, "ok", True),
            (headroom, "ok", True),
            (headroom + 1, "model_cache_headroom_exceeded", True),
            (63 * GIB, "model_cache_headroom_exceeded", True),
            (LIMIT, "model_cache_headroom_exceeded", True),
            (LIMIT + 1, "model_cache_budget_exceeded", True),
            (66 * GIB, "model_cache_budget_exceeded", True),
        ):
            with self.subTest(peak=peak):
                self.evidence["cache"]["other_bytes"] = peak - 2 * GIB
                with patch.object(
                    preflight,
                    "measure",
                    return_value=(0, preflight.Space(4 * GIB, 100)),
                ):
                    report, _ = self.check(code)
                self.assertEqual(peak, report["capacity"]["projected_bytes"])
                self.assertEqual(warned, report["capacity"]["warning"])

    def test_extra_staging_copies_raise_bytes_and_inodes(self):
        self.evidence["cache"]["copies"].append(
            {"bytes": GIB, "inodes": 10, "count": 2}
        )
        self.vfs.f_bavail = 5 * GIB // self.vfs.f_frsize
        report, _ = self.check("ok")
        self.assertEqual(4 * GIB, report["capacity"]["transfer_bytes"])
        self.assertEqual(29, report["capacity"]["transfer_inodes"])
        self.vfs.f_bavail -= 1
        self.check("model_cache_free_space_insufficient")

    def test_measured_free_space_and_inodes_use_available_to_writer(self):
        self.vfs.f_bavail = 3 * GIB // self.vfs.f_frsize
        self.vfs.f_bfree = 6 * GIB // self.vfs.f_frsize
        self.vfs.f_favail = 9
        self.vfs.f_ffree = 100
        self.check("ok")
        self.vfs.f_favail = 8
        self.check("model_cache_free_inodes_insufficient")
        self.vfs.f_favail = 9
        self.vfs.f_bavail -= 1
        self.check("model_cache_free_space_insufficient")

    def test_quota_limits_are_independent_of_free_space(self):
        quota = self.evidence["cache"]["quota"]
        quota["group"]["bytes"].update(used=GIB, soft=3 * GIB, hard=4 * GIB)
        quota["user"]["bytes"].update(used=0, hard=5 * GIB)
        quota["project"]["inodes"].update(used=3, hard=12)
        self.check("ok")
        quota["group"]["bytes"]["soft"] -= 1
        self.check("model_cache_byte_quota_exceeded")
        quota["group"]["bytes"]["soft"] = None
        quota["project"]["inodes"]["used"] += 1
        self.check("model_cache_inode_quota_exceeded")
        del quota["project"]["inodes"]
        self.check("preflight_evidence_incomplete")

    def test_real_used_bytes_and_storage_identity(self):
        (self.cache / "previous").write_bytes(b"retained")
        report, _ = self.check("ok")
        self.assertGreater(report["capacity"]["projected_bytes"], 2 * GIB)
        self.evidence["cache"]["inode"] += 1
        self.check("preflight_evidence_incomplete")

    def test_storage_readonly_and_symlink_are_refused(self):
        self.vfs.f_flag = os.ST_RDONLY
        self.check("preflight_evidence_incomplete")
        self.vfs.f_flag = 0
        alias = self.cache.with_name("alias")
        alias.symlink_to(self.cache, target_is_directory=True)
        self.evidence["cache"]["root"] = str(alias)
        self.evidence["roots"] = [str(alias)]
        self.check("preflight_evidence_incomplete")

    def test_all_runtimes_and_cpu_only_mount_are_reported_privately(self):
        inventory = self.evidence["inventory"]
        inventory["kubernetes"]["workloads"] = [
            workload("cpu", mounts=[self.cache / "embedding"]),
            workload("kube-gpu", gpus=[GPUS[0]]),
        ]
        inventory["docker"]["workloads"] = [
            workload("docker", mounts=[self.cache.parent]),
            workload(
                "incumbent",
                gpus=[GPUS[4]],
                mounts=[self.cache.with_name("cache-other")],
            ),
        ]
        inventory["host"]["workloads"] = [
            workload("host", gpus=[GPUS[2]], mounts=[self.cache]),
        ]
        report, owners = self.check("resource_owner_conflict")
        self.assertEqual(
            [(row["runtime"], row["workload"], row["team"]) for row in owners],
            [
                ("kubernetes", "cpu-workload", "cpu-team"),
                ("kubernetes", "kube-gpu-workload", "kube-gpu-team"),
                ("docker", "docker-workload", "docker-team"),
                ("host", "host-workload", "host-team"),
            ],
        )
        self.assertEqual(owners[0]["gpu_uuids"], [])
        self.assertEqual(owners[0]["mounts"], [str(self.cache / "embedding")])
        self.assertNotIn(str(self.cache), json.dumps(report))
        self.assertNotIn("workload", json.dumps(report))
        self.evidence_path.write_text(json.dumps(self.evidence))
        self.evidence_path.chmod(0o600)
        output = StringIO()
        with (
            patch.object(preflight.time, "time", return_value=NOW),
            redirect_stdout(output),
        ):
            self.assertEqual(1, self._run_cli())
        self.assertEqual(report, json.loads(output.getvalue()))
        self.assertEqual(0o600, self.refusal_path.stat().st_mode & 0o777)
        self.assertEqual(
            owners, json.loads(self.refusal_path.read_text())["owners"]
        )

    def test_unsafe_private_refusal_is_blocked_and_preserved(self):
        self.evidence["inventory"]["host"]["workloads"] = [
            workload("private", gpus=[GPUS[0]])
        ]
        self.evidence_path.write_text(json.dumps(self.evidence))
        self.evidence_path.chmod(0o600)
        self.refusal_path.write_text("previous")
        with patch.object(preflight.time, "time", return_value=NOW):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(1, self._run_cli())
        self.assertEqual("previous", self.refusal_path.read_text())
        self.assertEqual(
            "private_evidence_unavailable",
            json.loads(output.getvalue())["code"],
        )

    def test_cpu_storage_admits_disjoint_roots_without_gpu_evidence(self):
        evidence = {
            key: self.evidence[key]
            for key in ("version", "roots", "inventory")
        }
        evidence["roots"].append(str(self.cache.with_name("index")))
        evidence["inventory"]["docker"]["workloads"] = [
            workload("live", mounts=[self.cache.with_name("live")])
        ]
        self.evidence_path.write_text(json.dumps(evidence))
        self.evidence_path.chmod(0o600)
        output = StringIO()
        with (
            patch.object(preflight.time, "time", return_value=NOW),
            redirect_stdout(output),
        ):
            self.assertEqual(0, self._run_cli("--cpu-storage"))
        self.assertEqual(
            {"status": "ready", "code": "ok"}, json.loads(output.getvalue())
        )
        self.assertFalse(self.refusal_path.exists())

    def test_cpu_storage_rejects_foreign_mounts_and_nested_roots(self):
        evidence = {
            key: self.evidence[key]
            for key in ("version", "roots", "inventory")
        }
        evidence["inventory"]["host"]["workloads"] = [
            workload("foreign", mounts=[self.cache / "active"])
        ]
        report, owners = preflight.evaluate_cpu_storage(evidence, now=NOW)
        self.assertEqual("resource_owner_conflict", report["code"])
        self.assertEqual([str(self.cache / "active")], owners[0]["mounts"])
        evidence["roots"].append(str(self.cache / "index"))
        report, owners = preflight.evaluate_cpu_storage(evidence, now=NOW)
        self.assertEqual("preflight_evidence_incomplete", report["code"])
        self.assertEqual([], owners)

    def _run_cli(self, *args):
        return preflight.main(
            [
                str(self.evidence_path),
                "--private-refusal",
                str(self.refusal_path),
                *args,
            ]
        )

    def test_missing_stale_partial_and_malformed_inventory_blocks(self):
        inventory = self.evidence["inventory"]
        row = inventory.pop("host")
        self.check("preflight_evidence_incomplete")
        inventory["host"] = row
        for extra in (
            {"complete": False},
            {"observed_at": NOW - preflight.MAX_AGE - 1},
            {"observed_at": NOW + 1},
            {"workloads": [{"id": "incomplete"}]},
            {"workloads": [workload("same"), workload("same")]},
            {"workloads": [workload("unknown-gpu", gpus=["all"])]},
            {"workloads": [workload("unnormalized", mounts=["relative"])]},
        ):
            with self.subTest(extra=extra):
                inventory["host"] = {**row, **extra}
                self.check("preflight_evidence_incomplete")
