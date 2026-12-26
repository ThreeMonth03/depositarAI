"""Exercise the Pod CPU gate without accessing a host runtime."""

import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from depositarai.operations.deployment.release import affinity, preflight


class PodAffinityTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.socket = directory / "fixture.sock"
        self.endpoint = f"unix://{self.socket}"
        self.namespace = "fixture-runtime"
        self.proc = directory / "proc"
        self.root = directory / "kubepods"
        self.root.mkdir()
        for group in (self.root.parent, self.root):
            (group / "cpuset.cpus.effective").write_text("16-31\n")
        (self.root / "cgroup.threads").write_text("")
        pod = self.root / "pod"
        pod.mkdir()
        self.threads = pod / "cgroup.threads"
        self.threads.write_text("111\n112\n222\n")
        self.shim(10)
        self.process(111, 10, threads=(111, 112))
        self.process(112, 10)
        self.process(222, 10, threads=(222,))
        self.runtime = self.enterContext(
            patch.object(affinity.subprocess, "run", side_effect=self.cri)
        )
        self.listed = {"pods": ["sandbox"], "ps": ["workload", "stopped"]}
        self.pids = {"sandbox": 222, "workload": 111}
        self.affinity = self.enterContext(
            patch.object(affinity.os, "sched_getaffinity", return_value={16})
        )

    def process(self, pid, parent, name="fixture", threads=()):
        path = self.proc / str(pid)
        (path / "task").mkdir(parents=True)
        (path / "stat").write_text(f"{pid} ({name}) S {parent} " + "0 " * 18)
        for tid in threads:
            (path / "task" / str(tid)).mkdir()
        return path

    def shim(self, pid, *, socket=None, namespace=None):
        path = self.process(pid, 1, name="containerd-shim")
        argv = [
            "containerd-shim-runc-v2",
            "-namespace",
            namespace or self.namespace,
            "-id",
            "fixture",
            "-address",
            str(socket or self.socket),
        ]
        (path / "cmdline").write_text("\0".join(argv) + "\0")

    def cri(self, argv, **kwargs):
        self.assertEqual(
            ["k3s", "crictl", "--runtime-endpoint", self.endpoint], argv[:4]
        )
        command = argv[4]
        state = (
            "SANDBOX_READY"
            if command in {"pods", "inspectp"}
            else "CONTAINER_RUNNING"
        )
        if command in {"pods", "ps"}:
            key = "items" if command == "pods" else "containers"
            if command == "ps":
                self.assertIn("-a", argv)
            response = {
                key: [
                    {
                        "id": ident,
                        "state": "CONTAINER_EXITED"
                        if ident == "stopped"
                        else state,
                    }
                    for ident in self.listed[command]
                ]
            }
        else:
            ident = argv[-1]
            response = {
                "status": {"id": ident, "state": state},
                "info": {"pid": self.pids[ident]},
            }
        return subprocess.CompletedProcess(argv, 0, json.dumps(response))

    def gate(self, *extra_roots):
        return affinity.check_affinity(
            self.endpoint, self.namespace, [self.root, *extra_roots], self.proc
        )

    def test_gate_checks_workload_and_pause_threads(self):
        self.shim(20, namespace="other")
        self.shim(30, socket=self.socket.with_name("other.sock"))
        self.process(444, 20, threads=(444,))
        self.process(555, 30, threads=(555,))
        self.assertEqual("ok", self.gate())
        self.assertEqual(
            [111, 112, 222],
            [call.args[0] for call in self.affinity.call_args_list],
        )

    def test_pause_or_nonleader_on_live_cores_blocks(self):
        for offender, mask in ((222, {0, 16}), (112, {0, 16}), (111, set())):
            with self.subTest(offender=offender):
                self.affinity.side_effect = lambda tid: (
                    mask if tid == offender else {16}
                )
                self.assertEqual("pod_thread_affinity_mismatch", self.gate())

    def test_changed_runtime_mapping_blocks_admission(self):
        def changed(tid):
            self.pids["sandbox"] = 112
            return {16}

        self.affinity.side_effect = changed
        self.assertEqual("pod_affinity_unavailable", self.gate())

    def test_successful_partial_listing_checks_cgroup_only_pid(self):
        self.process(333, 1)
        old = self.root.parent / "old-pods"
        old.mkdir()
        (old / "cgroup.threads").write_text("333\n")
        self.affinity.side_effect = lambda tid: (
            {15, 16} if tid == 333 else {16}
        )
        self.assertEqual("pod_thread_affinity_mismatch", self.gate(old))
        self.affinity.side_effect = None
        self.assertEqual("pod_task_outside_cgroup", self.gate(old))

    def test_sandbox_found_only_in_process_tree_blocks(self):
        self.process(333, 111, threads=(333,))
        self.assertEqual("pod_task_outside_cgroup", self.gate())
        self.affinity.side_effect = lambda tid: {0, 16} if tid == 333 else {16}
        self.assertEqual("pod_thread_affinity_mismatch", self.gate())

    def test_empty_or_failed_cri_query_blocks(self):
        for command in ("pods", "ps"):
            with self.subTest(command=command):
                items, self.listed[command] = self.listed[command], []
                self.assertEqual("pod_affinity_unavailable", self.gate())
                self.listed[command] = items
        self.runtime.side_effect = subprocess.TimeoutExpired("fixture", 15)
        self.assertEqual("pod_affinity_unavailable", self.gate())

    def test_running_object_without_resolved_pid_blocks(self):
        for ident in ("sandbox", "workload"):
            original = self.pids[ident]
            for pid in (0, 999):
                with self.subTest(ident=ident, pid=pid):
                    self.pids[ident] = pid
                    self.assertEqual("pod_affinity_unavailable", self.gate())
            self.pids[ident] = original

    def test_unmatched_shim_namespace_blocks(self):
        self.shim(20, namespace="other")
        (self.proc / "10" / "stat").unlink()
        self.assertEqual("pod_affinity_unavailable", self.gate())

    def test_unresolved_thread_blocks(self):
        self.threads.write_text("111\n112\n222\n999\n")
        self.assertEqual("pod_affinity_unavailable", self.gate())

    def test_exiting_thread_blocks(self):
        self.affinity.side_effect = ProcessLookupError
        self.assertEqual("pod_affinity_unavailable", self.gate())

    def test_widenable_cpuset_blocks(self):
        (self.root.parent / "cpuset.cpus.effective").write_text("0-31\n")
        self.assertEqual("pod_cpuset_mismatch", self.gate())

    def test_cli_returns_machine_readable_status(self):
        for code, status in (
            ("ok", "ready"),
            ("pod_task_outside_cgroup", "blocked"),
        ):
            with (
                self.subTest(code=code),
                patch.object(
                    preflight, "check_affinity", return_value=code
                ) as gate,
                redirect_stdout(io.StringIO()) as output,
            ):
                exit_code = preflight.main(
                    [
                        "--pod-affinity",
                        "--runtime-endpoint",
                        self.endpoint,
                        "--runtime-namespace",
                        self.namespace,
                        "--pod-cgroup",
                        str(self.root),
                    ]
                )
                gate.assert_called_once_with(
                    self.endpoint, self.namespace, [self.root]
                )
                self.assertEqual(exit_code, int(code != "ok"))
                self.assertEqual(
                    {"status": status, "code": code},
                    json.loads(output.getvalue()),
                )
