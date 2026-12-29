"""Check pull request triggers, concurrency and job dependencies."""

from __future__ import annotations

import ast
import re
import unittest
from itertools import product

import yaml

from scripts.ci.runner import ci_image_scope

from .fixtures import (
    DRAFT_GATE,
    PR_ACTIVITY_TYPES,
    WORKFLOWS,
    job_ancestors,
    pull_request_workflows,
)

CONDITION_TOKENS = re.compile(
    r"\bgithub\.event_name\s*(==|!=)\s*'([a-z_]+)'|"
    r"'(?:[^']|'')*'|&&|\|\||!(?!=)",
    re.I,
)
LOGICAL_OPERATORS = {"&&": " and ", "||": " or ", "!": " not "}
SKIP_OVERRIDE = re.compile(r"(?:!\s*cancelled|\balways)\s*\(\s*\)", re.I)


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

    def test_no_workflow_filters_its_events_by_path(self) -> None:
        """Local runs start a workflow for every change, as GitHub does."""
        for path in WORKFLOWS.glob("*.yml"):
            if path.name == "handbook.yml":
                # It only publishes, and no pull request starts it.
                continue
            events = ci_image_scope.events(path)
            for event, key in product(events, ("paths", "paths-ignore")):
                with self.subTest(workflow=path.stem, event=event):
                    self.assertNotIn(
                        key,
                        events[event] or (),
                        "Select the checks in changed_scope.py or in "
                        "container_scope.py. A required check that never "
                        "starts blocks the pull request.",
                    )

    def test_pull_request_workflows_run_when_ready(self) -> None:
        for workflow, event, options, _definition in pull_request_workflows():
            with self.subTest(workflow=workflow, event=event):
                expected = PR_ACTIVITY_TYPES
                if workflow == "contribution.yml":
                    expected += ("edited",)
                self.assertCountEqual(expected, options.get("types", []))

    def test_an_edit_of_a_merged_pull_request_starts_no_check(self) -> None:
        for workflow, event, options, definition in pull_request_workflows():
            if "edited" not in options.get("types", []):
                continue
            for name, job in definition["jobs"].items():
                with self.subTest(workflow=workflow, event=event, job=name):
                    self.assertIn(
                        "github.event.pull_request.state == 'open'", job["if"]
                    )

    def test_no_merge_cancels_the_run_of_another(self) -> None:
        """The alert takes a cancelled run on main for a failure."""
        for path in WORKFLOWS.glob("*.yml"):
            workflow = yaml.load(path.read_text(), yaml.BaseLoader)
            if "push" not in workflow["on"]:
                continue
            for scope in (workflow, *workflow["jobs"].values()):
                if "concurrency" not in scope:
                    continue
                with self.subTest(path.name, group=scope["concurrency"]):
                    self.assertTrue(
                        "github.sha" in scope["concurrency"]["group"]
                        or scope["concurrency"].get("queue") == "max"
                    )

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
