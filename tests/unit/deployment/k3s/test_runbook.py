"""Exercise the documented k3s maintenance guard with a fixed UTC clock."""

from datetime import datetime
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


HANDBOOK = Path(__file__).resolve().parents[4] / "docs/guide/operations.md"
IMAGE_GUARD_STUB = (
    Path(__file__)
    .with_name("image_guard_fixture.bash")
    .read_text(encoding="utf-8")
)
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


def image_guard():
    section = HANDBOOK.read_text().split('id="k3s-image-filesystem"', 1)[1]
    return section.split("```bash\n", 1)[1].split("```", 1)[0]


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
    def test_product_docker_verifier_requires_both_rotation_options(self):
        section = HANDBOOK.read_text().split('id="compose-retention-gate"', 1)[
            1
        ]
        recipe = section.split("```bash\n", 1)[1].split("```", 1)[0]
        fixture = (
            "container_ids=(fixture)\n"
            "log_config=$1\n"
            "docker() { printf '%s\\n' \"$log_config\"; }\n"
        )
        for config, code in (
            ('{"max-size":"10m","max-file":"3"}', 0),
            ('{"max-size":"10m"}', 1),
            ('{"max-file":"3"}', 1),
        ):
            with self.subTest(config=config):
                log = '{"Type":"local","Config":' + config + "}"
                result = subprocess.run(
                    ["bash", "-c", fixture + recipe, "fixture", log],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(result.returncode, code, result.stderr)

    @classmethod
    def setUpClass(cls):
        cls.phase2 = HANDBOOK.read_text().split('id="k3s-phase-2"', 1)[1]
        cls.guard = cls.phase2.split("```bash\n", 1)[1].split("```", 1)[0]
        route = cls.phase2.split("\n5. ", 1)[1].split("\n6. ", 1)[0]
        cls.route_rollout, cls.route_rollback = (
            block.split("```", 1)[0] for block in route.split("```bash\n")[1:]
        )
        metrics = cls.phase2.split("\n6. ", 1)[1].split("\n#### ", 1)[0]
        cls.metrics_retire = metrics.split("```bash\n")[-1].split("```", 1)[0]

    def test_metrics_retirement_deletes_the_two_recorded_claims(self):
        stubs = r"""
prometheus_claim=fixture-prometheus
grafana_claim=fixture-grafana
kubectl() { printf '%s\n' "$@"; }
"""
        result = run_at("2026-12-15 19:55:00", stubs + self.metrics_retire)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "-n",
                "depositarai-metrics",
                "delete",
                "pvc",
                "fixture-prometheus",
                "fixture-grafana",
            ],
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
        cases = (
            ("19:36:59", 79, True, True),
            ("19:36:59", 80, True, False),
            ("19:37:00", 79, False, False),
        )
        for now, usage, measured, allowed in cases:
            with self.subTest(rollout=now, usage=usage):
                result = run_at(
                    f"2026-12-15 {now}",
                    self.guard
                    + stubs
                    + IMAGE_GUARD_STUB
                    + image_guard()
                    + f"image_usage={usage}\n"
                    + self.route_rollout,
                )
                self.assertEqual(allowed, result.returncode == 0, result)
                self.assertEqual(
                    measured, f"Measured {usage}%" in result.stdout
                )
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


class ShadowIndexRunbookTests(unittest.TestCase):
    def test_client_start_requires_fixture_hit_and_confirmed_write_block(self):
        phase2 = HANDBOOK.read_text().split('id="k3s-phase-2"', 1)[1]
        steps = phase2.split("\n   index=depositar-shadow-fixture", 1)[
            1
        ].split("\n   kubectl", 1)[0]
        stubs = r"""
SHADOW_QUERY_CURL_CONFIG=query.conf
SHADOW_ADMIN_CURL_CONFIG=admin.conf
SHADOW_VALUES=fixture-values
mode=$1
mutate() { shift 3; "$@"; }
helm() { printf '%s\n' upgraded; }
curl() {
  case ${!#} in
    */_search)
      [[ "$*" == *"$id"* ]] || return 1
      hit=$id
      [[ $mode != wrong-hit ]] || hit=wrong-id
      printf '{"timed_out":false,"_shards":{"failed":0},
        "hits":{"hits":[{"_index":"%s","_id":"%s"}]}}' "$index" "$hit"
      ;;
    */_settings*)
      blocked=true
      [[ $mode != no-block ]] || blocked=false
      printf '{"%s":{"settings":{"index.blocks.write":"%s"}}}' \
        "$index" "$blocked"
      ;;
    *) return 1 ;;
  esac
}
"""
        for mode in ("ok", "wrong-hit", "no-block"):
            with self.subTest(mode=mode):
                result = subprocess.run(
                    [
                        "bash",
                        "-euo",
                        "pipefail",
                        "-c",
                        stubs
                        + IMAGE_GUARD_STUB
                        + image_guard()
                        + "index=depositar-shadow-fixture"
                        + steps,
                        "test",
                        mode,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(mode == "ok", result.returncode == 0, result)
                self.assertEqual(mode == "ok", "upgraded" in result.stdout)


class CpuRunbookTests(unittest.TestCase):
    def setUp(self):
        phase2 = HANDBOOK.read_text().split(
            "#### 步驟 3 前的 Pod CPU 設定與回復", 1
        )[1]
        phase2 = phase2.split("#### 並行驗收步驟", 1)[0]
        self.cpu_apply, _, self.cpu_restore, self.cpu_retire = (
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
K3S_CONFIG=$CPU_STATE/config.yaml
K3S_DROPIN_DIR=$CPU_STATE/dropin
fault=$2
cpu_has() { test -f "$CPU_STATE/$1.done"; }
fail_on() {
  if [[ $1 == "$fault" ]]; then
    printf 'injected failure: %s\n' "$1" >&2
    return 1
  fi
}
undo_file() {
  local target=${!#}
  fail_on "$1:${target##*/}" && command "$@"
}
cp() { undo_file cp "$@"; }
mv() { undo_file mv "$@"; }
rmdir() { undo_file rmdir "$@"; }
rm() {
  local arg status=0
  local -a options=()
  for arg; do
    case "$arg" in
      -*) options+=("$arg") ;;
      *) undo_file rm "${options[@]}" "$arg" || status=1 ;;
    esac
  done
  return "$status"
}
systemctl() {
  local action="$*"
  case "$1" in
    show)
      if test -f "$CPU_STATE/$2.state"; then
        cat "$CPU_STATE/$2.state"
      else
        printf '%s\n' active
      fi
      return ;;
    daemon-reload)
      if cpu_has stop; then action=reload-k3s; else action=reload-slice; fi ;;
  esac
  fail_on "$action" || return
  case "$action" in
    'stop depositaraipods.slice')
      test -f "$SYSTEM_UNIT_DIR/$2" || return
      command rm -- "$CPU_SLICE_CGROUP/cgroup.events"
      command rmdir -- "$CPU_SLICE_CGROUP"
      printf '%s\n' inactive > "$CPU_STATE/$2.state" ;;
    'stop k3s') printf '%s\n' inactive > "$CPU_STATE/$2.state" ;;
    'start k3s')
      printf '%s\n' active > "$CPU_STATE/$2.state"
      local checkpoint
      checkpoint=$(cat "$CPU_STATE/checkpoint-path")
      if test ! -e "$checkpoint"; then
        printf '%s' original > "$checkpoint"
      fi ;;
  esac
  printf '%s\n' "$*"
}
kubectl() {
  fail_on "$*" || return
  case "$1" in
    cordon) printf '%s\n' true > "$CPU_STATE/current-unschedulable" ;;
    uncordon) printf '%s\n' false > "$CPU_STATE/current-unschedulable" ;;
  esac
  printf '%s\n' "$*"
}
stat() { printf '%s\n' cgroup2fs; }
"""

    def run_rollback(self, step, *, state=None, fault=""):
        return subprocess.run(
            [
                "bash",
                "-c",
                self.stubs + step,
                "rollback",
                str(state or self.state),
                fault,
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

    def test_apply_stops_before_mutations_on_bad_schedulability_read(self):
        stubs = r"""
set -euo pipefail
CPU_BACKUP=$1
CPU_CHECKPOINT=$CPU_BACKUP/cpu_manager_state
K3S_CONFIG=$CPU_BACKUP/original.yaml
PHASE2_CONFIG=$CPU_BACKUP/phase2.yaml
HOST_ASSETS=$CPU_BACKUP
SYSTEM_UNIT_DIR=$CPU_BACKUP/units
K3S_DROPIN_DIR=$CPU_BACKUP/dropin
K3S_NODE=fixture
DRAIN_TIMEOUT=1s
mkdir "$SYSTEM_UNIT_DIR"
touch "$K3S_CONFIG" "$PHASE2_CONFIG" \
  "$HOST_ASSETS/depositaraipods.slice" "$HOST_ASSETS/phase2-slice.conf"
kubectl() {
  if [[ $1 == get ]]; then
    printf '%s\n' '{"spec":{"unschedulable":false}}'
  else
    printf 'kubectl %s\n' "$1"
  fi
}
systemctl() { printf 'systemctl %s\n' "$1"; }
read_value=$2
read_status=$3
cat() {
  if [[ $1 == "$CPU_STATE/unschedulable" ]]; then
    printf '%s\n' 'injected schedulability read' >&2
    printf '%s\n' "$read_value"
    return "$read_status"
  fi
  command cat "$@"
}
"""
        for value, status in (("false", "1"), ("unknown", "0")):
            with (
                self.subTest(value=value, status=status),
                TemporaryDirectory() as state,
            ):
                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        stubs + self.cpu_apply,
                        "apply",
                        state,
                        value,
                        status,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertIn("injected schedulability read", result.stderr)
                self.assertEqual("", result.stdout, result)
                self.assertNotEqual(0, result.returncode, result)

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

    def test_retry_after_each_undo_failure(self):
        cases = {
            "stop k3s": "start-attempted",
            "cp:config.yaml": "config",
            "rm:config.done": "config",
            "rm:phase2-slice.conf": "dropin",
            "rm:dropin.done": "dropin",
            "rmdir:dropin": "dropin-dir",
            "rm:dropin-dir.done": "dropin-dir",
            "mv:phase2-checkpoint": "checkpoint",
            "mv:cpu_manager_state": "checkpoint",
            "rm:checkpoint.done": "checkpoint",
            "rm:start-attempted.done": "start-attempted",
            "reload-k3s": "stop",
            "start k3s": "stop",
            "rm:stop.done": "stop",
            "stop depositaraipods.slice": "slice",
            "rm:depositaraipods.slice": "slice",
            "reload-slice": "slice",
            "rm:slice.done": "slice",
        }
        schedulability = (
            ("true", {"cordon fixture": None}),
            (
                "false",
                {"uncordon fixture": "cordon", "rm:cordon.done": "cordon"},
            ),
        )
        for original, node_steps in schedulability:
            for fault, pending in (cases | node_steps).items():
                with self.subTest(original=original, fault=fault):
                    self.assert_rollback_retry(original, fault, pending)

    def test_retry_after_restart_preserves_regenerated_checkpoint(self):
        self.assert_rollback_retry(
            "false", "rm:stop.done", "stop", checkpoint_present=False
        )

    def assert_rollback_retry(
        self, original, fault, pending, *, checkpoint_present=True
    ):
        state = Path(self.enterContext(TemporaryDirectory()))
        (state / "dropin").mkdir()
        (state / "slice").mkdir()
        files = {
            "checkpoint-path": str(state / "cpu_manager_state"),
            "cpu_manager_state": "phase2",
            "k3s-config.yaml": "original",
            "config.yaml": "phase2",
            "dropin/phase2-slice.conf": "",
            "depositaraipods.slice": "",
            "slice/cgroup.events": "populated 0\n",
            "unschedulable": original,
            "current-unschedulable": (
                "false\n" if fault == "cordon fixture" else "true\n"
            ),
        }
        if checkpoint_present:
            files["checkpoint-present"] = ""
            files["before-checkpoint"] = "original"
        for name, value in files.items():
            (state / name).write_text(value)
        for step in (
            "stop",
            "start-attempted",
            "config",
            "dropin",
            "dropin-dir",
            "slice",
        ):
            (state / f"{step}.done").touch()
        if checkpoint_present:
            (state / "checkpoint.done").touch()
        if original == "false":
            (state / "cordon.done").touch()

        rollback = self.cpu_restore + self.cpu_retire
        first = self.run_rollback(rollback, state=state, fault=fault)
        self.assertNotEqual(0, first.returncode)
        self.assertIn(f"injected failure: {fault}", first.stderr)
        if pending is not None:
            self.assertTrue((state / f"{pending}.done").exists())
        if fault == "rm:phase2-slice.conf":
            self.assertTrue((state / "dropin/phase2-slice.conf").exists())
        if fault == "reload-slice":
            self.assertFalse((state / "depositaraipods.slice").exists())
            self.assertEqual(
                "true", (state / "current-unschedulable").read_text().strip()
            )

        retry = self.run_rollback(rollback, state=state)
        self.assertEqual(0, retry.returncode, retry.stderr)
        self.assertEqual("original", (state / "config.yaml").read_text())
        self.assertEqual("original", (state / "cpu_manager_state").read_text())
        self.assertEqual("phase2", (state / "phase2-checkpoint").read_text())
        self.assertEqual("active", (state / "k3s.state").read_text().strip())
        self.assertFalse((state / "dropin").exists())
        self.assertFalse((state / "depositaraipods.slice").exists())
        self.assertEqual([], list(state.glob("*.done")))
        self.assertEqual(
            original, (state / "current-unschedulable").read_text().strip()
        )
