"""Exercise the documented k3s maintenance guard with a fixed UTC clock."""

import ast
import fcntl
import json
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from functools import partial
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


def in_checkout(home, command, **names):
    """Run commands for a person whose home has this ~/depositarAI."""
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", command],
        cwd=f"{home}/depositarAI",
        env=os.environ | {"HOME": home} | names,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.splitlines()


COMMIT = (
    "git -c user.name=test -c user.email=test@example.org"
    " -c commit.gpgsign=false commit --quiet -m test"
)


class RunbookTests(unittest.TestCase):
    def test_handbook_stays_under_the_whole_heading(self):
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "guide.md"
            page.write_text(
                "## Before # Read\n"
                "### Read\n#### Details\n```sh\n# Example\nfirst\n```\n"
                "### Next\n```sh\nsecond\n```\n"
                "## End\n```sh\nthird\n```\n"
            )
            self.assertEqual(
                "# Example\nfirst\n", commands_under(page, "Read")
            )
            for heading in ("Read", "Next"):
                with self.assertRaises(IndexError):
                    commands_under(page, heading, block=2)

    def test_nightly_log_is_on_the_operations_page(self):
        # The two difference commands belong to a subsection.
        with self.assertRaises(IndexError):
            commands_under(
                "nightly-refresh.md", "See whether it worked", block=3
            )
        log = commands_under(
            "../operations.md", "Did the nightly refresh work?"
        )
        self.assertIn("journalctl", log)

    def test_recovery_compares_only_complete_api_reads(self):
        for page, heading in (
            ("recovery.md", "See what is running"),
            ("recovery.zh-TW.md", "查看網站的執行狀態"),
        ):
            save = commands_under(page, heading, block=2)
            compare = commands_under(page, heading, block=3)
            for before, after in (
                ("service", "service"),
                ("pods", "pods"),
                ("pods", "ok"),
                ("ok", "pods"),
                ("ok", "late"),
                ("empty", "empty"),
                ("ok", "unready"),
                ("ok", "terminating"),
                ("ok", "two"),
                ("ok", "ok"),
            ):
                with self.subTest(page=page, before=before, after=after):
                    self.check_api_reads(save, compare, before, after)

    def check_api_reads(self, save, compare, before, after):
        with tempfile.TemporaryDirectory() as folder:
            stubs = read_fixture("api_reads.sh") + (
                f"export TMPDIR={shlex.quote(folder)} SITE_NAMESPACE=fixture "
                f"failure={before}\n"
            )
            switch = f"\necho save=$? >&2\nfailure={after}\n"
            result = run_at(
                "2026-12-15 19:55:00", stubs + save + switch + compare
            )
            self.assertEqual(before == "ok", bool(os.listdir(folder)))
        success = "The same API gets the searches."
        matched = before == after == "ok"
        self.assertEqual(matched, success in result.stdout)
        self.assertEqual(matched, result.returncode == 0)
        self.assertIn(f"save={int(before != 'ok')}", result.stderr)
        self.assertIn("service", result.stderr)
        if before == "pods":
            self.assertIn('"api"', result.stdout)
            self.assertIn("pods", result.stderr)

    def test_handover_lists_withdrawals_as_the_refresh_user(self):
        for suffix, heading in (
            ("", "When a colleague leaves"),
            (".zh-TW", "維運人員離職時"),
        ):
            page = (PAGES.parent / f"operations{suffix}.md").read_text()
            section = page.split(f"## {heading}\n", 1)[1].split("## ", 1)[0]
            (command,) = re.findall(r"`([^`]*withdrawals [^`]+)`", section)
            self.assertEqual(
                shlex.split(command),
                [
                    "as_refresh",
                    "python3",
                    "-I",
                    "-B",
                    "scripts/depositarai.py",
                    "withdrawals",
                    "$REFRESH_CONFIG",
                    "list",
                ],
            )

    def test_rebuild_marks_new_folder_with_or_without_a_namespace(self):
        for page, heading in (
            ("recovery.md", "Rebuild from empty storage"),
            ("recovery.zh-TW.md", "從零重建"),
        ):
            recipe = commands_under(page, heading, block=2)
            for state in ("existing", "absent", "failed"):
                with self.subTest(page=page, state=state):
                    self.check_rebuild(recipe, state)

    def check_rebuild(self, recipe, state):
        stubs = read_fixture("rebuild_commands.sh") + (
            f"SITE_NAMESPACE=fixture HELM_RELEASE=fixture state={state}\n"
        )
        result = run_at("2026-12-15 19:55:00", stubs + recipe)
        self.assertEqual(result.returncode == 0, state != "failed")
        expected = {
            "existing": ["label", "folder", "mark"],
            "absent": ["folder", "mark"],
            "failed": [],
        }
        self.assertEqual(result.stdout.splitlines(), expected[state])

    def test_only_a_process_with_the_lease_is_shown(self):
        recipe = commands_under("release.md", "If somebody else has the lease")
        with tempfile.TemporaryDirectory() as folder:
            lease = Path(folder) / "site.lock"
            sudo = Path(folder) / "sudo"
            sudo.write_text('#!/bin/sh\nexec "$@"\n')
            sudo.chmod(0o755)
            env = os.environ | {
                "PATH": f"{folder}:{os.environ['PATH']}",
                "SITE_LEASE": str(lease),
            }

            def holders():
                shown = subprocess.run(
                    ["bash", "-c", recipe],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                return [line.split()[0] for line in shown.stdout.splitlines()]

            with lease.open("w") as held:
                self.assertEqual([], holders())
                fcntl.flock(held, fcntl.LOCK_EX)
                self.assertEqual([str(os.getpid())], holders())

    def test_only_images_that_nothing_needs_are_offered_for_deletion(self):
        unused = [
            f"sha256:{name}  1500 MB  {image}"
            for name, image in (
                ("oldest5555555", "example.org/site/api@sha256:revision-5"),
                ("tagged6666666", "docker.io/example/tool:v1"),
                ("prefix777777", "docker.io/example/off:v"),
                ("other8888888", "example.org/example/off:v2"),
            )
        ]
        stubs = read_fixture("node_images.sh")
        for page, title in (
            ("recovery.md", "The disk with the images"),
            ("recovery.zh-TW.md", "存放映像的磁碟"),
        ):
            recipe = commands_under(page, title, block=2)
            recipe = recipe.replace("RUNNING= ", "RUNNING=7 ")
            both = recipe.replace("BEFORE= ", "BEFORE=6 ")
            for empty, command in (
                ("", both),
                ("", recipe),
                ("helm 7", both),
                ("helm 6", both),
                ("kubectl", both),
                ("sudo", both),
            ):
                works = command == both and not empty
                with self.subTest(page=page, empty=empty, works=works):
                    result = run_at(
                        "2026-12-15 19:55:00",
                        f"EMPTY={shlex.quote(empty)}\n{stubs}{command}",
                    )
                    self.assertEqual(
                        unused if works else [], result.stdout.splitlines()
                    )
                    self.assertEqual(works, result.returncode == 0)
                    self.assertEqual(works, not result.stderr)

    def test_an_empty_volume_for_the_quotas_deletes_only_their_files(self):
        for page, title in (
            ("recovery.md", "The data of the site"),
            ("recovery.zh-TW.md", "網站的資料"),
        ):
            recipe = commands_under(page, title, block=2)
            for known in (True, False):
                with (
                    self.subTest(page=page, known=known),
                    tempfile.TemporaryDirectory() as folder,
                ):
                    files = Path(folder) / "appendonlydir"
                    files.mkdir()
                    (files / "appendonly.aof.manifest").touch()
                    stubs = read_fixture("quota_volume.sh")
                    result = run_at(
                        "2026-12-15 19:55:00",
                        f"VOLUME={shlex.quote(folder) if known else ''}\n"
                        + stubs
                        + recipe,
                    )
                    self.assertEqual(known, result.returncode == 0)
                    self.assertEqual(known, not files.exists())
                    self.assertTrue(Path(folder).exists())
                    steps = ["scale 0", "deleted"]
                    self.assertEqual(
                        steps + ["scale 1"] * known,
                        result.stdout.splitlines(),
                    )

    def test_only_a_checkout_of_the_running_version_is_kept(self):
        recipe = commands_under("update-the-site.md", "Keep what runs now")
        with tempfile.TemporaryDirectory() as home:
            bash = partial(in_checkout, home)
            program = Path(home, "depositarAI/scripts/depositarai.py")
            program.parent.mkdir(parents=True)
            program.write_text("import os\nprint(os.environ['SITE'])\n")
            Path(home, "my-site").mkdir()
            Path(home, "my-site/site.yaml").touch()
            bash(f"git init --quiet && git add . && {COMMIT}")
            [commit] = bash("git rev-parse HEAD")
            for other in ("0" * 40, None):
                with (
                    self.subTest(other=other),
                    self.assertRaises(subprocess.CalledProcessError),
                ):
                    bash(recipe, SITE=json.dumps({"commit": other}))
            self.assertEqual([], list(Path(home).glob("my-site-before.*")))
            [copy] = bash(recipe, SITE=json.dumps({"commit": commit}))
            self.assertEqual(f"{commit}\n", Path(copy, "commit").read_text())
            self.assertTrue(Path(copy, "site/site.yaml").exists())

    def test_the_way_back_finds_the_copy_and_both_recipes(self):
        title = "Go back to the version before"
        recipe = "src/depositarai/catalog/build/identity.py"
        with tempfile.TemporaryDirectory() as home:
            bash = partial(in_checkout, home)
            file = Path(home, "depositarAI", recipe)
            file.parent.mkdir(parents=True)
            bash("git init --quiet")
            commits = []
            for number in (6, 7):
                file.write_text(f"RECIPE_VERSION = {number}\n")
                bash(f"git add src && {COMMIT}")
                commits += bash("git rev-parse HEAD")
                copy = Path(home, f"my-site-before.{9 - number}")
                copy.mkdir()
                note = copy / "commit"
                note.write_text(f"{commits[-1]}\n")
                minutes = (number - 5) * 60
                os.utime(note, (minutes, minutes))
            old, new = commits
            backup = f"{home}/my-site-before.3"
            # The checkout can be at a version that never ran.
            file.write_text("RECIPE_VERSION = 8\n")
            bash(f"git add src && {COMMIT}")
            self.assertEqual(
                [
                    f"1970-01-01 00:02 {home}/my-site-before.2/commit {new}",
                    f"1970-01-01 00:01 {backup}/commit {old}",
                ],
                bash(commands_under("update-the-site.md", title, block=2)),
            )
            for command, names in (
                (
                    commands_under("update-the-site.md", title, block=5),
                    {"backup": backup, "running": new},
                ),
                (
                    commands_under("release.md", "Go back", block=4),
                    {"GOOD_COMMIT": old, "COMMIT": new},
                ),
            ):
                numbers = [line[-1] for line in bash(command, **names)]
                self.assertEqual(["6", "7"], numbers)

    def test_a_version_that_helm_cannot_read_is_never_a_commit(self):
        commit = "a" * 40

        def output(commands):
            stubs = read_fixture("unreadable_versions.sh")
            return subprocess.run(
                ["bash", "-c", stubs + commands],
                env=os.environ | {"COMMIT_OF_THE_SITE": commit},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            ).stdout.splitlines()

        for page, title, block in (
            ("update-the-site.md", "Go back to the version before", 1),
            ("release.md", "Go back", 2),
        ):
            with self.subTest(page=page):
                self.assertEqual(
                    [
                        "1 superseded a unknown",
                        "2 superseded b unknown",
                        f"3 deployed c {commit}",
                    ],
                    output(commands_under(page, title, block=block)),
                )
        for page, title in (
            ("../operations.md", "Names in the commands"),
            ("../operations.zh-TW.md", "指令中的名稱"),
        ):
            names = commands_under(page, title, block=2)
            with self.subTest(page=page):
                shell = f"\n{names}\nas_refresh date"
                started = output(f"HELM_RELEASE=site{shell}")
                self.assertTrue(started[-1].endswith(f" {commit} date"))
                self.assertEqual([], output(f"HELM_RELEASE=broken{shell}"))

    def test_rollback_restores_a_catalog_before_switching_code(self):
        for suffix, title in (
            ("", "Restore the previous catalog"),
            (".zh-TW", "換回前一份資料集目錄"),
        ):
            command = commands_under(f"recovery{suffix}.md", title)
            self.assertIn(
                'k3s-refresh "$REFRESH_CONFIG" --use-previous', command
            )
        for page, title in (
            ("update-the-site", "Go back to the version before"),
            ("release", "Go back"),
        ):
            text = (PAGES / f"{page}.md").read_text()
            steps = text.split(f"## {title}\n", 1)[1]
            stop = steps.index("disable --now")
            restore = steps.index("#restore-the-previous-catalog")
            switch = steps.index("git switch --detach")
            self.assertLess(stop, restore)
            self.assertLess(restore, switch)
            self.assertNotIn("release.md#go-back)", steps[:switch])

    def test_the_source_is_asked_before_the_site_opens_again(self):
        check = 'withdrawals "$REFRESH_CONFIG" check'
        for page, finish, restore in (
            (
                "recovery.md",
                "Finish an interrupted refresh",
                "Restore the previous catalog",
            ),
            (
                "recovery.zh-TW.md",
                "完成中斷的每晚更新",
                "換回前一份資料集目錄",
            ),
        ):
            with self.subTest(page=page):
                text = (PAGES / page).read_text()
                part = text.split(f"## {finish}\n", 1)[1].split("\n## ")[0]
                back = part.split('"$REFRESH_CONFIG" --rollback', 1)[1]
                asked, opening = back.split(check, 1)
                self.assertIn('id="ask-the-source-again"', asked)
                self.assertIn("`checked`", opening)
                for way in (
                    "after-a-restart-of-the-machine",
                    "when-you-are-done",
                ):
                    self.assertNotIn(f"(#{way})", asked)
                    self.assertIn(f"(#{way})", opening)
                part = text.split(f"### {restore}\n", 1)[1].split("\n## ")[0]
                self.assertIn(
                    "(#ask-the-source-again)",
                    part.split("--use-previous", 1)[1],
                )
        # These pages open the site after the same step.
        for page in ("release.md", "update-the-site.md"):
            text = " ".join((PAGES / page).read_text().split())
            link = text.index("(recovery.md#restore-the-previous-catalog)")
            self.assertIn("only after `checked`", text[link : link + 250])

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
