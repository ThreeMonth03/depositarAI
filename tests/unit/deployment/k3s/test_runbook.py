"""Exercise the documented k3s maintenance guard with a fixed UTC clock."""

from datetime import datetime
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


HANDBOOK = Path(__file__).resolve().parents[4] / "docs/guide/operations.md"
CLOCK = r"""
fixed_now=$1
shift
date() {
  if [[ $* == '-u +%s' ]]; then
    printf '%s\n' "$fixed_now"
  else
    command date "$@"
  fi
}
"""


def run_at(now, shell):
    epoch = int(datetime.fromisoformat(f"{now}+00:00").timestamp())
    return subprocess.run(
        ["bash", "-c", f"{CLOCK}\n{shell}", "phase2-test", str(epoch)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


class RunbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.phase2 = HANDBOOK.read_text().split('id="k3s-phase-2"', 1)[1]
        cls.guard = cls.phase2.split("```bash\n", 1)[1].split("```", 1)[0]
        route = cls.phase2.split("\n5. ", 1)[1].split("\n6. ", 1)[0]
        cls.route_rollout, cls.route_rollback = (
            block.split("```", 1)[0] for block in route.split("```bash\n")[1:]
        )

    def test_forward_mutation_obeys_the_window_and_total_budget(self):
        cases = (
            ("2026-12-15 04:29:59", False),
            ("2026-12-15 04:30:00", True),
            ("2026-12-15 19:49:59", True),
            ("2026-12-15 19:50:00", False),
            ("2026-12-15 20:04:59", False),
            ("2026-12-15 20:05:00", False),
            ("2026-12-15 20:45:59", False),
            ("2026-12-15 20:46:00", True),
            ("2026-12-16 19:50:00", False),
        )
        for now, allowed in cases:
            with self.subTest(now=now):
                result = run_at(
                    now, self.guard + "\nmutate 300 300 300 printf changed"
                )
                self.assertEqual(allowed, result.returncode == 0, result)
                self.assertEqual("changed" if allowed else "", result.stdout)

    def test_forward_mutation_refuses_budget_that_spans_the_blackout(self):
        result = run_at(
            "2026-12-15 19:49:00",
            self.guard + "\nmutate 300 3600 300 printf changed",
        )
        self.assertNotEqual(0, result.returncode)
        self.assertEqual("", result.stdout)

    def test_forward_mutation_requires_three_positive_budgets(self):
        for budgets in ("300 300", "300 0 300", "300 -1 300", "x 300 300"):
            with self.subTest(budgets=budgets):
                result = run_at(
                    "2026-12-15 04:30:00",
                    self.guard + f"\nmutate {budgets} printf changed",
                )
                self.assertNotEqual(0, result.returncode)
                self.assertEqual("", result.stdout)

    def test_documented_route_rollout_and_rollback(self):
        stubs = r"""
SHADOW_VALUES=rehearsal.yaml
helm() { printf '%s\n' "$@"; }
kubectl() { :; }
"""
        for now, allowed in (("19:36:59", True), ("19:37:00", False)):
            with self.subTest(rollout=now):
                result = run_at(
                    f"2026-12-15 {now}",
                    self.guard + stubs + self.route_rollout,
                )
                self.assertEqual(allowed, result.returncode == 0, result)
                self.assertEqual(
                    allowed, "route.enabled=true" in result.stdout.splitlines()
                )
        for now in ("19:55:00", "20:05:00", "20:45:59"):
            with self.subTest(rollback=now):
                result = run_at(
                    f"2026-12-15 {now}",
                    self.guard + stubs + self.route_rollback,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn(
                    "route.enabled=false", result.stdout.splitlines()
                )


class CpuRollbackTests(unittest.TestCase):
    def setUp(self):
        phase2 = HANDBOOK.read_text().split(
            "#### 步驟 3 前的 Pod CPU 設定與回復", 1
        )[1]
        phase2 = phase2.split("#### 並行驗收步驟", 1)[0]
        _, _, self.cpu_restore, self.cpu_retire = (
            block.split("```", 1)[0] for block in phase2.split("```sh\n")[1:]
        )
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.checkpoint = self.state / "cpu_manager_state"
        (self.state / "checkpoint-path").write_text(str(self.checkpoint))
        self.stubs = """
set -euo pipefail
CPU_STATE=$1
CPU_SLICE_CGROUP=$CPU_STATE/slice
SYSTEM_UNIT_DIR=$CPU_STATE
K3S_NODE=fixture
cpu_has() { test -f "$CPU_STATE/$1.done"; }
systemctl() {
  if [[ $1 == show ]]; then printf '%s\n' active; else printf '%s\n' "$*"; fi
}
kubectl() { printf '%s\n' "$*"; }
stat() { printf '%s\n' cgroup2fs; }
"""

    def run_rollback(self, step):
        return subprocess.run(
            ["bash", "-c", self.stubs + step, "rollback", str(self.state)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

    def test_failure_before_checkpoint_move_preserves_original(self):
        self.checkpoint.write_text("original")
        (self.state / "checkpoint-present").touch()
        result = self.run_rollback(self.cpu_restore)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stdout)
        self.assertEqual("original", self.checkpoint.read_text())

    def test_restores_saved_checkpoint_and_restarts_original_service(self):
        self.checkpoint.write_text("new")
        (self.state / "checkpoint-present").touch()
        (self.state / "before-checkpoint").write_text("original")
        for step in ("stop", "start-attempted"):
            (self.state / f"{step}.done").touch()
        result = self.run_rollback(self.cpu_restore)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            ["stop k3s", "daemon-reload", "start k3s"],
            result.stdout.splitlines(),
        )
        self.assertEqual("original", self.checkpoint.read_text())
        self.assertEqual("new", (self.state / "phase2-checkpoint").read_text())

    def test_retains_populated_slice_and_restores_only_original_schedulability(
        self,
    ):
        slice_path = self.state / "slice"
        slice_path.mkdir()
        events = slice_path / "cgroup.events"
        (self.state / "slice.done").touch()
        unit = self.state / "depositaraipods.slice"
        unit.touch()
        events.write_text("populated 1\n")
        result = self.run_rollback(self.cpu_retire)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertTrue(unit.exists())
        events.write_text("populated 0\n")
        for original in ("true", "false"):
            with self.subTest(original=original):
                (self.state / "cordon.done").touch()
                (self.state / "unschedulable").write_text(original)
                result = self.run_rollback(self.cpu_retire)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertFalse(unit.exists())
                self.assertEqual(
                    original == "false",
                    "uncordon fixture" in result.stdout.splitlines(),
                )
