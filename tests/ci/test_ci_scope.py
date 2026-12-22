from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from yaml.nodes import ScalarNode

from scripts.ci.programs_in_strings import yaml_fields
from search.operations.shared.paths import repository_root
from tests.support.ci_workflow import workflow_program

pytestmark = [pytest.mark.integration, pytest.mark.host_contracts]


ROOT = repository_root()
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"
WEBSITE_JOBS = (
    "private-website-fixture",
    "private-website-oss-policy-common",
    "private-website-oss-policy",
    "private-website-oss-policy-native",
    "private-website-oss-policy-runtime",
    "private-website-oss-gateway",
    "private-website-oss-gateway-b",
    "private-website-browser",
)
WEBSITE_SCOPE_GUARD = "steps.scope.outputs.run != 'false'"
AGGREGATE_GUARD = (
    "always() && github.event.pull_request.draft != true && "
    "(github.event_name != 'push' || "
    "needs.prepare-ci-image.result != 'skipped')"
)
FULL_WORKFLOW_GUARD = (
    "github.event.pull_request.draft != true && "
    "(github.event_name != 'push' || needs.main-mode.outputs.mode != 'light')"
)


class ProjectEntryPointTests(unittest.TestCase):
    def test_project_entrypoints_expose_product_and_checks(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        targets = {
            name
            for rule in re.findall(
                r"^([^\s:#][^#:\n]*):(?!=)",
                makefile.replace("\\\n", " "),
                flags=re.MULTILINE,
            )
            for name in rule.split()
            if name != ".PHONY"
        }
        # This public target list may only shrink as entry points retire.
        allowed = {"ci-dev", "format", "help", "images", "release", "test"}
        self.assertFalse(
            targets - allowed,
            f"New public Make targets: {', '.join(sorted(targets - allowed))}",
        )
        self.assertIn(".DEFAULT_GOAL := help", makefile)

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        lowered = readme.casefold()
        for excluded in ("jupyterhub", "openwebui", "inference-gateway"):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, lowered)


class GitFixture:
    """A disposable local repository; no remote, Docker or network calls."""

    CANDIDATE = "tests/deployment/test_product_module_boundaries.py"

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.revision = 0
        self.git("init", "-q")
        for relative in (
            self.CANDIDATE,
            "web/App.tsx",
            "search/shared.py",
            "docs/guide.md",
        ):
            self.edit(relative)

    def git(self, *arguments: str) -> str:
        return (
            subprocess.check_output(
                [
                    "git",
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "user.name=CI Test",
                    "-c",
                    "user.email=ci@example.invalid",
                    *arguments,
                ],
                cwd=self.directory,
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )

    def commit(self) -> str:
        self.git("add", "--all")
        self.git("commit", "-qm", "fixture", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def edit(self, *relatives: str) -> None:
        for relative in relatives:
            self.revision += 1
            target = self.directory / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"revision {self.revision}\n")

    def chmod(self, mode: int) -> None:
        (self.directory / self.CANDIDATE).chmod(mode)

    def delete(self) -> None:
        (self.directory / self.CANDIDATE).unlink()

    def symlink(self) -> None:
        self.delete()
        (self.directory / self.CANDIDATE).symlink_to("/dev/null")

    def move(self, source: str, target: str) -> None:
        (self.directory / target).parent.mkdir(parents=True, exist_ok=True)
        (self.directory / source).rename(self.directory / target)


class SpecialistChangedScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "depositar_ci_changed_scope", ROOT / "scripts/ci/changed-scope.py"
        )
        assert spec is not None and spec.loader is not None
        cls.scope = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.scope)

    def test_only_explicitly_unrelated_paths_skip_specialist_builds(self):
        cases = (
            (["README.md", "docs/guide/architecture.md"], {"docs"}),
            (
                ["web/src/App.tsx", "web/package-lock.json"],
                {"private-website"},
            ),
            (["scripts/test-search-web.sh"], {"private-website"}),
        )
        for paths, expected in cases:
            with self.subTest(paths=paths):
                self.assertEqual(expected, self.scope.required_jobs(paths))

    def test_shared_and_unknown_paths_keep_the_website_gate(self):
        for paths in (
            [],
            ["search/catalog/query.py"],
            ["search/api/conversation/turn_replies.py"],
            [".github/workflows/ci.yml"],
            ["scripts/ci/changed-scope.py"],
            ["tests/new_dependency.py"],
            [".dockerignore"],
            ["unknown/new_dependency.py"],
            ["web/src/App.tsx", "unknown/new_dependency.py"],
        ):
            with self.subTest(paths=paths):
                self.assertEqual(
                    {"private-website"}, self.scope.required_jobs(paths)
                )

    def test_shared_inputs_and_uncertain_diffs_keep_all_gates(self):
        self.scope.validate_scopes(ROOT)
        with (
            patch.dict(
                self.scope.PATH_SCOPES, {"docs": ("missing-directory/**",)}
            ),
            self.assertRaisesRegex(ValueError, "missing-directory"),
        ):
            self.scope.validate_scopes(ROOT)
        for path in (
            "dependencies/uv.lock",
            "scripts/ci/jobs.toml",
            "docs/../search/catalog/query.py",
            "docs/report\nmalformed.md",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    self.scope.JOBS, self.scope.required_jobs([path])
                )

    def test_non_pr_events_and_invalid_sha_do_not_even_query_git(self):
        environments = [
            {"GITHUB_EVENT_NAME": event}
            for event in ("push", "workflow_dispatch", "")
        ]
        environments.append(
            {"GITHUB_EVENT_NAME": "pull_request", "CI_BASE_SHA": "main"}
        )
        with patch.object(
            self.scope.subprocess, "run", side_effect=AssertionError
        ):
            for environment in environments:
                with self.subTest(environment=environment):
                    self.assertEqual(
                        self.scope.JOBS,
                        self.scope.changed_jobs(environment, cwd=ROOT),
                    )

    def test_git_failure_and_timeout_fall_back_to_all_gates(self):
        environment = {
            "GITHUB_EVENT_NAME": "pull_request",
            "CI_BASE_SHA": "a" * 40,
            "CI_HEAD_SHA": "b" * 40,
        }
        for error in (OSError(), subprocess.TimeoutExpired("git", 10)):
            with self.subTest(error=type(error).__name__):
                with patch.object(
                    self.scope.subprocess, "run", side_effect=error
                ):
                    self.assertEqual(
                        self.scope.JOBS,
                        self.scope.changed_jobs(environment, cwd=ROOT),
                    )

    def test_real_git_diff_covers_whole_pr_deletions_and_renames(self):
        # Git only, inside a disposable repository; no Docker or remote calls.
        with tempfile.TemporaryDirectory(prefix="depositar-ci-paths-") as raw:
            directory = Path(raw)

            def git(*arguments):
                return (
                    subprocess.check_output(
                        [
                            "git",
                            "-c",
                            "commit.gpgsign=false",
                            "-c",
                            "core.hooksPath=/dev/null",
                            *arguments,
                        ],
                        cwd=directory,
                        stderr=subprocess.DEVNULL,
                    )
                    .decode()
                    .strip()
                )

            def commit():
                git("add", "--all")
                git(
                    "-c",
                    "user.name=CI Test",
                    "-c",
                    "user.email=ci@example.invalid",
                    "commit",
                    "-qm",
                    "fixture",
                )
                return git("rev-parse", "HEAD")

            git("init", "-q")
            (directory / "web").mkdir()
            (directory / "search/http").mkdir(parents=True)
            (directory / "web/App.tsx").write_text("old frontend\n")
            (directory / "search/http/shared.py").write_text(
                "shared dependency\n"
            )
            base = commit()
            (directory / "web/App.tsx").write_text("new frontend\n")
            head = commit()
            environment = {
                "GITHUB_EVENT_NAME": "pull_request",
                "CI_BASE_SHA": base,
                "CI_HEAD_SHA": head,
            }
            self.assertEqual(
                {"private-website"},
                self.scope.changed_jobs(environment, cwd=directory),
            )
            (directory / "docs/guide").mkdir(parents=True)
            (directory / "search/http/shared.py").rename(
                directory / "docs/guide/moved.md"
            )
            environment["CI_HEAD_SHA"] = commit()
            # Treating a rename as just its destination would miss removed
            # code.
            self.assertEqual(
                self.scope.JOBS,
                self.scope.changed_jobs(environment, cwd=directory),
            )
            (directory / "docs/guide/moved.md").write_text(
                "later documentation edit\n"
            )
            environment["CI_HEAD_SHA"] = commit()
            # Looking only at HEAD~1 would now miss the earlier shared removal.
            self.assertEqual(
                self.scope.JOBS,
                self.scope.changed_jobs(environment, cwd=directory),
            )
            environment["CI_BASE_SHA"] = "f" * 40
            self.assertEqual(
                self.scope.JOBS,
                self.scope.changed_jobs(environment, cwd=directory),
            )
            environment["CI_BASE_SHA"] = base
            environment["CI_HEAD_SHA"] = head
            self.assertEqual(
                self.scope.JOBS,
                self.scope.changed_jobs(environment, cwd=directory),
            )

    def test_only_the_verified_core_test_candidate_skips_specialist_builds(
        self,
    ):
        candidate = "tests/deployment/test_product_module_boundaries.py"
        other_core_only = {
            "tests/ci/test_ci_workflows.py",
            "tests/ci/test_python_lint_gate.py",
        }
        self.assertEqual(
            {candidate, *other_core_only}, self.scope.CORE_ONLY_TESTS
        )
        for path in other_core_only:
            with self.subTest(path=path):
                self.assertEqual(
                    set(), self.scope.required_jobs([path], frozenset({path}))
                )
                self.assertEqual(
                    {"private-website"}, self.scope.required_jobs([path])
                )
        verified = frozenset({candidate})
        website = {"private-website"}
        for paths, edits, expected in (
            ([candidate], verified, set()),
            ([candidate, "docs/guide/development.md"], verified, {"docs"}),
            ([candidate, "web/src/App.tsx"], verified, website),
            ([candidate], frozenset(), {"private-website"}),
            (
                [candidate, "search/catalog/query.py"],
                verified,
                {"private-website"},
            ),
            (
                [candidate, "scripts/ci/changed-scope.py"],
                verified,
                {"private-website"},
            ),
        ):
            with self.subTest(paths=paths, edits=edits):
                self.assertEqual(
                    expected, self.scope.required_jobs(paths, edits)
                )
        # Verification names only the exact candidate. Shared fixtures,
        # siblings and look-alikes are never exempt.
        for other in (
            "tests/deployment/gateway/test_activation.py",
            "tests/deployment/test_product_module_boundaries.pyc",
            "tests/deployment/test_product_module_boundaries.py/x",
            "tests/deployment/test_other.py",
        ):
            with self.subTest(other=other):
                self.assertEqual(
                    {"private-website"},
                    self.scope.required_jobs([other], frozenset({other})),
                )

    def test_raw_diff_parser_accepts_only_exact_regular_content_edits(self):
        def raw(mode_a, mode_b, status, path="a.py"):
            line = f":{mode_a} {mode_b} {'1' * 40} {'2' * 40} {status}"
            return f"{line}\0{path}\0".encode()

        self.assertEqual(([], frozenset()), self.scope.content_edits(b""))
        self.assertEqual(
            (["a.py"], frozenset({"a.py"})),
            self.scope.content_edits(raw("100644", "100644", "M")),
        )
        for modes in (
            ("100644", "100755", "M"),
            ("100755", "100755", "M"),
            ("120000", "120000", "M"),
            ("160000", "160000", "M"),
            ("100644", "120000", "T"),
            ("000000", "100644", "A"),
            ("100644", "000000", "D"),
        ):
            with self.subTest(modes=modes):
                self.assertEqual(
                    (["a.py"], frozenset()),
                    self.scope.content_edits(raw(*modes)),
                )
        for output in (
            raw("100644", "100644", "M")[:-1],
            raw("100644", "100644", "M") + b"extra\0",
            b":100644 100644 abc def M\0a.py\0",
            raw("100644", "100644", "R100"),
        ):
            with self.subTest(output=output):
                self.assertIsNone(self.scope.content_edits(output))
        with self.assertRaises(UnicodeError):
            # changed_jobs catches this and keeps every gate.
            self.scope.content_edits(
                raw("100644", "100644", "M").replace(b"a.py", b"\xff")
            )

    def test_unknown_raw_status_keeps_all_gates_beside_a_valid_edit(self):
        candidate = GitFixture.CANDIDATE

        def raw(status, path):
            line = f":100644 100644 {'1' * 40} {'2' * 40} {status}"
            return f"{line}\0{path}\0".encode()

        for status in ("A", "D", "M", "T"):
            with self.subTest(status=status):
                self.assertIsNotNone(
                    self.scope.content_edits(raw(status, "docs/a.md"))
                )
        valid = raw("M", candidate)
        for status in ("X", "U", "B", "C100", "R100", "m", "", "MM", "?"):
            with self.subTest(status=status):
                output = valid + raw(status, "docs/guide/development.md")
                self.assertIsNone(self.scope.content_edits(output))
                self.assertIsNone(
                    self.scope.content_edits(raw(status, "docs/a.md"))
                )

        base, head = "a" * 40, "b" * 40
        environment = {
            "GITHUB_EVENT_NAME": "pull_request",
            "CI_BASE_SHA": base,
            "CI_HEAD_SHA": head,
        }

        def jobs_for(output):
            def run(command, **kwargs):
                if command[:2] == ["git", "diff"]:
                    stdout = output
                elif command[-1] == "HEAD":
                    stdout = head.encode() + b"\n"
                else:
                    stdout = base.encode() + b"\n"
                return subprocess.CompletedProcess(command, 0, stdout=stdout)

            with patch.object(self.scope.subprocess, "run", side_effect=run):
                return self.scope.changed_jobs(environment, cwd=ROOT)

        self.assertEqual(set(), jobs_for(valid + raw("M", "docs/a.md")))
        self.assertEqual(
            self.scope.JOBS, jobs_for(valid + raw("X", "docs/a.md"))
        )

    def test_real_git_fixture_only_edit_is_narrow_and_whole_pr(self):
        candidate = GitFixture.CANDIDATE
        jobs = self.scope.JOBS
        website = {"private-website"}
        # Each row is one PR on top of the previous row's head.
        scenarios = (
            (set(), "pull_request", [("edit", candidate)]),
            (set(), "pull_request", [("edit", candidate, "docs/guide.md")]),
            (website, "pull_request", [("edit", candidate, "web/App.tsx")]),
            (
                website,
                "pull_request",
                [("edit", candidate, "search/shared.py")],
            ),
            (jobs - {"docs"}, "push", [("edit", candidate)]),
            (website, "pull_request", []),
            (website, "pull_request", [("chmod", 0o755)]),
            (website, "pull_request", [("chmod", 0o644), ("edit", candidate)]),
            (set(), "pull_request", [("edit", candidate)]),
            (website, "pull_request", [("symlink",)]),
            (website, "pull_request", [("delete",), ("edit", candidate)]),
            (website, "pull_request", [("delete",)]),
            (website, "pull_request", [("edit", candidate)]),
            (website, "pull_request", [("move", candidate, "docs/moved.md")]),
            (website, "pull_request", [("move", "docs/moved.md", candidate)]),
        )
        with tempfile.TemporaryDirectory(
            prefix="depositar-ci-fixture-"
        ) as raw:
            fixture = GitFixture(Path(raw))
            for index, (expected, event, steps) in enumerate(scenarios):
                with self.subTest(index=index, event=event, steps=steps):
                    base = fixture.commit()
                    for method, *arguments in steps:
                        getattr(fixture, method)(*arguments)
                    head = fixture.commit()
                    self.assertEqual(
                        expected, self.changed(fixture, base, head, event)
                    )
            # A head that is not the checked-out commit never earns the skip.
            base = fixture.commit()
            fixture.edit(candidate)
            head = fixture.commit()
            fixture.edit(candidate)
            fixture.commit()
            self.assertEqual(jobs, self.changed(fixture, base, head))

    def test_real_git_base_must_be_a_commit_identity(self):
        candidate = GitFixture.CANDIDATE
        with tempfile.TemporaryDirectory(
            prefix="depositar-ci-base-kind-"
        ) as raw:
            fixture = GitFixture(Path(raw))
            base = fixture.commit()
            fixture.edit(candidate)
            head = fixture.commit()
            self.assertEqual(set(), self.changed(fixture, base, head))
            tree = fixture.git("rev-parse", base + "^{tree}")
            fixture.git("tag", "-a", "-m", "base", "base-tag", base)
            tag = fixture.git("rev-parse", "base-tag")
            for kind, identity in (("tree", tree), ("tag", tag)):
                with self.subTest(kind=kind):
                    self.assertNotEqual(base, identity)
                    # Git itself would happily diff this against the head.
                    fixture.git("diff", "--raw", identity, head)
                    self.assertEqual(
                        self.scope.JOBS, self.changed(fixture, identity, head)
                    )

    def changed(self, fixture, base, head, event="pull_request"):
        return self.scope.changed_jobs(
            {
                "GITHUB_EVENT_NAME": event,
                "CI_BASE_SHA": base,
                "CI_HEAD_SHA": head,
            },
            cwd=fixture.directory,
        )

    def test_workflow_keeps_required_checks_and_the_complete_validate_gate(
        self,
    ):
        # SafeLoader resolves aliases and merge keys in jobs and steps.
        workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
        jobs = workflow["jobs"]
        validate_dependencies = {
            "lint": "LINT_RESULT",
            "core-source": "SOURCE_RESULT",
            "core-host": "HOST_RESULT",
            "core-host-api": "HOST_API_RESULT",
            "core-host-contracts": "HOST_CONTRACTS_RESULT",
            "core-host-docker": "HOST_DOCKER_RESULT",
            "core-api": "API_RESULT",
            "web-static": "WEB_STATIC_RESULT",
            "image-policy": "IMAGE_POLICY_RESULT",
            "k3s-offline": "K3S_RESULT",
        }
        self.assertEqual(
            {
                *validate_dependencies,
                "main-mode",
                "prepare-ci-image",
                "python-coverage",
                "validate",
                "private-website",
                *WEBSITE_JOBS,
            },
            set(jobs),
        )
        self.assertNotIn("if", jobs["main-mode"])
        self.assertEqual("main-mode", jobs["prepare-ci-image"]["needs"])
        self.assertEqual(FULL_WORKFLOW_GUARD, jobs["prepare-ci-image"]["if"])
        validate = jobs["validate"]
        self.assertCountEqual(
            [*validate_dependencies, "python-coverage", "prepare-ci-image"],
            validate["needs"],
        )
        self.assertEqual(AGGREGATE_GUARD, validate["if"])
        results = next(
            step
            for step in validate["steps"]
            if "LINT_RESULT" in step.get("env", {})
        )
        for name, variable in validate_dependencies.items():
            self.assertEqual(
                f"${{{{ needs.{name}.result }}}}", results["env"][variable]
            )
            self.assertIn(
                f'test "${variable}" = success', results["run"].splitlines()
            )
        self.assertEqual(
            "${{ github.event_name != 'pull_request' && 'success' || "
            "needs.python-coverage.result }}",
            results["env"]["COVERAGE_RESULT"],
        )
        self.assertIn(
            'test "$COVERAGE_RESULT" = success', results["run"].splitlines()
        )
        source_job = jobs["core-source"]
        self.assertEqual("prepare-ci-image", source_job["needs"])
        self.assertIn(
            "python3 -I -S -B scripts/ci/secret_scan.py",
            [
                workflow_program(step.get("run", ""))
                for step in source_job["steps"]
            ],
        )
        for name in WEBSITE_JOBS:
            with self.subTest(job=name):
                self.assert_website_job(name, jobs[name])
        aggregate = jobs["private-website"]
        self.assertCountEqual(
            [*WEBSITE_JOBS, "prepare-ci-image"], aggregate["needs"]
        )
        self.assertEqual(AGGREGATE_GUARD, aggregate["if"])
        for step in aggregate["steps"]:
            self.assertNotIn(
                "test-search-web.sh", workflow_program(step.get("run", ""))
            )
        # PyYAML's YAML 1.1 resolver can read the unquoted `on` as True.
        events = workflow.get("on", workflow.get(True))
        for options in events.values():
            self.assertNotIn("paths-ignore", options or {})

    def assert_website_job(self, name, job):
        self.assertEqual("ubuntu-24.04", job["runs-on"])
        if name == "private-website-fixture":
            self.assertEqual("main-mode", job["needs"])
            self.assertEqual(FULL_WORKFLOW_GUARD, job["if"])
        else:
            self.assertEqual(["private-website-fixture"], job["needs"])
        checkout = next(
            step
            for step in job["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        )
        depth = 0 if name == "private-website-browser" else 2
        self.assertEqual(depth, checkout["with"]["fetch-depth"])
        steps = {step.get("id"): step for step in job["steps"]}
        scope = steps["scope"]
        self.assertEqual(
            "python3 scripts/ci/changed-scope.py private-website >> "
            '"$GITHUB_OUTPUT"',
            scope["run"],
        )
        self.assertEqual(
            "${{ github.event.pull_request.base.sha }}",
            scope["env"]["CI_BASE_SHA"],
        )
        self.assertEqual("${{ github.sha }}", scope["env"]["CI_HEAD_SHA"])
        unaffected = next(
            step
            for step in job["steps"]
            if step.get("name") == "Report unaffected gate"
        )
        self.assertEqual(
            "steps.scope.outputs.run == 'false'", unaffected["if"]
        )
        self.assertEqual(WEBSITE_SCOPE_GUARD, steps["website"]["if"])
        self.assertEqual(
            f"bash scripts/test-search-web.sh {name}",
            workflow_program(steps["website"]["run"]),
        )
        for field, value in (
            ("scope_run", "steps.scope.outputs.run"),
            ("gate_outcome", "steps.website.outcome"),
            ("source_sha", "steps.source.outputs.sha"),
            ("source_tree", "steps.source.outputs.tree"),
        ):
            self.assertEqual(f"${{{{ {value} }}}}", job["outputs"][field])

    def test_cache_is_downloads_only_bounded_and_not_a_test_skip(self):
        source = CI_WORKFLOW.read_text(encoding="utf-8")
        jobs = yaml.safe_load(source)["jobs"]
        cache_pin = "55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
        cache_actions = [
            f"actions/cache/{action}@{cache_pin}"
            for action in ("restore", "save")
        ]
        for name in (*WEBSITE_JOBS, "private-website"):
            with self.subTest(job=name):
                cache_steps = [
                    step
                    for step in jobs[name]["steps"]
                    if step.get("uses", "").startswith(
                        ("actions/cache@", "actions/cache/")
                    )
                ]
                if name in {
                    "private-website-fixture",
                    "private-website-browser",
                }:
                    self.assertEqual(
                        cache_actions, [step["uses"] for step in cache_steps]
                    )
                    self.assert_npm_download_cache(*cache_steps)
                    self.assertEqual(
                        cache_steps,
                        [
                            step
                            for step in jobs[name]["steps"]
                            if step.get("continue-on-error") is True
                        ],
                    )
                else:
                    self.assertEqual([], cache_steps)
        runtime = jobs["private-website-oss-policy-runtime"]
        self.assertNotIn("continue-on-error", runtime)
        for step in runtime["steps"]:
            self.assertNotIn("continue-on-error", step)
        for job in jobs.values():
            for step in job.get("steps", []):
                self.assertNotIn(
                    "web/node_modules", step.get("with", {}).get("path", "")
                )
                if "test-search-web.sh" in workflow_program(
                    step.get("run", "")
                ):
                    self.assertNotIn("cache-hit", step.get("if", ""))
                    self.assertNotIn("cache-hit", job.get("if", ""))

        # Version annotations are comments on the defining action scalars.
        lines = source.splitlines()
        for _, key, value, _ in yaml_fields(
            yaml.compose(source, Loader=yaml.SafeLoader)
        ):
            if (
                key.value == "uses"
                and isinstance(value, ScalarNode)
                and value.value in cache_actions
            ):
                end = value.end_mark
                self.assertEqual(
                    "# v6.1.0", lines[end.line][end.column :].strip()
                )

    def assert_npm_download_cache(self, restore, save):
        for step in (restore, save):
            self.assertEqual(
                "${{ runner.temp }}/depositar-npm/_cacache",
                step["with"]["path"],
            )
            self.assertEqual(2, step["timeout-minutes"])
            self.assertIs(step["continue-on-error"], True)
        self.assertIn(
            "hashFiles('web/package-lock.json')", restore["with"]["key"]
        )
        self.assertIn("runner.arch", restore["with"]["key"])
        self.assertEqual(1, restore["env"]["SEGMENT_DOWNLOAD_TIMEOUT_MINS"])
        self.assertEqual(WEBSITE_SCOPE_GUARD, restore["if"])
        self.assertIn(
            "github.event.pull_request.head.repo.full_name == "
            "github.repository",
            save["if"],
        )
        self.assertIn(f"success() && {WEBSITE_SCOPE_GUARD}", save["if"])


class NpmInstallerTests(unittest.TestCase):
    def test_shared_installer_uses_ci_with_the_fixed_flags(self):
        with tempfile.TemporaryDirectory(prefix="install-npm-") as raw:
            directory = Path(raw)
            npm = directory / "npm"
            npm.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
            npm.chmod(0o700)
            result = subprocess.run(
                [
                    "bash",
                    "scripts/ci/install-npm.sh",
                    "project with spaces",
                    "--prefer-offline",
                ],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": str(directory) + os.pathsep + os.environ["PATH"],
                },
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )
        self.assertEqual(
            [
                "ci",
                "--prefix",
                "project with spaces",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--prefer-offline",
            ],
            result.stdout.splitlines(),
        )


if __name__ == "__main__":
    unittest.main()
