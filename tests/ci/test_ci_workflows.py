from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from scripts.ci import ci_image_scope, registry
from scripts.ci.verify_main_tree import READY_GATES
from search.operations.shared.paths import repository_root
from tests.support.ci_workflow import workflow_program

pytestmark = pytest.mark.integration

ROOT = repository_root()
WORKFLOWS = ROOT / ".github/workflows"
PR_ACTIVITY_TYPES = ("opened", "synchronize", "reopened", "ready_for_review")
DRAFT_GATE = "github.event.pull_request.draft != true"
SARIF_UPLOAD_GATE = (
    "(github.event_name != 'push' || needs.inventory.outputs.images != '[]' "
    "|| needs.inventory.outputs.releases != '[]')"
)
FULL_PUSH_GATE = (
    "(github.event_name != 'push' || needs.main-mode.outputs.mode != 'light')"
)
FULL_PUSH_WORKFLOWS = ci_image_scope.FULL_PUSH_WORKFLOWS
CONDITION_TOKENS = re.compile(
    r"\bgithub\.event_name\s*(==|!=)\s*'([a-z_]+)'|"
    r"'(?:[^']|'')*'|&&|\|\||!(?!=)",
    re.I,
)
LOGICAL_OPERATORS = {"&&": " and ", "||": " or ", "!": " not "}
SKIP_OVERRIDE = re.compile(r"(?:!\s*cancelled|\balways)\s*\(\s*\)", re.I)
WEBSITE_SUITES = (
    ("oss-policy", "OSS_POLICY"),
    ("oss-policy-native", "OSS_POLICY_NATIVE"),
    ("oss-policy-runtime", "OSS_POLICY_RUNTIME"),
    ("oss-policy-common", "OSS_POLICY_COMMON"),
    ("oss-gateway", "OSS_GATEWAY"),
    ("oss-gateway-b", "OSS_GATEWAY_B"),
    ("browser", "BROWSER"),
    ("fixture", "FIXTURE"),
)


WEBSITE_SHARDS = {
    "oss-policy": "anubis",
    "oss-policy-native": "native",
    "oss-policy-runtime": "runtime",
    "oss-gateway": "a",
    "oss-gateway-b": "b",
}


def workflow_jobs(name):
    workflow = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text())
    return workflow["jobs"]


def workflow_job_steps(name):
    return {
        job: config.get("steps", [])
        for job, config in workflow_jobs(name).items()
    }


def literal_run_blocks(source: str) -> list[str]:
    """Extract literal shell blocks from this repository's workflow files."""
    lines = source.splitlines()
    blocks = []
    for index, line in enumerate(lines):
        if line.strip().removeprefix("- ") not in {
            "run: |",
            "run: |-",
            "run: |+",
        }:
            continue
        indentation = len(line) - len(line.lstrip())
        body = []
        for following in lines[index + 1 :]:
            if following.strip():
                current = len(following) - len(following.lstrip())
                if current <= indentation:
                    break
            body.append(following)
        blocks.append(textwrap.dedent("\n".join(body)) + "\n")
    return blocks


# A container step without a shell runs as `sh -e {0}`, and the image's sh
# rejects these Bash features.
BASH_ONLY_SYNTAX = {
    "pipefail": r"\bpipefail\b",
    "[[ test": r"\[\[",
    "array": (
        r"\b[A-Za-z_]\w*\+?=\(|\$\{[A-Za-z_]\w*\[|"
        r"\b(?:declare|local|readonly) -[aA]\b|\b(?:readarray|mapfile)\b"
    ),
    "ANSI-C quote": r"\$'",
    "process substitution": r"[<>]\(",
    "source": r"(?m)(?:^|[;&|({]|\bthen|\bdo|\belse)\s*source\s",
}
# run-as-ci-user.sh runs the step file with Bash. offline.py executes the
# shell command that follows it.
BASH_WRAPPERS = ("bash scripts/ci/run-as-ci-user.sh ",)
COMMAND_WRAPPERS = ("python3 -B -m scripts.ci.offline ",)
# Options such as `-o pipefail` take a lowercase argument.
BASH_COMMAND = re.compile(r"bash(?: -\S+(?: [a-z]+)?)* \{0\}")


def bash_only_syntax(script: str) -> list[str]:
    return [
        name
        for name, pattern in BASH_ONLY_SYNTAX.items()
        if re.search(pattern, script)
    ]


def runs_with_bash(shell: str | None) -> bool:
    if shell is None:
        return False
    for wrapper in COMMAND_WRAPPERS:
        shell = shell.removeprefix(wrapper)
    return (
        shell == "bash"
        or shell.startswith(BASH_WRAPPERS)
        or BASH_COMMAND.fullmatch(shell) is not None
    )


def default_shell(definition: dict, inherited: str | None) -> str | None:
    defaults = definition.get("defaults", {}).get("run", {})
    return defaults.get("shell", inherited)


def container_run_steps():
    """Yield each run step of a container job with its effective shell."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        inherited = default_shell(workflow, None)
        for name, job in workflow["jobs"].items():
            if "container" not in job:
                continue
            shell = default_shell(job, inherited)
            for index, step in enumerate(job.get("steps", [])):
                if "run" in step:
                    label = step.get("name", step.get("id", str(index)))
                    yield (
                        f"{path.name}:{name}",
                        label,
                        step.get("shell", shell),
                        step["run"],
                    )


class TestInventoryTests(unittest.TestCase):
    def test_every_test_module_is_named_by_a_ci_command(self) -> None:
        # Collecting the whole tree measures nothing, so the child skips the
        # coverage tracer that the covered lanes pass to every subprocess.
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"COVERAGE_PROCESS_CONFIG", "COVERAGE_PROCESS_START"}
        }
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "--check-test-tiers",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)


def pull_request_workflows():
    for path in sorted(WORKFLOWS.iterdir()):
        if path.suffix not in {".yml", ".yaml"}:
            continue
        # BaseLoader leaves the GitHub Actions "on" key as a string.
        workflow = yaml.load(path.read_text(encoding="utf-8"), yaml.BaseLoader)
        events = workflow["on"]
        if isinstance(events, str):
            events = [events]
        for event in ("pull_request", "pull_request_target"):
            if event in events:
                options = events[event] if isinstance(events, dict) else {}
                yield path.name, event, options or {}, workflow


def event_condition_value(node: ast.expr) -> bool | None:
    """Evaluate boolean operators with other contexts treated as unknown."""
    if isinstance(node, ast.BoolOp):
        decisive = isinstance(node.op, ast.Or)
        results = [event_condition_value(value) for value in node.values]
        if decisive in results:
            return decisive
        return None if None in results else not decisive
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        result = event_condition_value(node.operand)
        return None if result is None else not result
    if isinstance(node, ast.Name):
        return {"true": True, "false": False}.get(node.id.lower())
    return None


def event_skips_job(condition: str, event: str) -> bool:
    def substitute(match: re.Match[str]) -> str:
        operator, name = match.groups()
        if operator is not None:
            matches = name.lower() == event
            enabled = matches if operator == "==" else not matches
            return "true" if enabled else "false"
        return LOGICAL_OPERATORS.get(match[0], match[0])

    condition = condition.strip().removeprefix("${{").removesuffix("}}")
    expression = CONDITION_TOKENS.sub(substitute, condition)
    node = ast.parse(expression.strip() or "true", mode="eval").body
    return event_condition_value(node) is False


def job_ancestors(jobs: dict, name: str) -> set[str]:
    ancestors = set()
    pending = [name]
    while pending:
        needs = jobs[pending.pop()].get("needs", [])
        direct = {needs} if isinstance(needs, str) else set(needs)
        pending.extend(direct - ancestors)
        ancestors.update(direct)
    return ancestors


class WorkflowSyntaxTests(unittest.TestCase):
    def test_pr_event_guards_account_for_boolean_conditions(self) -> None:
        for condition, skipped in (
            ("github.event_name != 'pull_request'", True),
            ("!(github.event_name == 'pull_request')", True),
            (
                "${{ github.event_name == 'push' || "
                "github.event_name == 'schedule' }}",
                True,
            ),
            (
                "github.event_name == 'push' || "
                "needs.inventory.result == 'success'",
                False,
            ),
        ):
            with self.subTest(condition=condition):
                self.assertIs(
                    event_skips_job(condition, "pull_request"), skipped
                )

    def test_pr_jobs_can_run_with_all_their_ancestors(self) -> None:
        for workflow, event, _, definition in pull_request_workflows():
            jobs = definition["jobs"]
            conditions = {
                name: job.get("if", "") for name, job in jobs.items()
            }
            skipped = {
                name
                for name, condition in conditions.items()
                if event_skips_job(condition, event)
            }
            for name in sorted(jobs.keys() - skipped):
                if SKIP_OVERRIDE.search(conditions[name]):
                    continue
                with self.subTest(workflow=workflow, event=event, job=name):
                    self.assertFalse(
                        skipped & job_ancestors(jobs, name),
                        "Event-skipped ancestors suppress downstream jobs "
                        "unless they use !cancelled() or always().",
                    )

    def test_full_and_light_workflows_trigger_on_main_push(self) -> None:
        push = set()
        for path in WORKFLOWS.glob("*.yml"):
            workflow = yaml.load(path.read_text(), yaml.BaseLoader)
            if "push" in workflow["on"]:
                push.add(path.stem)
                self.assertEqual(["main"], workflow["on"]["push"]["branches"])
        self.assertEqual(
            {"main-push", "docs", "duplication", "container-images"}
            | FULL_PUSH_WORKFLOWS,
            push,
        )

    def test_full_main_jobs_use_shared_push_mode(self) -> None:
        for name in FULL_PUSH_WORKFLOWS | {"container-images"}:
            jobs = workflow_jobs(name)
            mode = jobs.pop("main-mode")
            self.assertNotIn("if", mode)
            self.assertEqual(
                "./.github/workflows/verify-main-tree.yml", mode["uses"]
            )
            for job, definition in jobs.items():
                with self.subTest(workflow=name, job=job):
                    if name != "container-images":
                        self.assert_full_main_job(job, definition)

    def assert_full_main_job(self, job, definition):
        condition = definition.get("if", "")
        if job == "dependency-review":
            self.assertIn("github.event_name == 'pull_request'", condition)
        elif job in {"validate", "private-website"}:
            self.assertIn("prepare-ci-image", definition["needs"])
            self.assertIn(
                "needs.prepare-ci-image.result != 'skipped'", condition
            )
        elif definition.get("needs") == "main-mode":
            self.assertEqual(
                f"{DRAFT_GATE} && {FULL_PUSH_GATE}",
                condition,
            )
        else:
            self.assertIn("needs", definition)
            self.assertNotRegex(
                condition, r"\b(always|cancelled|failure|success)\("
            )

    def test_light_runs_skip_only_verified_gates(self) -> None:
        callers = {
            path.name
            for path in WORKFLOWS.glob("*.yml")
            if "main-mode" in workflow_jobs(path.stem)
        }
        self.assertEqual(READY_GATES.keys(), callers)
        for workflow, gates in READY_GATES.items():
            jobs = workflow_jobs(workflow.removesuffix(".yml"))
            names = [job.get("name", key) for key, job in jobs.items()]
            for gate in gates:
                with self.subTest(workflow=workflow, gate=gate):
                    self.assertTrue(any(gate in name for name in names))

    def test_push_mode_callers_use_the_shared_verifier(self) -> None:
        for name in FULL_PUSH_WORKFLOWS | {"container-images", "main-push"}:
            job = "verify-main-tree" if name == "main-push" else "main-mode"
            with self.subTest(workflow=name):
                caller = workflow_jobs(name)[job]
                self.assertEqual(
                    "./.github/workflows/verify-main-tree.yml", caller["uses"]
                )
                self.assertNotIn("with", caller)

    def test_main_push_publishes_only_after_light_verification(self) -> None:
        jobs = workflow_jobs("main-push")
        self.assertEqual(
            {"verify-main-tree", "prepare-ci-image", "save-ci-env"},
            jobs.keys(),
        )
        self.assertEqual("verify-main-tree", jobs["prepare-ci-image"]["needs"])
        self.assertIs(jobs["prepare-ci-image"]["with"]["allow-publish"], True)
        source = (WORKFLOWS / "main-push.yml").read_text()
        self.assertIn("  cancel-in-progress: false\n", source)
        self.assertNotIn("if", jobs["verify-main-tree"])
        proof = workflow_jobs("verify-main-tree")["verify-main-tree"]
        step = next(
            step for step in proof["steps"] if step.get("id") == "verify"
        )
        self.assertEqual("bash scripts/ci/ci.sh verify-main-tree", step["run"])
        self.assertEqual(
            {
                "CI_BASE_SHA": "${{ github.event.before }}",
                "GH_TOKEN": "${{ github.token }}",
            },
            step["env"],
        )
        self.assertNotIn("if", proof)
        for gate in (proof, step):
            self.assertNotIn("continue-on-error", gate)
        self.assertEqual(
            "needs.verify-main-tree.outputs.mode == 'light'",
            jobs["prepare-ci-image"]["if"],
        )
        self.assertNotIn("continue-on-error", jobs["prepare-ci-image"])
        cache = jobs["save-ci-env"]
        self.assertEqual("prepare-ci-image", cache["needs"])
        lookup, *rest = cache["steps"]
        self.assertTrue(lookup["with"]["lookup-only"])
        miss = "steps.ci-env-cache.outputs.cache-hit != 'true'"
        self.assertEqual([miss] * 3, [step["if"] for step in rest])

    def test_main_mode_returns_full_without_verification_outside_main_pushes(
        self,
    ) -> None:
        verifier = workflow_jobs("verify-main-tree")["verify-main-tree"]
        fallback, checkout, verify = verifier["steps"]
        self.assertEqual("fallback", fallback["id"])
        self.assertEqual(
            "github.event_name != 'push' || github.ref != 'refs/heads/main'",
            fallback["if"],
        )
        for step in (checkout, verify):
            self.assertEqual(
                "github.event_name == 'push' && "
                "github.ref == 'refs/heads/main'",
                step["if"],
            )
        self.assertEqual(
            "${{ steps.verify.outputs.mode || steps.fallback.outputs.mode }}",
            verifier["outputs"]["mode"],
        )
        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch) / "output"
            subprocess.run(
                ["bash", "-ec", fallback["run"]],
                cwd=scratch,
                env={"GITHUB_OUTPUT": str(output)},
                check=True,
                timeout=5,
            )
            self.assertEqual("mode=full\n", output.read_text())

    def test_main_push_scans_only_images_with_changed_inputs(self) -> None:
        jobs = workflow_jobs("container-images")
        inventory_job = jobs["inventory"]
        self.assertEqual("main-mode", inventory_job["needs"])
        self.assertEqual(DRAFT_GATE, inventory_job["if"])
        inventory = inventory_job["steps"]
        self.assertIn(
            "github.event.before", inventory[1]["env"]["CI_BASE_SHA"]
        )
        self.assertEqual(
            "${{ github.event_name == 'push' && "
            "needs.main-mode.outputs.mode != 'light' }}",
            inventory[1]["env"]["CI_FULL_MAIN"],
        )
        self.assertIn(
            "'Changed image inventory' || 'inventory'",
            jobs["inventory"]["name"],
        )
        self.assertEqual(
            "github.event_name != 'pull_request'", inventory[2]["if"]
        )
        for step in inventory[3:]:
            self.assertTrue(
                step["if"].startswith("github.event_name == 'pull_request'")
            )
        self.assertIn(SARIF_UPLOAD_GATE, jobs["publish"]["if"])

    def test_only_a_main_push_can_publish_a_scanned_image(self) -> None:
        jobs = workflow_jobs("container-images")
        writers = {
            name
            for name, job in jobs.items()
            if job.get("permissions", {}).get("packages") == "write"
        }
        self.assertEqual({"release-images"}, writers)
        release, scan = jobs["release-images"], jobs["scan"]
        self.assertEqual(
            "github.event_name == 'push' && github.ref == 'refs/heads/main' "
            "&& needs.inventory.outputs.releases != '[]'",
            release["if"],
        )
        self.assertEqual("inventory", release["needs"])
        self.assertFalse(release["strategy"]["fail-fast"])
        self.assertEqual(
            {
                "group": "release-${{ matrix.name }}-${{ matrix.recipe }}",
                "cancel-in-progress": False,
            },
            release["concurrency"],
        )
        self.assertEqual(scan["steps"], release["steps"])
        *_, gate, publish = release["steps"]
        self.assertEqual("bash scripts/ci/ci.sh scan-gate", gate["run"])
        self.assertEqual(
            "bash scripts/ci/ci.sh release-publish", publish["run"]
        )
        # Without a status function, every earlier step must have passed.
        self.assertEqual(
            "github.event_name == 'push' && matrix.recipe != ''",
            publish["if"],
        )
        token = {
            step["run"].split()[-1]
            for step in release["steps"]
            if "GITHUB_TOKEN" in step.get("env", {})
        }
        self.assertEqual({"release-publish"}, token)
        self.assertNotIn("github.token", str(release["env"]))

    def test_nightly_starts_the_full_main_graph(self) -> None:
        for name in (
            "ci",
            "container-images",
            "dependency-security",
            "observability-offline",
        ):
            with self.subTest(workflow=name):
                path = WORKFLOWS / f"{name}.yml"
                workflow = yaml.load(path.read_text(), yaml.BaseLoader)
                triggers = workflow["on"]
                self.assertIn("schedule", triggers)
                cron = (
                    "31 */6 * * *"
                    if name == "container-images"
                    else "31 0 * * *"
                )
                self.assertIn({"cron": cron}, triggers["schedule"])
                self.assertNotIn("pull_request_target", triggers)
                if name != "dependency-security":
                    self.assertIn("workflow_dispatch", triggers)

    def test_pull_request_workflows_run_when_ready(self) -> None:
        for workflow, event, options, _definition in pull_request_workflows():
            with self.subTest(workflow=workflow, event=event):
                expected = PR_ACTIVITY_TYPES
                if workflow == "contribution.yml":
                    expected += ("edited", "labeled", "unlabeled")
                self.assertCountEqual(expected, options.get("types", []))

    def test_pull_request_concurrency_separates_draft_and_ready(self) -> None:
        suffix = (
            "${{ github.event_name == 'pull_request' && "
            "(github.event.pull_request.draft && '-draft' || '-ready') "
            "|| '' }}"
        )
        for name, event, _options, workflow in pull_request_workflows():
            if event != "pull_request":
                continue
            scopes = [("workflow", workflow), *workflow["jobs"].items()]
            for scope, definition in scopes:
                concurrency = definition.get("concurrency")
                if not isinstance(concurrency, dict):
                    continue
                cancel = concurrency.get("cancel-in-progress", "false")
                if cancel.lower() == "false":
                    continue
                with self.subTest(workflow=name, scope=scope):
                    group = " ".join(concurrency.get("group", "").split())
                    self.assertTrue(
                        group.endswith(suffix),
                        "Add a PR-only draft/ready suffix to the group.",
                    )

    def test_draft_pull_request_workflows_skip_checks(self) -> None:
        status_override = re.compile(
            r"\b(always|cancelled|failure)\s*\(", re.I
        )
        for workflow, event, _options, definition in pull_request_workflows():
            for name, job in definition["jobs"].items():
                condition = job.get("if", "").strip()
                condition = condition.removeprefix("${{").removesuffix("}}")
                condition = condition.strip()
                # Other dependent jobs inherit the default success() guard.
                if job.get("needs") and not status_override.search(condition):
                    continue
                with self.subTest(workflow=workflow, event=event, job=name):
                    if name == "main-mode":
                        self.assertNotIn("if", job)
                        continue
                    condition = condition.removeprefix("always() && ")
                    condition = condition.removeprefix("!cancelled() && ")
                    self.assertTrue(
                        condition == DRAFT_GATE
                        or condition.startswith(f"{DRAFT_GATE} && "),
                        f"Add {DRAFT_GATE!r} to the job condition.",
                    )

    def test_ci_aggregates_keep_required_names_when_ready(self) -> None:
        source = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        jobs = SourcePackageWorkflowTests.jobs(source)
        for name in ("validate", "private-website"):
            with self.subTest(job=name):
                self.assertIn(
                    "    name: ${{ github.event.pull_request.draft && "
                    f"'{name} (draft)' || '{name}'" + " }}\n",
                    jobs[name],
                )
                self.assertEqual(
                    f"always() && {DRAFT_GATE} && "
                    "(github.event_name != 'push' || "
                    "needs.prepare-ci-image.result != 'skipped')",
                    workflow_jobs("ci")[name]["if"],
                )

    def test_required_checks_run_on_every_ready_pull_request(self):
        pr_workflows = {
            name: (options, workflow["jobs"])
            for name, event, options, workflow in pull_request_workflows()
            if event == "pull_request"
        }
        for workflow, job, name in (
            ("docs.yml", "build", "Build reader handbook"),
            (
                "observability-offline.yml",
                "observability-offline",
                "observability-offline",
            ),
            (
                "container-images.yml",
                "container-image-security",
                "Container image security",
            ),
            ("duplication.yml", "jscpd", "Copy-paste ratchet"),
        ):
            with self.subTest(check=name):
                options, jobs = pr_workflows[workflow]
                self.assertEqual({"types"}, options.keys())
                self.assertCountEqual(PR_ACTIVITY_TYPES, options["types"])
                definition = jobs[job]
                self.assertEqual(name, definition.get("name", job))
                condition = DRAFT_GATE
                if workflow == "container-images.yml":
                    condition = f"always() && {condition}"
                elif workflow == "observability-offline.yml":
                    self.assertEqual("prepare-ci-image", definition["needs"])
                else:
                    self.assertNotIn("needs", definition)
                self.assertEqual(condition, definition["if"])

    def test_scoped_required_checks_finish_successfully_when_unaffected(self):
        for workflow, job, selector in (
            ("docs", "build", "docs"),
            (
                "observability-offline",
                "observability-offline",
                "observability-offline",
            ),
        ):
            with self.subTest(workflow=workflow):
                steps = workflow_job_steps(workflow)[job]
                index = next(
                    i
                    for i, step in enumerate(steps)
                    if step.get("id") == "scope"
                )
                self.assertNotIn("if", steps[index])
                self.assertEqual(
                    f"python3 scripts/ci/changed-scope.py {selector}"
                    ' >> "$GITHUB_OUTPUT"',
                    steps[index]["run"],
                )
                for step in steps[index + 1 : -1]:
                    self.assertEqual(
                        "steps.scope.outputs.run != 'false'", step.get("if")
                    )
                report = steps[-1]
                self.assertEqual(
                    "steps.scope.outputs.run == 'false'", report.get("if")
                )
                self.assertTrue(report["run"].startswith("echo "))

    def test_image_matrix_only_runs_when_images_are_selected(self) -> None:
        scan = workflow_jobs("container-images")["scan"]
        self.assertEqual("inventory", scan["needs"])
        self.assertEqual(
            f"{DRAFT_GATE} && needs.inventory.outputs.images != '[]'",
            scan["if"],
        )
        self.assertFalse(scan["strategy"]["fail-fast"])
        self.assertFalse(scan.get("continue-on-error", False))

    def test_container_image_security_requires_the_selected_scans(self):
        workflow = ROOT / ".github/workflows/container-images.yml"
        jobs = SourcePackageWorkflowTests.jobs(workflow.read_text())
        aggregate = jobs["container-image-security"]
        self.assertIn("name: Container image security", aggregate)
        self.assertIn(
            "needs: [inventory, chart-config, scan, release-images]", aggregate
        )
        self.assertIn(
            f"if: always() && {DRAFT_GATE}",
            aggregate,
        )
        (_, require) = workflow_jobs("container-images")[
            "container-image-security"
        ]["steps"]
        self.assertEqual(
            {
                "INVENTORY_RESULT": "${{ needs.inventory.result }}",
                "CHART_RESULT": "${{ needs.chart-config.result }}",
                "SCAN_RESULT": "${{ needs.scan.result }}",
                "SELECTED_IMAGES": "${{ needs.inventory.outputs.images }}",
                "RELEASE_RESULT": "${{ needs.release-images.result }}",
                "RELEASE_IMAGES": "${{ needs.inventory.outputs.releases }}",
            },
            require["env"],
        )
        self.assertIn(
            "run: bash scripts/ci/ci.sh container-image-security\n",
            aggregate,
        )

    def test_sarif_publisher_uploads_prepared_reports_then_checks_result(self):
        source = (WORKFLOWS / "container-images.yml").read_text()
        workflow = yaml.load(source, yaml.BaseLoader)
        self.assertEqual({"contents": "read"}, workflow["permissions"])
        jobs = workflow["jobs"]
        publisher = jobs["publish"]
        self.assertEqual(
            {"contents": "read", "security-events": "write"},
            publisher["permissions"],
        )
        self.assertEqual(
            ["inventory", "container-image-security"], publisher["needs"]
        )
        self.assertEqual(
            f"{DRAFT_GATE} && "
            "!cancelled() && needs.inventory.result == 'success' && "
            f"{SARIF_UPLOAD_GATE}",
            publisher["if"],
        )
        checkout, download, partition, primary, overflow, check = publisher[
            "steps"
        ]
        self.assertRegex(checkout["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertEqual("false", checkout["with"]["persist-credentials"])
        self.assertRegex(
            download["uses"], r"^actions/download-artifact@[0-9a-f]{40}$"
        )
        self.assertEqual("container-sarif-*", download["with"]["pattern"])
        self.assertEqual("partition", partition["id"])
        self.assertEqual(
            "bash scripts/ci/ci.sh partition-container-sarif", partition["run"]
        )
        self.assertEqual(
            download["with"]["path"], partition["env"]["REPORT_DIR"]
        )

        for upload in (primary, overflow):
            self.assertRegex(
                upload["uses"],
                r"^github/codeql-action/upload-sarif@[0-9a-f]{40}$",
            )
        self.assertNotIn("if", primary)
        self.assertEqual(
            "${{ runner.temp }}/container-primary.sarif",
            primary["with"]["sarif_file"],
        )
        self.assertEqual(
            "steps.partition.outputs.overflow == 'true'", overflow["if"]
        )
        self.assertEqual(
            "${{ runner.temp }}/container-overflow.sarif",
            overflow["with"]["sarif_file"],
        )

        self.assertEqual(
            "${{ needs.container-image-security.result }}",
            check["env"]["SECURITY_RESULT"],
        )
        self.assertNotIn("if", check)
        self.assertNotIn("continue-on-error", check)
        self.assertNotIn("continue-on-error", publisher)
        self.assertEqual('test "$SECURITY_RESULT" = success', check["run"])

        inventory = jobs["inventory"]["steps"]
        emit_skipped, retain_skipped = inventory[-2:]
        self.assertIn(
            "container_scan skipped", workflow_program(emit_skipped["run"])
        )
        self.assertEqual(
            "container-sarif-skipped", retain_skipped["with"]["name"]
        )
        self.assertTrue(retain_skipped["with"]["path"].endswith(".sarif"))

        scan = jobs["scan"]["steps"]
        prepare, retain, raw, gate, _ = scan[-5:]
        self.assertIn("container_scan sarif", workflow_program(prepare["run"]))
        self.assertTrue(
            retain["with"]["name"].startswith("container-sarif-image-")
        )
        self.assertTrue(retain["with"]["path"].endswith(".sarif"))
        self.assertTrue(raw["with"]["name"].startswith("container-scan-"))
        self.assertIn("container_scan gate", workflow_program(gate["run"]))
        self.assertNotIn("continue-on-error", gate)

    def test_weekly_exception_review_only_runs_the_repository_report(self):
        source = (WORKFLOWS / "exception-review.yml").read_text(
            encoding="utf-8"
        )
        workflow = yaml.load(source, yaml.BaseLoader)
        self.assertEqual({"schedule"}, workflow["on"].keys())
        self.assertEqual(
            {"contents": "read", "packages": "read"}, workflow["permissions"]
        )
        job = workflow["jobs"]["report"]
        self.assertEqual(
            {"contents": "read", "packages": "read", "issues": "write"},
            job["permissions"],
        )
        self.assertEqual(
            f"{DRAFT_GATE} && github.event_name == 'schedule'", job["if"]
        )
        self.assertEqual(
            ["/usr/bin/python3 -B -m scripts.ci.exception_report"],
            [
                workflow_program(step["run"])
                for step in job["steps"]
                if step.get("id") == "exception-review"
            ],
        )

    def test_literal_run_blocks_are_valid_bash(self) -> None:
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            blocks = literal_run_blocks(path.read_text(encoding="utf-8"))
            for index, block in enumerate(blocks):
                with self.subTest(workflow=path.name, block=index):
                    result = subprocess.run(
                        ["bash", "-n"],
                        input=block,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)

    def test_container_steps_with_bash_syntax_select_bash(self) -> None:
        jobs = set()
        for job, step, shell, run in container_run_steps():
            jobs.add(job)
            if runs_with_bash(shell):
                continue
            with self.subTest(job=job, step=step):
                self.assertEqual(
                    [],
                    bash_only_syntax(run),
                    "Set `shell: bash` on this container step.",
                )
        for job in (
            "ci.yml:validate",
            "ci.yml:k3s-offline",
            "ci.yml:private-website",
            "contribution.yml:description",
            "dependency-security.yml:python-audit",
            "exception-review.yml:report",
            "observability-offline.yml:observability-offline",
        ):
            with self.subTest(inventory=job):
                self.assertIn(job, jobs)

    def test_bash_syntax_detector_and_shell_selection(self) -> None:
        for script in (
            "set -euo pipefail\n",
            "set -o pipefail\n",
            '[[ "$a" == b ]]\n',
            "names=(a b)\n",
            'echo "${names[0]}"\n',
            "declare -a names\n",
            "mapfile -t lines < file\n",
            "printf $'\\t'\n",
            "diff <(a) <(b)\n",
            "source env.sh\n",
            "test -f env.sh && source env.sh\n",
        ):
            with self.subTest(script=script):
                self.assertNotEqual([], bash_only_syntax(script))
        for script in (
            'test "$RESULT" = success\n',
            'echo "$(date)" >> "$GITHUB_OUTPUT"\n',
            "value=$((1 + 2))\n",
            "bash scripts/ci/ci.sh validate\n",
            "echo 'No source change.'\n",
            "python3 -B -m scripts.ci.ci_image_dev\n",
        ):
            with self.subTest(script=script):
                self.assertEqual([], bash_only_syntax(script))
        for shell, expected in (
            ("bash", True),
            ("bash --noprofile --norc -eo pipefail {0}", True),
            ("bash scripts/ci/run-as-ci-user.sh python-coverage {0}", True),
            (
                "python3 -B -m scripts.ci.offline "
                "bash scripts/ci/run-as-ci-user.sh {0}",
                True,
            ),
            (None, False),
            ("sh", False),
            ("sh -e {0}", False),
            ("python3 -B -m scripts.ci.offline sh -e {0}", False),
            ("python {0}", False),
            ("bash scripts/ci/other.sh {0}", False),
        ):
            with self.subTest(shell=shell):
                self.assertIs(expected, runs_with_bash(shell))

    def test_extractor_preserves_an_unclosed_loop(self) -> None:
        source = (
            "steps:\n"
            "  - run: |\n"
            "      for value in a b; do\n"
            "        echo value\n"
        )
        block = literal_run_blocks(source)[0]
        result = subprocess.run(
            ["bash", "-n"],
            input=block,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(0, result.returncode)

    def test_pr_catalog_summary_reports_only_changed_recipe_inputs(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        source = SourcePackageWorkflowTests.jobs(ci)["core-source"]
        advisory = next(
            block
            for block in source.split("      - name: ")
            if block.startswith("Report catalog recipe changes\n")
        )
        self.assertIn("if: github.event_name == 'pull_request'", advisory)
        self.assertIn("github.event.pull_request.base.sha", advisory)
        self.assertIn("CI_HEAD_SHA: ${{ github.sha }}", advisory)
        command = next(
            workflow_program(step["run"])
            for step in workflow_job_steps("ci")["core-source"]
            if step.get("name") == "Report catalog recipe changes"
        )
        with tempfile.TemporaryDirectory(prefix="catalog-ci-summary-") as raw:
            self.check_catalog_summary(Path(raw), command)

    def check_catalog_summary(self, root, command):
        def git(*args):
            return subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.test",
                    *args,
                ],
                cwd=root,
                text=True,
                stderr=subprocess.PIPE,
                timeout=10,
            ).strip()

        git("init", "--quiet", "-b", "main")
        recipe = root / "search/operations/catalog/backend.py"
        recipe.parent.mkdir(parents=True)
        recipe.write_text(
            'STAGED_FILES = ("staged.sh",)\n'
            'BUILD_FILES = ("Dockerfile",)\n'
            'DATA_FILES = ("removed.py", "data.py")\n'
        )
        paths = ("staged.sh", "Dockerfile", "removed.py", "data.py", "app.py")
        for path in paths:
            (root / path).write_bytes(b"base\n")
        git("add", ".")
        git("commit", "--quiet", "-m", "Base")
        base = git("rev-parse", "HEAD")
        git("checkout", "--quiet", "-b", "fixture-pr")
        recipe.write_text(
            'STAGED_FILES = ("staged.sh",)\n'
            'BUILD_FILES = ("Dockerfile",)\n'
            'DATA_FILES = ("data.py",)\n'
        )
        (root / "removed.py").unlink()
        identity = root / "search/catalog/build/identity.py"
        identity.parent.mkdir(parents=True)
        identity.write_text(
            f'RECIPE_VERSION = 1\nSAMPLE_SHA256 = "{"a" * 64}"\n'
        )
        dictionary = "deploy/config/opensearch/dictionary/en/new.txt"
        (root / dictionary).parent.mkdir(parents=True)
        (root / dictionary).touch()
        for path in ("staged.sh", "Dockerfile", "app.py"):
            (root / path).write_bytes(b"changed\n")
        git("add", "-A")
        git("commit", "--quiet", "-m", "PR recipe and app changes")
        head = git("rev-parse", "HEAD")
        script = Path("scripts/ci/catalog_summary.py")
        (root / script).parent.mkdir(parents=True)
        (root / script).write_bytes((ROOT / script).read_bytes())
        summary = root / "job-summary.md"
        values = dict(os.environ, CI_BASE_SHA=base, CI_HEAD_SHA=head)
        values["GITHUB_STEP_SUMMARY"] = str(summary)

        def run_summary():
            summary.write_text("")
            result = subprocess.run(
                ["bash", "-c", command],
                cwd=root,
                env=values,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            self.assertEqual("", result.stdout)
            self.assertEqual("", result.stderr)
            return summary.read_text()

        report = run_summary()
        self.assertIn("K3s catalog recipe version (0 → 1).", report)
        self.assertEqual(
            ["Dockerfile", dictionary, "removed.py", "staged.sh"],
            re.findall(r"(?m)^- `([^`]+)`$", report),
        )
        values["CI_BASE_SHA"] = head
        self.assertEqual("", run_summary())
        (root / script).unlink()
        self.assertEqual(
            "Catalog recipe changes could not be determined.\n",
            run_summary(),
        )

    def test_compose_jobs_and_source_package_share_the_pinned_installer(
        self,
    ) -> None:
        installer = (
            'bash scripts/ci/github-env.sh install-compose "$RUNNER_TEMP"'
        )
        ci = workflow_job_steps("ci")
        package = workflow_job_steps("package")
        for job in (
            "core-host-docker",
            *(
                f"private-website-{suite}"
                for suite, _ in WEBSITE_SUITES
                if suite not in {"fixture", "browser"}
            ),
        ):
            with self.subTest(job=job):
                commands = [
                    line
                    for step in ci[job]
                    for line in workflow_program(
                        step.get("run", "")
                    ).splitlines()
                ]
                self.assertIn(installer, commands)
        for job in (
            "core-api",
            "core-host",
            "core-host-contracts",
            "private-website-fixture",
            "private-website-browser",
        ):
            with self.subTest(job=job):
                self.assertFalse(
                    any(
                        "install-compose" in step.get("run", "")
                        for step in ci[job]
                    )
                )
        for job in ("validate", "private-website"):
            self.assertIn(
                installer, [step.get("run") for step in package[job]]
            )
        checkout = next(
            step
            for step in package["validate"]
            if step.get("uses") == "./.github/actions/checkout-tests"
        )
        self.assertEqual(checkout["with"]["extra-group"], "lint-ci")

    def test_hosted_ci_image_product_tests_run_as_ci(self) -> None:
        jobs = workflow_job_steps("ci")
        coverage_steps = (
            ("core-host", "core-unit", "python-coverage"),
            ("core-host", "core-host-tests", "python-coverage"),
            ("core-host-contracts", "core-host-contracts", "python-coverage"),
            ("core-host-contracts", "core-host-runtime", "python-coverage"),
            (
                "python-coverage",
                "python-coverage-tests",
                "python-coverage-checkout",
            ),
        )
        for job, check, shard in coverage_steps:
            with self.subTest(check=check):
                step = next(
                    step for step in jobs[job] if step.get("id") == check
                )
                self.assertEqual(
                    f"bash scripts/ci/run-as-ci-user.sh {shard} {{0}}",
                    step["shell"],
                )

    def test_new_ci_helpers_are_in_the_core_syntax_and_unit_checks(
        self,
    ) -> None:
        suite = (ROOT / "scripts/ci/check-core-shell.sh").read_text(
            encoding="utf-8"
        )
        for required in (
            "scripts/ci/check-core-shell.sh",
            "scripts/ci/run-as-ci-user.sh",
            "scripts/ci/start-python-coverage.sh",
            "scripts/ci/install-compose.sh",
            "scripts/ci/install-test-engine.sh",
            "scripts/ci/install-registry-mirror.sh",
        ):
            with self.subTest(required=required):
                self.assertIn(required, suite)

    def test_public_entry_regressions_install_engine_on_the_system_socket(
        self,
    ):
        jobs = workflow_job_steps("ci")
        install = 'bash scripts/ci/install-test-engine.sh "$RUNNER_TEMP"'
        for job in (
            "private-website-oss-policy",
            "private-website-oss-policy-native",
            "private-website-oss-policy-runtime",
            "private-website-oss-gateway",
            "private-website-oss-gateway-b",
        ):
            steps = jobs[job]
            installed = next(
                i
                for i, step in enumerate(steps)
                if install in step.get("run", "").splitlines()
            )
            website = next(
                i
                for i, step in enumerate(steps)
                if step.get("id") == "website"
            )
            self.assertLess(installed, website)
        installer = (ROOT / "scripts/ci/install-test-engine.sh").read_text()
        self.assertIn('"$docker_cli_url" "$docker_cli_sha256"', installer)
        self.assertIn(
            "docker -H unix:///var/run/docker.sock version", installer
        )
        stop = installer.index("systemctl stop docker.socket")
        install = installer.index("sudo dpkg -i")
        containerd = installer.index("systemctl restart containerd.service")
        docker = installer.index("systemctl restart docker.service")
        reset = installer.index("systemctl reset-failed docker.socket")
        self.assertLess(containerd, reset)
        self.assertLess(reset, docker)
        self.assertLess(installer.index("for attempt in"), reset)
        self.assertLess(stop, install)
        self.assertLess(install, containerd)
        self.assertLess(containerd, docker)


class RegistryMirrorWorkflowTests(unittest.TestCase):
    @staticmethod
    def official_pins(dockerfile):
        source = dockerfile.read_text()
        return set(
            re.findall(
                r"(?<![\w./-])((?:docker\.io/library/)?([\w-]+)"
                r"(?::[\w.-]+)?@(sha256:[a-f0-9]{64}))\b",
                source,
            )
        )

    def test_builds_use_each_official_base_from_the_mirror_at_its_pin(self):
        names = set()
        recipes = json.loads((ROOT / registry.BAKE).read_text())["target"]
        for target in recipes:
            recipe = recipes[target]
            dockerfile = ROOT / recipe["context"] / recipe["dockerfile"]
            with (
                self.subTest(target=target),
                patch.object(registry, "_docker", return_value=(0, "")) as run,
            ):
                pins = self.official_pins(dockerfile)
                names.update(name for _, name, _ in pins)
                self.assertEqual(0, registry.bake_target(target, []))
                command = run.call_args.args[0]
                self.assertEqual(["docker", "buildx", "bake"], command[:3])
                self.assertEqual(
                    {
                        (
                            f"{target}.contexts.{original}=docker-image://"
                            f"mirror.gcr.io/library/{name}@{digest}"
                        )
                        for original, name, digest in pins
                    },
                    {
                        command[index + 1]
                        for index, arg in enumerate(command)
                        if arg == "--set"
                    },
                )
        self.assertTrue(
            {"eclipse-temurin", "nginx", "node", "python"} <= names
        )

    def test_node_and_python_probe_pulls_use_the_same_pins_as_builds(self):
        web = (ROOT / "scripts/test-search-web.sh").read_text()
        node = next(
            original
            for original, name, _ in self.official_pins(
                ROOT / "deploy/docker/web-nginx/Dockerfile"
            )
            if name == "node"
        )
        owner = "deploy/docker/web-nginx/Dockerfile"
        lookup = [
            "-B",
            "-m",
            "search.operations.dockerfile",
            owner,
            "node-base",
        ]
        self.assertIn(f"node_base=$(python3 {' '.join(lookup)})", web)
        self.assertIn('node_image="mirror.gcr.io/library/$node_base"', web)
        resolved = subprocess.check_output(
            [sys.executable, *lookup], cwd=ROOT, text=True, timeout=10
        )
        self.assertEqual(resolved.strip(), node)
        self.assertIn('scripts/ci/registry.py pull "$node_image"', web)

        from tests.support.public_entry_images import PROBE_IMAGE

        ((_, _, digest),) = self.official_pins(
            ROOT / "deploy/docker/api/Dockerfile"
        )
        self.assertEqual(f"mirror.gcr.io/library/python@{digest}", PROBE_IMAGE)

    def test_fixture_runners_configure_the_pull_mirror_before_the_gates(self):
        ci = workflow_job_steps("ci")
        package = workflow_job_steps("package")
        installer = 'bash scripts/ci/install-registry-mirror.sh "$RUNNER_TEMP"'
        engine = 'bash scripts/ci/install-test-engine.sh "$RUNNER_TEMP"'
        for job, gate in (
            (
                ci["core-host-docker"],
                "make test-integration SUITE=runtime-docker",
            ),
            (package["validate"], "make ci SUITE=core"),
            (package["private-website"], "make test-web"),
            *(
                (
                    ci[f"private-website-{suite}"],
                    "make test-web",
                )
                for suite, _ in WEBSITE_SUITES
            ),
        ):
            commands = [
                line
                for step in job
                for line in workflow_program(step.get("run", "")).splitlines()
            ]
            gate_index = next(
                i for i, command in enumerate(commands) if gate in command
            )
            self.assertLess(commands.index(installer), gate_index)
            if engine in commands:
                self.assertLess(
                    commands.index(engine), commands.index(installer)
                )
        setup = (ROOT / "scripts/ci/install-registry-mirror.sh").read_text()
        self.assertIn("readonly mirror='https://mirror.gcr.io'", setup)
        self.assertIn('"registry-mirrors" = [$mirror]', setup)


class SourcePackageWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.package = (ROOT / ".github/workflows/package.yml").read_text(
            encoding="utf-8"
        )
        self.ci = (ROOT / ".github/workflows/ci.yml").read_text(
            encoding="utf-8"
        )

    @staticmethod
    def jobs(source):
        return {
            match[1]: match[2]
            for match in re.finditer(
                r"(?m)^  ([a-z][a-z0-9-]*):\n(.*?)(?=^  [a-z][a-z0-9-]*:|\Z)",
                source.split("\njobs:\n", 1)[1],
                re.S,
            )
        }

    def test_product_and_website_gates_must_pass_before_artifact_is_created(
        self,
    ):
        jobs = self.jobs(self.package)
        self.assertEqual(
            {
                "validate",
                "private-website",
                "package",
            },
            set(jobs),
        )
        self.assertIn(
            "needs: [validate, private-website]",
            jobs["package"],
        )
        self.assertNotIn("always()", jobs["package"])
        package_steps = workflow_job_steps("package")
        for name, command in (
            ("validate", "make ci SUITE=core"),
            ("private-website", "make test-web"),
        ):
            with self.subTest(job=name):
                self.assertIn(
                    command,
                    [
                        workflow_program(step.get("run", ""))
                        for step in package_steps[name]
                    ],
                )
        ci_jobs = self.jobs(self.ci)
        for suite, _ in WEBSITE_SUITES:
            check = f"private-website-{suite}"
            self.assertIn(
                f"run: bash scripts/ci/ci.sh {check}\n", ci_jobs[check]
            )
        needs = ci_jobs["private-website"].split("needs:\n", 1)[1]
        self.assertCountEqual(
            [
                "prepare-ci-image",
                *("private-website-" + s for s, _ in WEBSITE_SUITES),
            ],
            re.findall(r"(?m)^      - ([a-z-]+)$", needs),
        )
        self.assertTrue(
            workflow_jobs("ci")["private-website"]["if"].startswith("always()")
        )

    def test_jobs_work_in_public_repositories_and_use_explicit_event_sha(self):
        for workflow, source in (("ci", self.ci), ("package", self.package)):
            for name, steps in workflow_job_steps(workflow).items():
                if not steps:
                    uses = workflow_jobs(workflow)[name]["uses"]
                    called = Path(uses.split()[0]).stem
                    steps = next(iter(workflow_job_steps(called).values()))
                with self.subTest(workflow=workflow, job=name):
                    checkout = next(
                        step
                        for step in steps
                        if step.get("uses", "").startswith("actions/checkout@")
                    )
                    self.assertEqual(
                        checkout["with"]["ref"], "${{ github.sha }}"
                    )
                    self.assertIs(
                        checkout["with"]["persist-credentials"], False
                    )
            self.assertNotIn("ref: main", source)
            self.assertNotIn("github.event.pull_request.head.sha", source)
        self.assertIn("fetch-depth: 0", self.jobs(self.package)["package"])
        self.assertNotIn("github.event.repository.private", self.package)
        self.assertIn("name: Source package\n", self.package)

    def test_scanning_and_exact_restore_precede_source_upload(self):
        block = self.jobs(self.package)["package"]
        ordered = (
            "bash scripts/ci/github-env.sh install-gitleaks",
            "bash scripts/ci/ci.sh package-source",
            "bash scripts/ci/ci.sh package-restore",
            "uses: actions/upload-artifact@",
        )
        positions = [block.index(value) for value in ordered]
        self.assertEqual(sorted(positions), positions)
        package, restore = [
            workflow_program(step["run"])
            for step in workflow_job_steps("package")["package"]
            if step.get("run", "").startswith("bash scripts/ci/ci.sh")
        ]
        self.assertIn('"$GITHUB_SHA" "$GITLEAKS_BINARY"', package)
        self.assertIn(
            '"$RUNNER_TEMP/depositar-ai-release" "$GITHUB_SHA"', restore
        )
        self.assertIn("path: ${{ runner.temp }}/depositar-ai-release/", block)
        self.assertIn("if-no-files-found: error", block)
        self.assertIn("retention-days: 7", block)

    def test_release_workflow_never_deploys_or_uses_licensed_secret_action(
        self,
    ):
        self.assertIn("contents: read", self.package)
        for forbidden in (
            "contents: write",
            "pull_request_target",
            "gitleaks/gitleaks-action",
            "GITLEAKS_LICENSE",
            "docker push",
            "gh release",
            "ssh production-host",
            "search-web-up",
            "search-api-deploy",
            "continue-on-error",
        ):
            with self.subTest(value=forbidden):
                self.assertNotIn(forbidden, self.package)


class WebsiteAggregateTests(unittest.TestCase):
    def setUp(self):
        self.job_config = workflow_jobs("ci")
        self.jobs = SourcePackageWorkflowTests.jobs(
            (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        )
        self.aggregate = next(
            step["run"]
            for step in self.job_config["private-website"]["steps"]
            if step.get("id") == "private-website"
        )

    @staticmethod
    def environment(*, unaffected=False):
        sha, tree = "a" * 40, "b" * 40
        values = {
            "GITHUB_SHA": sha,
            "GITHUB_EVENT_NAME": "pull_request",
            "EXPECTED_SHA": sha,
            "EXPECTED_TREE": tree,
        }
        for _, prefix in WEBSITE_SUITES:
            values.update(
                {
                    prefix + "_RESULT": "success",
                    prefix + "_SCOPE_RUN": "false" if unaffected else "true",
                    prefix + "_GATE_OUTCOME": "skipped"
                    if unaffected
                    else "success",
                    prefix + "_SOURCE_SHA": sha,
                    prefix + "_SOURCE_TREE": tree,
                }
            )
        values.update(
            (prefix + "_SHARD_ID", WEBSITE_SHARDS[suite])
            for suite, prefix in WEBSITE_SUITES
            if suite in WEBSITE_SHARDS
        )
        return values

    def run_aggregate(self, values, *, missing=(), argv=None):
        environment = dict(os.environ)
        environment.update(values)
        for key in missing:
            environment.pop(key, None)
        return subprocess.run(
            argv if argv is not None else ["bash", "-c", self.aggregate],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

    def test_outputs_and_aggregate_environment_use_the_actual_step_evidence(
        self,
    ):
        aggregate = self.jobs["private-website"]
        self.assertIn("timeout-minutes: 3", aggregate)
        self.assertIn(
            "id: private-website\n        if: always() && !cancelled()",
            aggregate,
        )
        self.assertIn(
            (
                "- name: Reject cancelled workflow\n"
                "        if: cancelled()\n"
                "        run: exit 1"
            ),
            aggregate,
        )
        self.assertNotIn("WORKFLOW_CANCELLED", aggregate)
        self.assertNotIn("continue-on-error", aggregate)
        self.assertNotIn("${{", workflow_program(self.aggregate))
        for suite, prefix in WEBSITE_SUITES:
            job = self.job_config["private-website-" + suite]
            if suite == "fixture":
                self.assertEqual("main-mode", job["needs"])
            else:
                self.assertEqual(job["needs"], ["private-website-fixture"])
            for output, expression in (
                ("scope_run", "steps.scope.outputs.run"),
                ("gate_outcome", "steps.website.outcome"),
                ("source_sha", "steps.source.outputs.sha"),
                ("source_tree", "steps.source.outputs.tree"),
            ):
                with self.subTest(suite=suite, output=output):
                    self.assertEqual(
                        job["outputs"][output], "${{ " + expression + " }}"
                    )
            for variable, expression in (
                ("RESULT", "result"),
                ("SCOPE_RUN", "outputs.scope_run"),
                ("GATE_OUTCOME", "outputs.gate_outcome"),
                ("SOURCE_SHA", "outputs.source_sha"),
                ("SOURCE_TREE", "outputs.source_tree"),
            ):
                self.assertIn(
                    prefix
                    + "_"
                    + variable
                    + ": ${{ needs.private-website-"
                    + suite
                    + "."
                    + expression
                    + " }}",
                    aggregate,
                )
        for suite, prefix in WEBSITE_SUITES:
            if suite not in WEBSITE_SHARDS:
                continue
            self.assertEqual(
                "${{ steps.source.outputs.shard_id }}",
                self.job_config["private-website-" + suite]["outputs"][
                    "shard_id"
                ],
            )
            self.assertIn(
                prefix
                + "_SHARD_ID: ${{ needs.private-website-"
                + suite
                + ".outputs.shard_id }}",
                aggregate,
            )
        for variable, expression in (
            ("EXPECTED_SHA", "steps.source.outputs.sha"),
            ("EXPECTED_TREE", "steps.source.outputs.tree"),
        ):
            self.assertIn(variable + ": ${{ " + expression + " }}", aggregate)

    def test_website_suites_use_the_same_run_fixture_artifact(self):
        producer = self.jobs["private-website-fixture"]
        self.assertIn("CI_WEB_FIXTURE_MODE: produce", producer)
        self.assertIn("name: ${{ steps.images.outputs.artifact }}", producer)
        self.assertIn(
            "run: bash scripts/ci/ci.sh website-fixture-export", producer
        )
        artifact = (
            "${{ needs.private-website-fixture.outputs.image_artifact }}"
        )
        attempt = "${{ needs.private-website-fixture.outputs.attempt }}"
        for suite, _ in WEBSITE_SUITES:
            if suite == "fixture":
                continue
            with self.subTest(suite=suite):
                steps = self.job_config["private-website-" + suite]["steps"]
                download = next(
                    step
                    for step in steps
                    if step.get("uses", "").startswith(
                        "actions/download-artifact@"
                    )
                )
                website = next(
                    step for step in steps if step.get("id") == "website"
                )
                self.assertEqual(download["with"]["name"], artifact)
                self.assertEqual(
                    website["env"]["CI_WEB_FIXTURE_ATTEMPT"], attempt
                )
                self.assertEqual(
                    website["env"]["CI_WEB_FIXTURE_MODE"], "consume"
                )
                self.assertLess(steps.index(download), steps.index(website))

    def test_anubis_fixture_gets_locked_browser_dependencies(self):
        block = self.jobs["private-website-oss-policy"]
        self.assertIn(
            "DEPOSITAR_TEST_ANUBIS_BROWSER_PULL_POLICY: never", block
        )

    def test_affected_and_unaffected_cases_have_distinct_reports(
        self,
    ):
        for event in ("pull_request", "push", "workflow_dispatch"):
            with self.subTest(event=event):
                values = self.environment()
                values["GITHUB_EVENT_NAME"] = event
                result = self.run_aggregate(values)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("All website suites passed", result.stdout)
        result = self.run_aggregate(self.environment(unaffected=True))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Confirmed unaffected", result.stdout)

    def test_failed_cancelled_skipped_or_unknown_jobs_cannot_pass(self):
        for key, value, unaffected in product(
            (prefix + "_RESULT" for _, prefix in WEBSITE_SUITES),
            ("failure", "cancelled", "skipped", "", "unknown"),
            (False, True),
        ):
            with self.subTest(key=key, value=value, unaffected=unaffected):
                values = self.environment(unaffected=unaffected)
                values[key] = value
                self.assertNotEqual(0, self.run_aggregate(values).returncode)

    def test_successful_jobs_still_require_the_actual_suite_step_outcomes(
        self,
    ):
        for unaffected in (False, True):
            expected = "skipped" if unaffected else "success"
            for key, value in product(
                (prefix + "_GATE_OUTCOME" for _, prefix in WEBSITE_SUITES),
                ("success", "failure", "cancelled", "skipped", "", "unknown"),
            ):
                if value == expected:
                    continue
                with self.subTest(key=key, value=value, unaffected=unaffected):
                    values = self.environment(unaffected=unaffected)
                    values[key] = value
                    self.assertNotEqual(
                        0, self.run_aggregate(values).returncode
                    )

    def test_scopes_must_agree_and_use_the_two_valid_boolean_values(self):
        # Resolve the hosted command once. The report test exercises the full
        # workflow entry point for both affected and unaffected changes.
        command = workflow_program(self.aggregate, inline_script=False)
        argv = ["bash", "-e", "-c", command]
        dimensions = (
            ("OSS_POLICY", "OSS_GATEWAY", "OSS_GATEWAY_B", "BROWSER"),
            (
                "OSS_POLICY",
                "OSS_POLICY_NATIVE",
                "OSS_POLICY_RUNTIME",
                "OSS_POLICY_COMMON",
            ),
        )
        for prefixes in dimensions:
            for scopes in product(
                ("true", "false", "", "unknown", "True", "0"),
                repeat=len(prefixes),
            ):
                if scopes in (
                    ("true",) * len(prefixes),
                    ("false",) * len(prefixes),
                ):
                    continue
                with self.subTest(prefixes=prefixes, scopes=scopes):
                    values = self.environment()
                    values.update(
                        (prefix + "_SCOPE_RUN", scope)
                        for prefix, scope in zip(prefixes, scopes)
                    )
                    self.assertNotEqual(
                        0, self.run_aggregate(values, argv=argv).returncode
                    )

    def test_unaffected_requires_a_pull_request(self):
        for event in ("push", "workflow_dispatch", "", "unknown"):
            with self.subTest(event=event):
                values = self.environment(unaffected=True)
                values["GITHUB_EVENT_NAME"] = event
                self.assertNotEqual(0, self.run_aggregate(values).returncode)

    def test_gateway_shard_identity_cannot_be_missing_repeated_or_wrong(self):
        for unaffected, identities in product(
            (False, True),
            (
                ("", "b"),
                ("a", ""),
                ("a", "a"),
                ("b", "b"),
                ("b", "a"),
                (" a", "b"),
                ("a", "B"),
            ),
        ):
            with self.subTest(unaffected=unaffected, identities=identities):
                values = self.environment(unaffected=unaffected)
                values.update(
                    zip(
                        ("OSS_GATEWAY_SHARD_ID", "OSS_GATEWAY_B_SHARD_ID"),
                        identities,
                    )
                )
                self.assertNotEqual(0, self.run_aggregate(values).returncode)
        for key in ("OSS_GATEWAY_SHARD_ID", "OSS_GATEWAY_B_SHARD_ID"):
            for unaffected in (False, True):
                values = self.environment(unaffected=unaffected)
                self.assertNotEqual(
                    0, self.run_aggregate(values, missing=(key,)).returncode
                )

    def test_policy_shard_identity_must_match_its_worker(self):
        for unaffected, (suite, prefix) in product(
            (False, True), WEBSITE_SUITES[:3]
        ):
            for identity in ("", "anubis", "native", "runtime"):
                if identity == WEBSITE_SHARDS[suite]:
                    continue
                with self.subTest(
                    suite=suite, identity=identity, unaffected=unaffected
                ):
                    values = self.environment(unaffected=unaffected)
                    values[prefix + "_SHARD_ID"] = identity
                    self.assertNotEqual(
                        0, self.run_aggregate(values).returncode
                    )

    def test_source_evidence_must_match_for_both_scope_paths(self):
        for unaffected in (False, True):
            for key, value in product(
                (
                    "EXPECTED_SHA",
                    "OSS_POLICY_SOURCE_SHA",
                    "OSS_POLICY_NATIVE_SOURCE_SHA",
                    "OSS_POLICY_RUNTIME_SOURCE_SHA",
                    "OSS_POLICY_COMMON_SOURCE_SHA",
                    "OSS_GATEWAY_SOURCE_SHA",
                    "OSS_GATEWAY_B_SOURCE_SHA",
                    "BROWSER_SOURCE_SHA",
                    "EXPECTED_TREE",
                    "OSS_POLICY_SOURCE_TREE",
                    "OSS_POLICY_NATIVE_SOURCE_TREE",
                    "OSS_POLICY_RUNTIME_SOURCE_TREE",
                    "OSS_POLICY_COMMON_SOURCE_TREE",
                    "OSS_GATEWAY_SOURCE_TREE",
                    "OSS_GATEWAY_B_SOURCE_TREE",
                    "BROWSER_SOURCE_TREE",
                ),
                ("", "c" * 40, "invalid"),
            ):
                with self.subTest(key=key, value=value, unaffected=unaffected):
                    values = self.environment(unaffected=unaffected)
                    values[key] = value
                    self.assertNotEqual(
                        0, self.run_aggregate(values).returncode
                    )
        for keys, value in product(
            (
                (
                    "GITHUB_SHA",
                    "EXPECTED_SHA",
                    "OSS_POLICY_SOURCE_SHA",
                    "OSS_POLICY_NATIVE_SOURCE_SHA",
                    "OSS_POLICY_RUNTIME_SOURCE_SHA",
                    "OSS_POLICY_COMMON_SOURCE_SHA",
                    "OSS_GATEWAY_SOURCE_SHA",
                    "OSS_GATEWAY_B_SOURCE_SHA",
                    "BROWSER_SOURCE_SHA",
                ),
                (
                    "EXPECTED_TREE",
                    "OSS_POLICY_SOURCE_TREE",
                    "OSS_POLICY_NATIVE_SOURCE_TREE",
                    "OSS_POLICY_RUNTIME_SOURCE_TREE",
                    "OSS_POLICY_COMMON_SOURCE_TREE",
                    "OSS_GATEWAY_SOURCE_TREE",
                    "OSS_GATEWAY_B_SOURCE_TREE",
                    "BROWSER_SOURCE_TREE",
                ),
            ),
            ("", "a" * 39, "g" * 40, "A" * 40),
        ):
            with self.subTest(keys=keys, value=value):
                values = self.environment()
                values.update(dict.fromkeys(keys, value))
                self.assertNotEqual(0, self.run_aggregate(values).returncode)

    def test_missing_evidence_cannot_pass(self):
        for unaffected in (False, True):
            values = self.environment(unaffected=unaffected)
            for key in values:
                if key == "GITHUB_EVENT_NAME" and not unaffected:
                    continue
                with self.subTest(missing=key, unaffected=unaffected):
                    self.assertNotEqual(
                        0,
                        self.run_aggregate(values, missing=(key,)).returncode,
                    )

    def test_source_outputs_follow_actual_git_head_and_tree(
        self,
    ):
        with tempfile.TemporaryDirectory(prefix="website-ci-source-") as raw:
            root = Path(raw)
            for arguments in (
                ("init", "--quiet"),
                (
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@invalid",
                    "commit",
                    "--allow-empty",
                    "--quiet",
                    "-m",
                    "Fixture",
                ),
            ):
                subprocess.run(
                    ["git", "-C", str(root), *arguments],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            sha = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                text=True,
                timeout=10,
            ).strip()
            tree = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD^{tree}"],
                text=True,
                timeout=10,
            ).strip()
            for name in (
                *("private-website-" + suite for suite, _ in WEBSITE_SUITES),
                "private-website",
            ):
                step = next(
                    step
                    for step in self.job_config[name]["steps"]
                    if step.get("id") == "source"
                )
                for expected in (sha, "f" * 40):
                    with self.subTest(job=name, expected=expected):
                        output = root / (name + "." + expected + ".outputs")
                        environment = dict(
                            os.environ,
                            GITHUB_SHA=expected,
                            GITHUB_OUTPUT=str(output),
                        )
                        environment.update(step.get("env", {}))
                        result = subprocess.run(
                            ["bash", "-c", step["run"]],
                            cwd=root,
                            env=environment,
                            capture_output=True,
                            text=True,
                            check=False,
                            timeout=5,
                        )
                        if expected == sha:
                            self.assertEqual(
                                0, result.returncode, result.stderr
                            )
                            expected_outputs = {"sha": sha, "tree": tree}
                            suite = name.removeprefix("private-website-")
                            if suite in WEBSITE_SHARDS:
                                expected_outputs["shard_id"] = WEBSITE_SHARDS[
                                    suite
                                ]
                            self.assertEqual(
                                expected_outputs,
                                dict(
                                    line.split("=", 1)
                                    for line in output.read_text().splitlines()
                                ),
                            )
                            self.assertIn(
                                "CI_SOURCE sha=" + sha + " tree=" + tree,
                                result.stdout,
                            )
                        else:
                            self.assertNotEqual(0, result.returncode)
                            self.assertFalse(output.exists())


CORE_JOBS = (
    ("core-source", "SOURCE"),
    ("core-host", "HOST"),
    ("core-host-contracts", "HOST_CONTRACTS"),
    ("core-api", "API"),
)


CORE_PHASES = (
    (
        "core-host",
        "core-host-tests",
        "make test-integration SUITE=core-offline",
    ),
    (
        "core-host-contracts",
        "core-host-runtime",
        "make test-integration SUITE=runtime-offline",
    ),
    ("core-api", "check", "make test-api"),
)

STATIC_GATE_JOBS = (
    ("web-static", "WEB_STATIC"),
    ("image-policy", "IMAGE_POLICY"),
    ("k3s-offline", "K3S"),
    ("core-host-docker", "HOST_DOCKER"),
)


class CoreAggregateTests(unittest.TestCase):
    def setUp(self):
        self.job_config = workflow_jobs("ci")
        self.jobs = SourcePackageWorkflowTests.jobs(
            (ROOT / ".github/workflows/ci.yml").read_text()
        )
        blocks = literal_run_blocks(self.jobs["validate"])
        self.results = next(
            block for block in blocks if 'test "$LINT_RESULT"' in block
        )
        self.identity = next(
            step["run"]
            for step in self.job_config["validate"]["steps"]
            if "SOURCE_SOURCE_SHA" in step.get("env", {})
        )

    @staticmethod
    def environment():
        values = {
            "GITHUB_SHA": "a" * 40,
            "EXPECTED_SHA": "a" * 40,
            "EXPECTED_TREE": "b" * 40,
            "LINT_RESULT": "success",
            "COVERAGE_RESULT": "success",
        }
        for _, prefix in STATIC_GATE_JOBS:
            values[prefix + "_RESULT"] = "success"
        for _, prefix in CORE_JOBS:
            values.update(
                {
                    prefix + "_RESULT": "success",
                    prefix + "_GATE_OUTCOME": "success",
                    prefix + "_SOURCE_SHA": "a" * 40,
                    prefix + "_SOURCE_TREE": "b" * 40,
                }
            )
        return values

    @staticmethod
    def execute(block, values, *, missing=(), cwd=ROOT):
        environment = {**os.environ, **values}
        for key in missing:
            environment.pop(key, None)
        return subprocess.run(
            ["bash", "-c", block],
            env=environment,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )

    def test_workflow_keeps_source_order_outputs_and_parallel_dependencies(
        self,
    ):
        validate = self.jobs["validate"]
        self.assertIn(
            "needs: [lint, core-source, core-host, "
            "core-host-contracts, core-host-docker, core-api, "
            "web-static, image-policy, k3s-offline, python-coverage, "
            "prepare-ci-image]",
            validate,
        )
        self.assertTrue(
            self.job_config["validate"]["if"].startswith("always()")
        )
        self.assertIn("if: cancelled()\n        run: exit 1", validate)
        self.assertNotIn("continue-on-error", validate)
        self.assertLess(
            validate.index('test "$LINT_RESULT"'),
            validate.index("*checkout-ci-image-source"),
        )
        source = self.jobs["core-source"]
        self.assertIn("needs: prepare-ci-image", source)
        source_job = self.job_config["core-source"]
        self.assertEqual(0, source_job["steps"][0]["with"]["fetch-depth"])
        self.assertIn("run: bash scripts/ci/ci.sh core-source", source)
        self.assertEqual(
            "${{ steps.core-source.outcome }}",
            source_job["outputs"]["gate_outcome"],
        )
        for name, prefix in STATIC_GATE_JOBS:
            self.assertIn(
                f"{prefix}_RESULT: ${{{{ needs.{name}.result }}}}", validate
            )
        for name, prefix in CORE_JOBS:
            job = self.job_config[name]
            for field in ("source_sha", "source_tree", "gate_outcome"):
                self.assertTrue(job["outputs"][field].startswith("${{ steps."))
            for variable, output in (
                ("GATE_OUTCOME", "gate_outcome"),
                ("SOURCE_SHA", "source_sha"),
                ("SOURCE_TREE", "source_tree"),
            ):
                self.assertIn(
                    prefix
                    + "_"
                    + variable
                    + ": ${{ needs."
                    + name
                    + ".outputs."
                    + output
                    + " }}",
                    validate,
                )
        for name, check_id, phase in CORE_PHASES:
            job = self.job_config[name]
            self.assertIn("core-source", job["needs"])
            self.assertEqual(
                job["outputs"]["gate_outcome"],
                "$" + "{{ steps." + check_id + ".outcome }}",
            )
            check = next(
                step for step in job["steps"] if step.get("id") == check_id
            )
            self.assertNotIn("if", check)
            self.assertNotIn("continue-on-error", check)
            self.assertIn(phase, workflow_program(check["run"]))
            proof = next(
                step for step in job["steps"] if step.get("id") == "source"
            )
            self.assertIn("SOURCE_GATE_OUTCOME", proof["env"])
            self.assertLess(
                job["steps"].index(proof), job["steps"].index(check)
            )
        api = self.jobs["core-api"]
        self.assertIn("API_IMAGE_IDS: ${{ steps.images.outputs.ids }}", api)
        self.assertLess(
            api.index("run: bash scripts/ci/ci.sh api-images"),
            api.index("run: bash scripts/ci/ci.sh core-api"),
        )
        for block in (self.results, self.identity):
            self.assertEqual(
                0, self.execute(block, self.environment()).returncode
            )

    def test_failure_cancelled_skipped_missing_or_unknown_results_fail(self):
        prefixes = (
            "LINT",
            "COVERAGE",
            *(prefix for _, prefix in (*CORE_JOBS, *STATIC_GATE_JOBS)),
        )
        for prefix, outcome in product(
            prefixes,
            ("failure", "cancelled", "skipped", "", "unknown"),
        ):
            with self.subTest(prefix=prefix, outcome=outcome):
                values = self.environment()
                values[prefix + "_RESULT"] = outcome
                result = self.execute(self.results, values)
                self.assertNotEqual(0, result.returncode)
        for prefix in prefixes:
            result = self.execute(
                self.results,
                self.environment(),
                missing=(prefix + "_RESULT",),
            )
            self.assertNotEqual(0, result.returncode)

    def test_successful_jobs_require_successful_check_steps(self):
        for (_, prefix), outcome in product(
            CORE_JOBS, ("failure", "cancelled", "skipped", "", "unknown")
        ):
            with self.subTest(prefix=prefix, outcome=outcome):
                values = self.environment()
                values[prefix + "_GATE_OUTCOME"] = outcome
                self.assertNotEqual(
                    0, self.execute(self.identity, values).returncode
                )

    def test_wrong_missing_and_collectively_invalid_source_ids_fail(self):
        keys = ["GITHUB_SHA", "EXPECTED_SHA", "EXPECTED_TREE"]
        for _, prefix in CORE_JOBS:
            keys += [prefix + "_SOURCE_SHA", prefix + "_SOURCE_TREE"]
        for key, value in product(keys, ("", "c" * 40, "invalid")):
            with self.subTest(key=key, value=value):
                values = self.environment()
                values[key] = value
                self.assertNotEqual(
                    0, self.execute(self.identity, values).returncode
                )
        required = keys + [p + "_GATE_OUTCOME" for _, p in CORE_JOBS]
        for key in required:
            with self.subTest(missing=key):
                result = self.execute(
                    self.identity, self.environment(), missing=(key,)
                )
                self.assertNotEqual(0, result.returncode)
        for suffix in ("SHA", "TREE"):
            for malformed in ("a" * 39, "g" * 40, "A" * 40):
                values = self.environment()
                for key in keys:
                    if key.endswith(suffix):
                        values[key] = malformed
                self.assertNotEqual(
                    0, self.execute(self.identity, values).returncode
                )

    def test_children_bind_real_checkout_before_any_product_command(self):
        def git(value):
            return subprocess.check_output(
                ["git", "rev-parse", value], cwd=ROOT, text=True
            ).strip()

        sha, tree = git("HEAD"), git("HEAD^{tree}")
        for phase in ("host", "api"):
            block = next(
                step["run"]
                for step in self.job_config["core-" + phase]["steps"]
                if step.get("id") == "source"
            )
            with tempfile.TemporaryDirectory(prefix="core-ci-source-") as raw:
                output = Path(raw) / "outputs"
                values = {
                    "GITHUB_SHA": sha,
                    "EXPECTED_SHA": sha,
                    "EXPECTED_TREE": tree,
                    "SOURCE_GATE_OUTCOME": "success",
                    "GITHUB_OUTPUT": str(output),
                    "RUNNER_TEMP": raw,
                }
                result = self.execute(block, values, cwd=ROOT)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(
                    f"sha={sha}\ntree={tree}\nrunner_temp={raw}\n",
                    output.read_text(),
                )
                for key, wrong in (
                    ("SOURCE_GATE_OUTCOME", "skipped"),
                    ("SOURCE_GATE_OUTCOME", "failure"),
                    ("EXPECTED_SHA", "c" * 40),
                    ("EXPECTED_TREE", "c" * 40),
                    ("GITHUB_SHA", "c" * 40),
                ):
                    with self.subTest(phase=phase, key=key, wrong=wrong):
                        output.unlink(missing_ok=True)
                        result = self.execute(
                            block, {**values, key: wrong}, cwd=ROOT
                        )
                        self.assertNotEqual(0, result.returncode)
                        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
