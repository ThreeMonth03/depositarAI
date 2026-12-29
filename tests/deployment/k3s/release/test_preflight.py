"""Before a release: room on the disk, private files and the slot in use."""

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.operations.deployment.refresh import record as refresh_record
from depositarai.operations.deployment.release import preflight
from depositarai.operations.shared import persistent_usage
from tests.support.private_files import private_text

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

    def test_cache_and_quota_need_complete_current_evidence(self):
        cache = self.evidence["cache"]
        quota = cache["quota"]
        for row in (cache, quota):
            row["extra"] = 1
            self.check("preflight_evidence_incomplete")
            del row["extra"]
        for field in ("writer_uid", "writer_gid"):
            original = cache[field]
            cache[field] = 0
            self.check("preflight_evidence_incomplete")
            cache[field] = original
        for observed in (NOW + 1, NOW - preflight.MAX_AGE - 1):
            quota["observed_at"] = observed
            self.check("preflight_evidence_incomplete")
        quota["observed_at"] = NOW - preflight.MAX_AGE
        self.check("ok")

    def test_real_used_bytes_and_storage_identity(self):
        (self.cache / "previous").write_bytes(b"retained")
        report, _ = self.check("ok")
        self.assertGreater(report["capacity"]["projected_bytes"], 2 * GIB)
        self.evidence["cache"]["inode"] += 1
        self.check("preflight_evidence_incomplete")

    def test_sparse_and_allocated_files_both_count_against_the_budget(self):
        folder = self.cache / "models"
        folder.mkdir()
        model = folder / "model"
        model.write_bytes(b"x")
        (folder / "link").symlink_to(model)
        with persistent_usage._usage_directory(self.cache) as fd:
            self.assertEqual(0, persistent_usage.directory_bytes(fd, []))
            self.assertEqual(1, persistent_usage.directory_bytes(fd))
            allocated = sum(
                item.stat().st_blocks * 512
                for item in (self.cache, folder, model)
            )
            self.assertEqual(
                allocated, persistent_usage.directory_bytes(fd, allocated=True)
            )
            self.assertEqual(0, persistent_usage.directory_bytes(fd, ["gone"]))
            with (
                patch.object(os, "stat", side_effect=PermissionError),
                self.assertRaises(PermissionError),
            ):
                persistent_usage.directory_bytes(fd, ["models"])
        with self.assertRaises(OSError):
            os.fstat(fd)
        report, _ = self.check("ok")
        self.assertEqual(
            2 * GIB + max(allocated, 1), report["capacity"]["projected_bytes"]
        )
        with model.open("wb") as stream:
            stream.truncate(GIB)
        report, _ = self.check("ok")
        self.assertEqual(3 * GIB, report["capacity"]["projected_bytes"])

    def test_invalid_volume_numbers_cannot_authorize_a_write(self):
        for name in ("f_frsize", "f_files", "f_bavail", "f_favail"):
            with patch.object(self.vfs, name, -1):
                self.check("preflight_evidence_incomplete")

    def test_directory_blocks_count_only_in_an_allocated_scan(self):
        with persistent_usage._usage_directory(self.cache) as fd:
            with patch.object(
                os, "fstat", return_value=SimpleNamespace(st_blocks=8)
            ):
                self.assertEqual(0, persistent_usage.directory_bytes(fd))
                self.assertEqual(
                    4096, persistent_usage.directory_bytes(fd, allocated=True)
                )

    def test_a_failed_size_scan_closes_the_child_directory(self):
        (self.cache / "nested").mkdir()
        real_open = os.open
        opened = []

        def remember(*args, **kwargs):
            fd = real_open(*args, **kwargs)
            opened.append(fd)
            return fd

        with (
            persistent_usage._usage_directory(self.cache) as fd,
            patch.object(os, "open", remember),
            patch.object(os, "listdir", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            persistent_usage.directory_bytes(fd, ["nested"])
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_only_private_regular_evidence_within_the_limit_is_read(self):
        path = self.evidence_path
        path.write_bytes(b"{}")
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            preflight.read_evidence(path)
        path.chmod(0o600)
        with patch.object(preflight, "MAX_INPUT", 2):
            self.assertEqual({}, preflight.read_evidence(path))
            path.write_bytes(b"{} ")
            with self.assertRaises(ValueError):
                preflight.read_evidence(path)
        path.parent.chmod(0o755)
        with self.assertRaises(ValueError):
            preflight.read_evidence(path)

    def test_a_link_cannot_redirect_the_private_input(self):
        target = self.cache / "input"
        target.write_bytes(b"{}")
        target.chmod(0o600)
        self.evidence_path.symlink_to(target)
        with self.assertRaises(OSError):
            preflight.read_evidence(self.evidence_path)

    def test_a_pipe_cannot_block_the_evidence_reader(self):
        os.mkfifo(self.evidence_path, mode=0o600)
        real_open = os.open

        def open_input(name, flags, *args, **kwargs):
            if name == self.evidence_path.name:
                self.assertTrue(flags & os.O_NONBLOCK)
            return real_open(name, flags, *args, **kwargs)

        with (
            patch.object(os, "open", open_input),
            self.assertRaisesRegex(ValueError, "private evidence"),
        ):
            preflight.read_evidence(self.evidence_path)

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
        private_text(self.evidence_path, json.dumps(self.evidence))
        output = StringIO()
        with (
            patch.object(preflight.time, "time", return_value=NOW),
            redirect_stdout(output),
        ):
            self.assertEqual(1, self._run_cli())
        self.assertEqual(report, json.loads(output.getvalue()))
        self.assertEqual(0o600, self.refusal_path.stat().st_mode & 0o777)
        self.assertTrue(self.refusal_path.read_bytes().endswith(b"\n"))
        self.assertEqual(
            owners, json.loads(self.refusal_path.read_text())["owners"]
        )

    def test_unsafe_private_refusal_is_blocked_and_preserved(self):
        self.evidence["inventory"]["host"]["workloads"] = [
            workload("private", gpus=[GPUS[0]])
        ]
        private_text(self.evidence_path, json.dumps(self.evidence))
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


class ReleaseSlotTests(unittest.TestCase):
    promoted = "0123456789abcdef"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = self.root / refresh_record.STATE
        self.render = self.root / "release.yaml"
        self.kubectl = self.enterContext(patch.object(subprocess, "run"))
        self.tls = self.enterContext(
            patch.object(
                preflight.certificate_check,
                "inspect",
                return_value={"status": "ready", "code": "ok"},
            )
        )
        self.write_record(self.promoted)

    def write_record(self, slot, **extra):
        record = {"active": {"slot": slot}, "service_uid": "fixture", **extra}
        private_text(self.record, json.dumps(record))

    @staticmethod
    def service(slot):
        selector = {} if slot is None else {refresh_record.SLOT: slot}
        return {
            "kind": "Service",
            "metadata": {
                "name": refresh_record.API,
                "namespace": "fixture",
                "uid": "fixture",
            },
            "spec": {"selector": selector},
        }

    def release(self, candidate, live, *, switch=None):
        self.render.write_text(json.dumps(self.service(candidate)))
        service = self.service(live)
        if switch:
            service["metadata"]["annotations"] = {
                refresh_record.SWITCH: switch
            }
        self.kubectl.return_value.stdout = json.dumps(service).encode()
        return self.invoke(
            "--release-tls",
            str(self.render),
            "--kubeconfig",
            "fixture-kubeconfig",
            "--namespace",
            "fixture",
            "--refresh-root",
            str(self.root),
        )

    def invoke(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            status = preflight.main(args)
        return status, json.loads(output.getvalue())

    def assert_slot_refusal(self, result):
        self.assertEqual(
            (
                1,
                {
                    "status": "blocked",
                    "code": "k3s_release_refresh_slot_mismatch",
                },
            ),
            result,
        )

    def test_matching_slots_allow_certificate_preflight(self):
        self.assertEqual(
            (0, {"status": "ready", "code": "ok"}),
            self.release(self.promoted, self.promoted),
        )
        self.kubectl.assert_called_once_with(
            [
                "kubectl",
                "--kubeconfig",
                "fixture-kubeconfig",
                "--namespace",
                "fixture",
                "get",
                "service",
                "conversation-api",
                "-o",
                "json",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
        self.tls.assert_called_once()

    def test_first_copy_is_a_valid_committed_slot(self):
        self.write_record("first")
        self.assertEqual("first", preflight._active_refresh_slot(self.root))

    def test_seed_candidate_after_promotion_is_blocked(self):
        self.assert_slot_refusal(self.release("seed", self.promoted))
        self.tls.assert_not_called()

    def test_stale_record_is_blocked_even_when_candidate_matches_it(self):
        self.write_record("seed")
        self.assert_slot_refusal(self.release("seed", self.promoted))
        self.kubectl.assert_called_once()

    def test_pending_record_is_blocked_even_when_slots_agree(self):
        self.write_record(self.promoted, pending={"slot": "f" * 16})
        self.assert_slot_refusal(self.release(self.promoted, self.promoted))

    def test_a_replaced_service_cannot_reuse_the_same_slot(self):
        self.write_record(self.promoted, service_uid="replaced")
        self.assert_slot_refusal(self.release(self.promoted, self.promoted))
        self.tls.assert_not_called()

    def test_only_the_api_service_selects_the_slot(self):
        api = self.service(self.promoted)
        other = self.service(None)
        other["metadata"]["name"] = "web"
        deployment = {**api, "kind": "Deployment"}
        self.assertTrue(
            preflight._refresh_slot_matches(
                [other, deployment, api], self.root, lambda *_: api
            )
        )

    def test_a_switch_back_to_the_same_slot_needs_the_latest_record(self):
        self.write_record(
            self.promoted,
            catalog_switch={"slot": self.promoted, "id": "earlier"},
        )
        self.assert_slot_refusal(
            self.release(self.promoted, self.promoted, switch="later")
        )
        self.tls.assert_not_called()

    def test_the_last_switch_or_an_older_record_without_one_is_enough(self):
        last = {"slot": self.promoted, "id": "last"}
        for saved in ({"catalog_switch": last}, {}):
            with self.subTest(saved=saved):
                self.write_record(self.promoted, **saved)
                self.assertEqual(
                    (0, {"status": "ready", "code": "ok"}),
                    self.release(self.promoted, self.promoted, switch="last"),
                )

    def test_a_damaged_switch_is_blocked(self):
        self.write_record(self.promoted, catalog_switch="damaged")
        self.assert_slot_refusal(self.release(self.promoted, self.promoted))

    def test_missing_record_is_blocked_even_when_slots_agree(self):
        self.record.unlink()
        self.assert_slot_refusal(self.release("seed", "seed"))

    def test_missing_selector_is_blocked(self):
        for candidate, live in (
            (None, self.promoted),
            (self.promoted, None),
        ):
            with self.subTest(candidate=candidate, live=live):
                self.assert_slot_refusal(self.release(candidate, live))

    def test_live_service_read_failure_is_blocked(self):
        self.kubectl.side_effect = subprocess.CalledProcessError(1, "kubectl")
        self.assert_slot_refusal(self.release(self.promoted, self.promoted))

    def test_active_slot_output_requires_a_committed_record(self):
        args = ("--active-refresh-slot", str(self.root))
        self.assertEqual(
            (0, {"status": "ready", "code": "ok", "slot": self.promoted}),
            self.invoke(*args),
        )
        self.write_record(self.promoted, pending={"slot": "f" * 16})
        self.assert_slot_refusal(self.invoke(*args))
        for unknown in ("third", "F" * 16, "f" * 17):
            self.write_record(unknown)
            self.assert_slot_refusal(self.invoke(*args))
        self.kubectl.assert_not_called()
