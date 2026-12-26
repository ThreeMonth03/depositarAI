"""Exercise the documented k3s maintenance guard with a fixed UTC clock."""

import ast
import re
import shlex
import subprocess
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from depositarai.operations.deployment.refresh.record import start_on
from depositarai.operations.shared.paths import repository_root
from tests.support.handbook import PAGES, commands_under

ROOT = repository_root()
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


def run_at(now, shell):
    epoch = int(datetime.fromisoformat(f"{now}+00:00").timestamp())
    return subprocess.run(
        [
            "bash",
            "-c",
            read_fixture("runbook_fixed_clock.sh") + shell,
            "k3s-test",
            str(epoch),
        ],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


class RunbookTests(unittest.TestCase):
    def test_rollback_restores_a_catalog_before_switching_code(self):
        for suffix, title in (
            ("", "Restore the previous catalog"),
            (".zh-TW", "換回前一份資料集目錄"),
        ):
            command = commands_under(f"recovery{suffix}.md", title)
            self.assertIn(
                'k3s-refresh "$REFRESH_CONFIG" --use-previous', command
            )
            for page, anchor in (
                ("update-the-site", "go-back-to-the-version-before"),
                ("release", "go-back"),
            ):
                text = (PAGES / f"{page}{suffix}.md").read_text()
                steps = text.split(
                    f"## {anchor.replace('-', ' ').capitalize()}\n"
                    if not suffix
                    else f'id="{anchor}"',
                    1,
                )[1]
                stop = steps.index("disable --now")
                restore = steps.index("#restore-the-previous-catalog")
                switch = steps.index("git switch --detach")
                self.assertLess(stop, restore)
                self.assertLess(restore, switch)
                self.assertNotIn("release.md#go-back)", steps[:switch])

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

    @classmethod
    def setUpClass(cls):
        cls.guard = commands_under(
            "../../development/OUR_SITE.md", "Check that the time is enough"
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
        recipe = commands_under("recovery.md", "See what is running")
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
                "-l kubernetes.io/service-name=conversation-api -o "
                "jsonpath={range .items[*].endpoints[*]}{.targetRef.name} "
                '{.conditions.ready}{"\\n"}{end}',
            ],
        )
