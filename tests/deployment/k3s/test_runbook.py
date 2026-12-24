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
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.operations.deployment.k3s_refresh_record import start_on
from depositarai.operations.shared.paths import repository_root
from depositarai.secrets import read_secret

ROOT = repository_root()
PAGES = ROOT / "docs/guide/operations"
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
    for directory in (
        "docs",
        "deploy",
        "scripts",
        "src/depositarai/operations",
    ):
        for path in (ROOT / directory).rglob("*"):
            if (
                path.suffix in {".bash", ".md", ".py", ".sh", ".zsh"}
                and path.is_file()
            ):
                yield path


def read_fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def handbook_commands(page, heading):
    """Return the first commands under this heading of an operations page."""
    _, section = (PAGES / page).read_text().split(f"# {heading}\n", 1)
    return re.search(r"^ *```(?:ba)?sh\n(.*?)```$", section, re.M | re.S)[1]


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
            [
                "bash",
                "-c",
                handbook_commands("install.md", "Create the API key"),
            ],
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
            [
                "bash",
                "-c",
                handbook_commands(
                    "install.md", "Fill in the settings of OpenSearch"
                ),
            ],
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

    def test_accepts_the_administrator_that_the_guide_creates(self):
        htpasswd = self.root / "htpasswd"
        htpasswd.write_text(
            '#!/bin/sh\n[ "$*" = "-niBC 12 admin" ] || exit 1\n'
            '[ "$(wc -c)" = 64 ] || exit 1\n'
            f"printf 'admin:%s\\n\\n' '{self.admin_hash}'\n"
        )
        htpasswd.chmod(0o700)
        password, users = self.root / "password", self.root / "users"
        commands = handbook_commands(
            "install.md", "Create the administrator of the index"
        )

        def create():
            return subprocess.run(
                ["bash", "-c", commands],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": f"{self.root}:{os.environ['PATH']}",
                    "SHADOW_ADMIN_FILE": str(password),
                    "INDEX_USERS_FILE": str(users),
                },
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )

        created = create()
        self.assertEqual(0, created.returncode, created.stderr)
        value = read_secret(password)
        self.assertNotIn(value, created.stdout + created.stderr)
        self.users = users.read_text()
        self.assertEqual(0, self.check().returncode)
        for existing in (password, users):
            password.unlink(missing_ok=True)
            users.unlink(missing_ok=True)
            existing.write_text("earlier")
            stopped = create()
            self.assertEqual(1, stopped.returncode)
            self.assertIn(f"{existing} exists already", stopped.stderr)
            self.assertEqual("earlier", existing.read_text())
            self.assertFalse(password.exists() and users.exists())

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
        recipe = handbook_commands("visitor-data.md", "Set up the deletion")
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
        cls.guard = handbook_commands(
            "recovery.md", "Check that the time is enough"
        )

    def test_forward_mutation_obeys_the_window_and_total_budget(self):
        refresh = start_on(date(2026, 12, 15))
        # The refresh keeps five minutes free before its start.
        closes = refresh - timedelta(minutes=5)
        opens = refresh + timedelta(minutes=78)
        second = timedelta(seconds=1)
        budget = 3 * timedelta(seconds=300)
        cases = (
            (datetime(2026, 12, 15, 4, 29, 59, tzinfo=timezone.utc), False),
            (datetime(2026, 12, 15, 4, 30, tzinfo=timezone.utc), True),
            (closes - budget - second, True),
            (closes - budget, False),
            (closes - second, False),
            (closes, False),
            (opens - second, False),
            (opens, True),
            (closes - budget + timedelta(days=1), False),
        )
        for now, allowed in cases:
            with self.subTest(now=now):
                result = run_at(
                    f"{now:%F %T}",
                    self.guard + "\nmutate 300 300 300 printf changed",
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

    def test_recovery_identity_reads_the_recorded_release_and_route(self):
        recipe = handbook_commands("recovery.md", "See what is running")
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
