"""Exercise the documented k3s maintenance guard with a fixed UTC clock."""

import ast
import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from search.operations.shared.paths import repository_root
from search.secrets import read_secret

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.integration, pytest.mark.dedicated]

ROOT = repository_root()
HANDBOOK = ROOT / "docs/guide/operations.md"
# Map any approved direct operator command's repository path to its rationale.
# The release transaction's guarded restoration uses saved annotations.
DIRECT_RESTART_ALLOWLIST: dict[str, str] = {}
KUBECTL = re.compile(r"\bkubectl[ \t]+((?:'[^']*'|\"[^\"]*\"|[^'\";|&\n])*)")
TEMPLATE_ANNOTATIONS = re.compile(
    r"/spec/template/metadata/annotations\b|"
    r"template[\"']?\s*:\s*\{?\s*[\"']?metadata[\"']?\s*:\s*\{?"
    r"[^}]*\bannotations\b"
)
FIXTURES = Path(__file__).with_name("fixtures")
IMAGE_GUARD_STUB = (
    Path(__file__)
    .with_name("image_guard_fixture.bash")
    .read_text(encoding="utf-8")
)


def direct_restart(args):
    command = " ".join(args)
    return " rollout restart " in f" {command} " or (
        "patch" in args and TEMPLATE_ANNOTATIONS.search(command)
    )


def command_terms(node):
    if isinstance(node, (ast.List, ast.Tuple)):
        return node.elts
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"kube", "call"}
    ):
        return [*node.args, *(item.value for item in node.keywords)]
    return ()


def python_kubectl_args(tree):
    for node in ast.walk(tree):
        args = [
            term.value
            if isinstance(term, ast.Constant) and isinstance(term.value, str)
            else ast.unparse(term)
            for term in command_terms(node)
        ]
        if args and (
            args[0].endswith("kubectl") or args[0] in {"rollout", "patch"}
        ):
            yield args


def has_direct_restart(source, *, python=False):
    for command in KUBECTL.findall(source.replace("\\\n", " ")):
        if direct_restart(shlex.split(command, comments=True)):
            return True
    return python and any(
        map(direct_restart, python_kubectl_args(ast.parse(source)))
    )


def operator_sources():
    for directory in ("docs", "deploy", "scripts", "search/operations"):
        for path in (ROOT / directory).rglob("*"):
            if (
                path.suffix in {".bash", ".md", ".py", ".sh", ".zsh"}
                and path.is_file()
            ):
                yield path


def read_fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def handbook_commands(anchor, fence="```"):
    section = HANDBOOK.read_text().split(f'id="{anchor}"', 1)[1]
    return section.split(f"{fence}bash\n", 1)[1].split(fence, 1)[0]


def image_guard():
    return handbook_commands("k3s-image-filesystem")


def release_guard():
    return handbook_commands("k3s-internal-tls")


def run_at(now, shell):
    epoch = int(datetime.fromisoformat(f"{now}+00:00").timestamp())
    return subprocess.run(
        [
            "bash",
            "-c",
            read_fixture("runbook_fixed_clock.sh") + shell,
            "phase2-test",
            str(epoch),
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


class ApiKeyTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.keys = self.root / "keys"
        self.keys.mkdir(mode=0o700)
        self.key = self.keys / "api_key"

    def create(self):
        return subprocess.run(
            ["bash", "-c", handbook_commands("k3s-api-key", "~~~")],
            cwd=ROOT,
            env={
                **os.environ,
                "API_KEY_FILE": str(self.key),
                "PATH": f"{self.root}:{os.environ['PATH']}",
            },
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_creates_a_valid_key_once(self):
        created = self.create()
        self.assertEqual(0, created.returncode, created.stderr)
        value = read_secret(self.key)
        self.assertNotIn(value, created.stdout + created.stderr)
        self.assertNotEqual(0, self.create().returncode)
        self.assertEqual(value, read_secret(self.key))
        self.assertEqual([self.key], list(self.keys.iterdir()))

    def test_does_not_follow_an_existing_link(self):
        target = self.root / "target"
        self.key.symlink_to(target)
        self.assertNotEqual(0, self.create().returncode)
        self.assertFalse(target.exists())
        self.assertEqual([self.key], list(self.keys.iterdir()))

    def test_refuses_an_incomplete_key(self):
        openssl = self.root / "openssl"
        for status in (0, 1):
            with self.subTest(status=status):
                openssl.write_text(
                    f'#!/bin/sh\nprintf abc >"$4"\nexit {status}\n'
                )
                openssl.chmod(0o700)
                self.assertNotEqual(0, self.create().returncode)
                self.assertEqual([], list(self.keys.iterdir()))


class RebuildInputTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.dictionary = self.root / "dictionary"
        templates = ROOT / "deploy/config/opensearch"
        shutil.copytree(templates / "dictionary", self.dictionary)
        self.settings = {
            name: (templates / name).read_text()
            for name in ("opensearch.yml", "roles.yml", "roles_mapping.yml")
        }
        self.users = (templates / "internal_users.yml.in").read_text()
        self.admin_hash = "$2y$12$" + "a" * 53
        kubectl = self.root / "kubectl"
        kubectl.write_text('#!/bin/sh\ncat "$INPUTS/$4.json"\n')
        kubectl.chmod(0o700)

    def check(self):
        users = self.users.replace("__ADMIN_HASH__", self.admin_hash)
        encoded_users = base64.b64encode(users.encode()).decode()
        for kind, data in (
            ("configmap", self.settings),
            ("secret", {"internal_users.yml": encoded_users}),
        ):
            (self.root / f"{kind}.json").write_text(json.dumps({"data": data}))
        return subprocess.run(
            ["bash", "-c", handbook_commands("k3s-catalog-bootstrap", "~~~")],
            cwd=ROOT,
            env={
                **os.environ,
                "PATH": f"{self.root}:{os.environ['PATH']}",
                "INPUTS": str(self.root),
                "DICTIONARY_DIR": str(self.dictionary),
                "STAGING_NAMESPACE": "fixture",
                "SETTINGS_CONFIGMAP": "settings",
                "TLS_SECRET": "tls",
            },
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def assert_refused(self):
        result = self.check()
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn("All files match.", result.stdout)

    def test_accepts_the_checkout_files_without_printing_the_hash(self):
        result = self.check()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(result.stdout.endswith("All files match.\n"))
        self.assertNotIn(self.admin_hash, result.stdout + result.stderr)

    def test_refuses_an_old_dictionary_that_matches_its_own_list(self):
        old = self.dictionary / "synonym.txt"
        listed = self.dictionary / "SHA256SUMS"
        before = hashlib.sha256(old.read_bytes()).hexdigest()
        old.write_text("old => older\n")
        after = hashlib.sha256(old.read_bytes()).hexdigest()
        listed.write_text(listed.read_text().replace(before, after))
        self.assert_refused()

    def test_refuses_changed_security_files(self):
        for name in self.settings:
            with self.subTest(name=name):
                original = self.settings[name]
                self.settings[name] += "extra: true\n"
                self.assert_refused()
                self.settings[name] = original
        original = self.users
        self.users = original.replace("reserved: true", "reserved: false")
        self.assert_refused()
        self.users = original
        for value in ("$2y$10$" + "a" * 53, "__ADMIN_HASH__", ""):
            with self.subTest(admin_hash=value):
                self.admin_hash = value
                self.assert_refused()


class RunbookTests(unittest.TestCase):
    def test_operator_sources_use_helm_for_deployment_restarts(self):
        violations = {
            path.relative_to(ROOT).as_posix()
            for path in operator_sources()
            if has_direct_restart(
                path.read_text(encoding="utf-8"), python=path.suffix == ".py"
            )
        }
        self.assertEqual(violations, set(DIRECT_RESTART_ALLOWLIST))

    def test_restart_guard_recognizes_shell_and_python_commands(self):
        for source, python in (
            ("kubectl -n fixture rollout restart deployment/web", False),
            ("kubectl rollout \\\n  restart deployment/web", False),
            (
                "kubectl patch deploy/web -p "
                '\'{"spec":{"template":{"metadata":{"annotations":{}}}}}\'',
                False,
            ),
            (
                'subprocess.run(["kubectl", "rollout",\n'
                '    "restart", "deployment/web"])',
                True,
            ),
            (
                'self.kube("patch", "deploy/web", "-p", '
                '"/spec/template/metadata/annotations")',
                True,
            ),
        ):
            with self.subTest(source=source):
                self.assertTrue(has_direct_restart(source, python=python))
        self.assertFalse(
            has_direct_restart("kubectl rollout status deployment/web")
        )
        self.assertFalse(
            has_direct_restart(
                'kubectl patch deploy/web -p \'{"spec":{"replicas":0}}\''
            )
        )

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
        body = HANDBOOK.read_text().split('id="k3s-maintenance-window"', 1)[1]
        cls.guard = body.split("```bash\n", 1)[1].split("```", 1)[0]

    def test_forward_mutation_obeys_the_window_and_total_budget(self):
        cases = (
            ("2026-12-15 04:29:59", False),
            ("2026-12-15 04:30:00", True),
            ("2026-12-15 19:09:59", True),
            ("2026-12-15 19:10:00", False),
            ("2026-12-15 19:24:59", False),
            ("2026-12-15 19:25:00", False),
            ("2026-12-15 20:45:59", False),
            ("2026-12-15 20:47:59", False),
            ("2026-12-15 20:48:00", True),
            ("2026-12-16 19:10:00", False),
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
            "2026-12-15 19:09:00",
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

    def test_release_guard_refuses_inside_a_shell_conditional(self):
        result = run_at(
            "2026-12-15 18:56:59",
            "helm() { printf '%s\\n' \"$1\"; }\n"
            + IMAGE_GUARD_STUB
            + image_guard()
            + release_guard()
            + "k3s_release_conditional_probe\n",
        )
        self.assertEqual(0, result.returncode, result)
        self.assertEqual("", result.stdout)

    def test_release_preserves_the_recorded_slot_or_blocks_upgrade(self):
        stubs = r"""
helm() { printf '%s %s\n' "$1" "${@: -1}" >&2; printf '%s\n' "$1"; }
"""
        for refusal in (0, 1):
            with self.subTest(refusal=refusal):
                result = run_at(
                    "2026-12-15 19:36:59",
                    stubs
                    + IMAGE_GUARD_STUB
                    + image_guard()
                    + release_guard()
                    + f"slot_refusal={refusal}\n"
                    + "k3s_release fixture fixture fixture-refresh-root "
                    "--set-string cutover.refreshSlot=seed\n",
                )
                self.assertEqual(refusal, result.returncode, result)
                slot = "cutover.refreshSlot=0123456789abcdef"
                expected = [f"template {slot}"]
                if not refusal:
                    expected.append(f"upgrade {slot}")
                self.assertEqual(expected, result.stderr.splitlines())

    def test_recovery_identity_reads_the_recorded_release_and_route(self):
        section = HANDBOOK.read_text().split('id="k3s-serving-identity"', 1)[1]
        recipe = section.split("```sh\n", 1)[1].split("```", 1)[0]
        stubs = """
set -e
HELM_RELEASE=fixture-release
SITE_NAMESPACE=fixture-namespace
helm() { echo "helm $*"; }
kubectl() { echo "kubectl $*"; }
"""
        result = run_at("2026-12-15 19:55:00", stubs + recipe)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "helm history fixture-release --namespace fixture-namespace",
                "kubectl --namespace fixture-namespace get service "
                "conversation-api -o "
                'jsonpath={.spec.selector.depositarai-catalog-slot}{"\\n"}',
                "kubectl --namespace fixture-namespace get endpointslices "
                "-l kubernetes.io/service-name=conversation-api",
            ],
        )


class CpuRunbookTests(unittest.TestCase):
    def setUp(self):
        cpu = HANDBOOK.read_text().split('id="k3s-pod-cpu"', 1)[1]
        cpu = cpu.split('id="k3s-office-mtls-preflight"', 1)[0]
        self.cpu_apply, _, self.cpu_restore, self.cpu_retire = (
            block.split("```", 1)[0] for block in cpu.split("```sh\n")[1:]
        )
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.checkpoint = self.state / "cpu_manager_state"
        (self.state / "checkpoint-path").write_text(str(self.checkpoint))

    def run_rollback(self, step, *, state=None, fault=""):
        return subprocess.run(
            [
                "bash",
                "-c",
                read_fixture("cpu_rollback_commands.sh") + step,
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
        stubs = read_fixture("cpu_apply_schedulability.sh")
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
