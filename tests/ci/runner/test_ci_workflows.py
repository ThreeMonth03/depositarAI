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

import yaml

from depositarai.operations.shared.paths import repository_root
from scripts.ci.github.verify_main_tree import READY_GATES
from scripts.ci.images import registry
from scripts.ci.runner import ci_image_scope
from tests.support.ci_workflow import workflow_program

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


def workflow_jobs(name):
    workflow = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text())
    return workflow["jobs"]


# GitHub code scanning reports the other required checks, CodeQL and Trivy.
REQUIRED_CHECKS = {
    "validate": "ci",
    "private-website": "ci",
    "k3s-offline": "ci",
    "observability-offline": "ci",
    "Check work description": "contribution",
    "Build reader handbook": "ci",
    "Container image security": "container-images",
    "Copy-paste ratchet": "ci",
}
NEEDED_VALUE = re.compile(
    r"\$\{\{ (?:join\()?needs\.(\*|[\w-]+)\.([\w.]+)\)? \}\}"
)


def required_check(name):
    """Find the workflow job that reports a required check when ready."""
    names = (name, f"|| '{name}' }}}}")
    (job,) = (
        job
        for key, job in workflow_jobs(REQUIRED_CHECKS[name]).items()
        if job.get("name", key).endswith(names)
    )
    return job


def job_needs(job):
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def accepts(job, results, *, event="pull_request", outputs=None):
    """Run the step of a required check that reads the earlier jobs."""
    (step,) = (
        step for step in job["steps"] if ".result" in str(step.get("env", {}))
    )
    assert step.get("if", "always()") == "always()"
    assert "continue-on-error" not in step

    def value(match):
        need, field = match.groups()
        if need == "*":
            return ", ".join(results.values())
        if field == "result":
            return results[need]
        return (outputs or {}).get(field.removeprefix("outputs."), "")

    environment = {
        name: NEEDED_VALUE.sub(value, text)
        for name, text in step["env"].items()
    }
    return not subprocess.run(
        ["bash", "-e", "-c", workflow_program(step["run"])],
        cwd=ROOT,
        env={**os.environ, "GITHUB_EVENT_NAME": event, **environment},
        capture_output=True,
        timeout=20,
        check=False,
    ).returncode


def workflow_job_steps(name):
    return {
        job: config.get("steps", [])
        for job, config in workflow_jobs(name).items()
    }


def setup_commands(steps):
    """List the shell commands that run before the first check of a job."""
    commands = []
    for step in steps:
        if step.get("run", "").startswith("bash scripts/ci/ci.sh"):
            break
        commands += step.get("run", "").splitlines()
    return commands


def workflow_job_sources(source):
    """Return the YAML text of each job, by job name."""
    return {
        match[1]: match[2]
        for match in re.finditer(
            r"(?m)^  ([a-z][a-z0-9-]*):\n(.*?)(?=^  [a-z][a-z0-9-]*:|\Z)",
            source.split("\njobs:\n", 1)[1],
            re.S,
        )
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
BASH_WRAPPERS = ("bash scripts/ci/runner/run-as-ci-user.sh ",)
COMMAND_WRAPPERS = ("python3 -B -m scripts.ci.runner.offline ",)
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
            {"main-push", "container-images"} | FULL_PUSH_WORKFLOWS,
            push,
        )

    def test_no_workflow_filters_its_events_by_path(self) -> None:
        """Local runs start a workflow for every change, as GitHub does."""
        for path in WORKFLOWS.glob("*.yml"):
            events = ci_image_scope.events(path)
            for event, key in product(events, ("paths", "paths-ignore")):
                with self.subTest(workflow=path.stem, event=event):
                    self.assertNotIn(
                        key,
                        events[event] or (),
                        "Select the checks in changed-scope.py or in "
                        "container_scope.py. A required check that never "
                        "starts blocks the pull request.",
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
        needs = job_needs(definition)
        if job == "dependency-review":
            self.assertIn("github.event_name == 'pull_request'", condition)
        elif condition.startswith("always() && "):
            self.assertIn("main-mode", needs)
            self.assertEqual(
                f"always() && {DRAFT_GATE} && {FULL_PUSH_GATE}", condition
            )
        elif needs == ["main-mode"]:
            self.assertEqual(f"{DRAFT_GATE} && {FULL_PUSH_GATE}", condition)
        else:
            self.assertTrue(needs)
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
        for name in FULL_PUSH_WORKFLOWS | {"container-images"}:
            with self.subTest(workflow=name):
                caller = workflow_jobs(name)["main-mode"]
                self.assertEqual(
                    "./.github/workflows/verify-main-tree.yml", caller["uses"]
                )
                self.assertNotIn("with", caller)

    def test_one_workflow_always_publishes_the_ci_image_for_main(self) -> None:
        jobs = workflow_jobs("main-push")
        self.assertEqual({"prepare-ci-image", "save-ci-env"}, jobs.keys())
        publisher = jobs["prepare-ci-image"]
        # No condition and no earlier job can skip the publication.
        for key in ("if", "needs", "continue-on-error"):
            self.assertNotIn(key, publisher)
        self.assertIs(publisher["with"]["allow-publish"], True)
        source = (WORKFLOWS / "main-push.yml").read_text()
        self.assertIn("  cancel-in-progress: false\n", source)
        cache = jobs["save-ci-env"]
        self.assertEqual("prepare-ci-image", cache["needs"])
        self.assertIs(cache["steps"][-1]["with"]["save"], True)
        # Pushes, nightly runs and manual runs wait for that image.
        self.assertEqual(
            {
                "wait-for-image": "${{ github.ref == 'refs/heads/main' }}",
                "allow-publish": (
                    "${{ github.event_name == 'pull_request' && github.event."
                    "pull_request.head.repo.full_name == github.repository }}"
                ),
            },
            workflow_jobs("ci")["prepare-ci-image"]["with"],
        )

    def test_light_mode_needs_a_successful_verification(self) -> None:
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
        (retain,) = inventory[3:]
        self.assertTrue(
            retain["if"].startswith("github.event_name == 'pull_request'")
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
        *_, gate, publish, sign = release["steps"]
        self.assertEqual("bash scripts/ci/ci.sh scan-gate", gate["run"])
        self.assertEqual(
            "bash scripts/ci/ci.sh release-publish", publish["run"]
        )
        # Without a status function, every earlier step must have passed.
        self.assertEqual(
            "github.event_name == 'push' && matrix.recipe != ''",
            publish["if"],
        )
        self.assertEqual("steps.publish.outputs.digest != ''", sign["if"])
        self.assertEqual(
            {
                "subject-name": (
                    "ghcr.io/threemonth03/depositarai-${{ matrix.name }}"
                ),
                "subject-digest": "${{ steps.publish.outputs.digest }}",
                "push-to-registry": True,
                "create-storage-record": False,
            },
            sign["with"],
        )
        token = {
            step["run"].split()[-1]
            for step in release["steps"]
            if "GITHUB_TOKEN" in step.get("env", {})
        }
        self.assertEqual({"release-publish"}, token)
        self.assertNotIn("github.token", str(release["env"]))

    def test_nightly_starts_the_full_main_graph(self) -> None:
        for name in ("ci", "container-images"):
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
        jobs = workflow_jobs("ci")
        for name in ("validate", "private-website"):
            with self.subTest(job=name):
                self.assertEqual(
                    "${{ github.event.pull_request.draft && "
                    f"'{name} (draft)' || '{name}'" + " }}",
                    jobs[name]["name"],
                )

    def test_required_checks_run_and_reject_a_failed_job_before_them(self):
        pr_workflows = {
            name: options
            for name, event, options, _ in pull_request_workflows()
            if event == "pull_request"
        }
        for check, workflow in REQUIRED_CHECKS.items():
            options = pr_workflows[f"{workflow}.yml"]
            self.assertEqual({"types"}, options.keys())
            self.assertLessEqual({*PR_ACTIVITY_TYPES}, {*options["types"]})
            job = required_check(check)
            needs = job_needs(job)
            gate = f"always() && {DRAFT_GATE}" if needs else DRAFT_GATE
            self.assertTrue(job["if"].startswith(gate))
            if not needs:
                continue
            passed = dict.fromkeys(needs, "success")
            affected = {"affected": "true"}
            self.assertTrue(accepts(job, passed, outputs=affected))
            for need, outcome in product(needs, ("failure", "cancelled")):
                with self.subTest(check=check, need=need, outcome=outcome):
                    results = {**passed, need: outcome}
                    self.assertFalse(accepts(job, results, outputs=affected))

    def test_validate_accepts_only_a_skipped_coverage_job(self):
        job = required_check("validate")
        passed = dict.fromkeys(job_needs(job), "success")
        for event in ("pull_request", "push", "schedule"):
            full = event == "pull_request"
            expected = {**passed, "python-coverage": "skipped"}
            self.assertEqual(not full, accepts(job, expected, event=event))
            ready = passed if full else expected
            for need in passed.keys() - {"python-coverage"}:
                with self.subTest(event=event, need=need):
                    results = {**ready, need: "skipped"}
                    self.assertFalse(accepts(job, results, event=event))

    def test_only_an_unaffected_pull_request_may_skip_the_website_suites(self):
        job = required_check("private-website")
        passed = dict.fromkeys(job_needs(job), "success")
        suites = ("private-website-suites", "private-website-browser")
        for event, affected, *results in product(
            ("pull_request", "push"),
            ("true", "false", ""),
            ("success", "skipped"),
            ("success", "skipped"),
        ):
            case = (event, affected, *results)
            with self.subTest(case=case):
                self.assertEqual(
                    case
                    in {
                        ("pull_request", "true", "success", "success"),
                        ("push", "true", "success", "success"),
                        ("pull_request", "false", "skipped", "success"),
                    },
                    accepts(
                        job,
                        {**passed, **dict(zip(suites, results, strict=True))},
                        event=event,
                        outputs={"affected": affected},
                    ),
                )

    def test_no_selected_check_can_be_skipped_or_ignored(self):
        conditions = {
            "github.event_name == 'pull_request'",
            # A pull request may leave these scopes unchanged.
            "steps.scope.outputs.run != 'false'",
        }
        for name, job in workflow_jobs("ci").items():
            self.assertNotIn("continue-on-error", job)
            for step in job.get("steps", []):
                if not step.get("run", "").startswith("bash scripts/ci/ci.sh"):
                    continue
                with self.subTest(job=name, step=step["name"]):
                    self.assertNotIn("continue-on-error", step)
                    self.assertIn(step.get("if"), {None, *conditions})

    def test_image_matrix_only_runs_when_images_are_selected(self) -> None:
        scan = workflow_jobs("container-images")["scan"]
        self.assertEqual("inventory", scan["needs"])
        self.assertEqual(
            f"{DRAFT_GATE} && needs.inventory.outputs.images != '[]'",
            scan["if"],
        )
        self.assertFalse(scan["strategy"]["fail-fast"])
        self.assertFalse(scan.get("continue-on-error", False))

    def test_steps_that_read_a_built_image_run_only_after_a_build(self):
        # A scheduled run scans published images and builds nothing for them.
        conditions = {
            step["name"]: step.get("if", "").split(" && ")
            for step in workflow_jobs("container-images")["scan"]["steps"]
            if step.get("run", "").endswith((" scan-build", " scan-extractor"))
        }
        self.assertEqual(2, len(conditions))
        for name, condition in conditions.items():
            with self.subTest(step=name):
                self.assertIn("matrix.dockerfile != ''", condition)

    def test_container_image_security_requires_the_selected_scans(self):
        workflow = ROOT / ".github/workflows/container-images.yml"
        jobs = workflow_job_sources(workflow.read_text())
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

        retain_skipped = jobs["inventory"]["steps"][-1]
        self.assertEqual(
            "container-sarif-skipped", retain_skipped["with"]["name"]
        )
        self.assertTrue(retain_skipped["with"]["path"].endswith(".sarif"))

        retain, raw, gate, *_ = jobs["scan"]["steps"][-5:]
        self.assertTrue(
            retain["with"]["name"].startswith("container-sarif-image-")
        )
        self.assertTrue(retain["with"]["path"].endswith(".sarif"))
        self.assertTrue(raw["with"]["name"].startswith("container-scan-"))
        self.assertIn("container_scan gate", workflow_program(gate["run"]))
        self.assertNotIn("continue-on-error", gate)

    def test_each_issue_report_runs_only_for_its_event(self):
        source = (WORKFLOWS / "issue-reports.yml").read_text()
        workflow = yaml.load(source, yaml.BaseLoader)
        self.assertEqual({"workflow_run", "schedule"}, workflow["on"].keys())
        self.assertEqual({}, yaml.safe_load(source)["permissions"])
        jobs = workflow["jobs"]
        for name, event, permissions in (
            ("main-alert", "workflow_run", {"actions": "read"}),
            ("exception-review", "schedule", {"contents": "read"}),
        ):
            with self.subTest(job=name):
                job = jobs[name]
                self.assertEqual(
                    {**permissions, "issues": "write"}, job["permissions"]
                )
                self.assertRegex(
                    " ".join(job["if"].split()),
                    rf"^github\.event_name == '{event}'( && |$)",
                )
                checkout, report = job["steps"]
                self.assertEqual("${{ github.sha }}", checkout["with"]["ref"])
                self.assertEqual(
                    f"bash scripts/ci/ci.sh {name}", report["run"]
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
            "ci.yml:k3s-offline",
            "ci.yml:python-audit",
            "ci.yml:observability-offline",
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
            "python3 -B -m scripts.ci.runner.ci_image_dev\n",
        ):
            with self.subTest(script=script):
                self.assertEqual([], bash_only_syntax(script))
        for shell, expected in (
            ("bash", True),
            ("bash --noprofile --norc -eo pipefail {0}", True),
            (
                "bash scripts/ci/runner/run-as-ci-user.sh python-coverage {0}",
                True,
            ),
            (
                "python3 -B -m scripts.ci.runner.offline "
                "bash scripts/ci/runner/run-as-ci-user.sh {0}",
                True,
            ),
            (None, False),
            ("sh", False),
            ("sh -e {0}", False),
            ("python3 -B -m scripts.ci.runner.offline sh -e {0}", False),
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
        (step,) = (
            step
            for step in workflow_job_steps("ci")["lint"]
            if step.get("id") == "catalog-recipe"
        )
        self.assertEqual("github.event_name == 'pull_request'", step["if"])
        self.assertEqual("${{ github.sha }}", step["env"]["CI_HEAD_SHA"])
        self.assertIn(
            "github.event.pull_request.base.sha", step["env"]["CI_BASE_SHA"]
        )
        summary, _ = workflow_program(step["run"]).splitlines()
        with tempfile.TemporaryDirectory(prefix="catalog-ci-summary-") as raw:
            self.check_catalog_summary(Path(raw), summary)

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
        recipe = root / "src/depositarai/operations/catalog/backend.py"
        recipe.parent.mkdir(parents=True)
        recipe.write_text(
            'STAGED_FILES = ("staged.sh",)\n'
            'BUILD_FILES = ("Dockerfile",)\n'
            'DATA_FILES = ("removed.py", "data.py")\n'
        )
        paths = ("staged.sh", "Dockerfile", "removed.py", "data.py", "app.py")
        for path in paths:
            (root / path).write_bytes(b"base\n")
        identity = root / "src/depositarai/catalog/build/identity.py"
        identity.parent.mkdir(parents=True)
        record = f'RECIPE_VERSION = {{}}\nSAMPLE_SHA256 = "{"a" * 64}"\n'
        identity.write_text(record.format(1))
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
        identity.write_text(record.format(2))
        dictionary = "deploy/config/opensearch/dictionary/en/new.txt"
        (root / dictionary).parent.mkdir(parents=True)
        (root / dictionary).touch()
        for path in ("staged.sh", "Dockerfile", "app.py"):
            (root / path).write_bytes(b"changed\n")
        git("add", "-A")
        git("commit", "--quiet", "-m", "PR recipe and app changes")
        head = git("rev-parse", "HEAD")
        script = Path("scripts/ci/source/catalog_summary.py")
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
        self.assertIn("K3s catalog recipe version (1 → 2).", report)
        self.assertEqual(
            ["Dockerfile", dictionary, "removed.py", "staged.sh"],
            re.findall(r"(?m)^- `([^`]+)`$", report),
        )
        values["CI_BASE_SHA"] = head
        self.assertEqual("", run_summary())

    def test_compose_jobs_share_the_pinned_installer(self) -> None:
        installer = (
            "bash scripts/ci/install/github-env.sh "
            'install-compose "$RUNNER_TEMP"'
        )
        users = {
            job
            for job, steps in workflow_job_steps("ci").items()
            if installer in setup_commands(steps)
        }
        self.assertEqual({"private-website-suites"}, users)

    def test_hosted_ci_image_product_tests_run_as_ci(self) -> None:
        jobs = workflow_job_steps("ci")
        for job, wrapper in (
            ("core-tests", ""),
            ("k3s-offline", "python3 -B -m scripts.ci.runner.offline "),
        ):
            with self.subTest(job=job):
                (step,) = (
                    step
                    for step in jobs[job]
                    if step.get("run", "").startswith("bash scripts/ci/ci.sh")
                )
                self.assertEqual(
                    f"{wrapper}bash scripts/ci/runner/run-as-ci-user.sh "
                    "python-coverage {0}",
                    step["shell"],
                )

    def test_public_entry_suites_install_engine_on_the_system_socket(self):
        steps = workflow_job_steps("ci")["private-website-suites"]
        self.assertIn(
            'bash scripts/ci/install/install-test-engine.sh "$RUNNER_TEMP"',
            setup_commands(steps),
        )
        installer = (
            ROOT / "scripts/ci/install/install-test-engine.sh"
        ).read_text()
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
        web = (ROOT / "scripts/ci/web/test-search-web.sh").read_text()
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
            "depositarai.operations.dockerfile",
            owner,
            "node-base",
        ]
        command = f"$(python3 {' '.join(lookup)})"
        self.assertIn(f'node_image="mirror.gcr.io/library/{command}"', web)
        resolved = subprocess.check_output(
            [sys.executable, *lookup], cwd=ROOT, text=True, timeout=10
        )
        self.assertEqual(resolved.strip(), node)
        self.assertIn('scripts/ci/images/registry.py pull "$node_image"', web)

        from tests.support.public_entry_images import PROBE_IMAGE

        ((_, _, digest),) = self.official_pins(
            ROOT / "deploy/docker/api/Dockerfile"
        )
        self.assertEqual(f"mirror.gcr.io/library/python@{digest}", PROBE_IMAGE)

    def test_fixture_runners_configure_the_pull_mirror_before_the_gates(self):
        ci = workflow_job_steps("ci")
        mirror = (
            'bash scripts/ci/install/install-registry-mirror.sh "$RUNNER_TEMP"'
        )
        for job in (
            "private-website-fixture",
            "private-website-suites",
        ):
            with self.subTest(job=job):
                # The engine package replaces the mirror configuration.
                self.assertEqual(mirror, setup_commands(ci[job])[-1])
        setup = (
            ROOT / "scripts/ci/install/install-registry-mirror.sh"
        ).read_text()
        self.assertIn("readonly mirror='https://mirror.gcr.io'", setup)
        self.assertIn('"registry-mirrors" = [$mirror]', setup)


class CiWorkflowTests(unittest.TestCase):
    def test_a_required_check_waits_for_every_job(self):
        jobs = workflow_jobs("ci")
        advisory = {"python-audit", "dependency-review"}
        waited = set()
        for key, job in jobs.items():
            if any(name in job.get("name", key) for name in REQUIRED_CHECKS):
                waited |= {key} | job_ancestors(jobs, key)
        self.assertEqual(jobs.keys() - advisory, waited)

    def test_every_check_tests_the_commit_of_the_event(self):
        for name in ("ci", "ci-image", "verify-main-tree"):
            for job, steps in workflow_job_steps(name).items():
                with self.subTest(workflow=name, job=job):
                    checkouts = [
                        step["with"]
                        for step in steps
                        if step.get("uses", "").startswith("actions/checkout@")
                    ]
                    for options in checkouts:
                        self.assertEqual("${{ github.sha }}", options["ref"])
                        self.assertIs(options["persist-credentials"], False)
                    checks = "bash scripts/ci/ci.sh" in str(steps)
                    self.assertTrue(checkouts or not checks)
        # verify_main_tree.py reads this value from the log of the job.
        gate = required_check("validate")["steps"][0]
        self.assertEqual("${{ github.sha }}", gate["env"]["EXPECTED_SHA"])

    def test_website_suites_use_the_same_run_fixture_artifact(self):
        jobs = workflow_jobs("ci")
        fixture = "needs.private-website-fixture.outputs"
        self.assertEqual(
            "${{ steps.scope.outputs.run }}",
            jobs["private-website-fixture"]["outputs"]["affected"],
        )
        suites = jobs["private-website-suites"]
        self.assertEqual(f"{fixture}.affected == 'true'", suites["if"])
        steps = suites["steps"]
        (download,) = (
            index
            for index, step in enumerate(steps)
            if "download-artifact" in step.get("uses", "")
        )
        self.assertEqual(
            f"${{{{ {fixture}.image_artifact }}}}",
            steps[download]["with"]["name"],
        )
        (check,) = (
            index
            for index, step in enumerate(steps)
            if "CI_WEB_FIXTURE_ATTEMPT" in step.get("env", {})
        )
        self.assertLess(download, check)


if __name__ == "__main__":
    unittest.main()
