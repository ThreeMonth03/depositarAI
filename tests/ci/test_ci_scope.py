from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from functools import cache
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from yaml.nodes import ScalarNode

from scripts.ci.programs_in_strings import yaml_fields
from search.operations import dockerfile
from search.operations.shared.paths import repository_root
from tests.support.ci_workflow import workflow_program

pytestmark = [pytest.mark.integration, pytest.mark.host_contracts]


ROOT = repository_root()
# Allow for Python startup under coverage and concurrent fixture processes.
WEB_SCRIPT_TIMEOUT = 90 if "COVERAGE_PROCESS_CONFIG" in os.environ else 20
WEB_MARKER_TIMEOUT = WEB_SCRIPT_TIMEOUT // 3
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"
WEBSITE_SUITES = {
    "private-website-fixture": "oss-policy-common",
    "private-website-oss-policy-common": "oss-policy-common",
    "private-website-oss-policy": "oss-policy-anubis",
    "private-website-oss-policy-native": "oss-policy-native",
    "private-website-oss-policy-runtime": "oss-policy-runtime",
    "private-website-oss-gateway": "oss-gateway-a",
    "private-website-oss-gateway-b": "oss-gateway-b",
    "private-website-browser": "browser",
}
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
LINT_ROOTS = ("search", "scripts", "tests", "deploy/docker")
WEB_NPM_INSTALL = ["bash", "/install-npm.sh", "/web", "--prefer-offline"]
PYTHON_BASE = dockerfile.base("deploy/docker/api/Dockerfile", "python-base")
PYTHON_CONTEXT = (
    PYTHON_BASE
    + "=docker-image://mirror.gcr.io/library/python@"
    + PYTHON_BASE.rsplit("@", 1)[1]
)


def lint_roots(source: str) -> tuple[str, ...]:
    """Read the reviewed root-only array, not an unrelated filename comment."""
    match = re.search(r"(?m)^lint_roots=\(([^)]*)\)$", source)
    if match is None:
        raise AssertionError("Whole-product lint root declaration is missing")
    return tuple(shlex.split(match.group(1)))


def covered_by_roots(relative: str, roots: tuple[str, ...]) -> bool:
    path = Path(relative)
    return any(
        path == Path(root) or Path(root) in path.parents for root in roots
    )


class SearchCIScopeTests(unittest.TestCase):
    def test_private_runtime_components_are_in_the_product_gate(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        for check in (
            "core-host-contracts",
            "core-host-runtime",
            "core-host-runtime-docker",
        ):
            self.assertIn(f"run: bash scripts/ci/ci.sh {check}", workflow)
        self.assertIn("run: bash scripts/ci/ci.sh core-api", workflow)
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("product-prepare-query", makefile)
        self.assertNotRegex(
            makefile, r"(?m)^product-(?:install|update|rollback):"
        )

    def test_quality_and_native_components_remain_in_current_product_checks(
        self,
    ) -> None:
        style = (ROOT / "scripts/test-search-api.sh").read_text()
        self.assertEqual(LINT_ROOTS, lint_roots(style))
        for relative in (
            "scripts/depositarai.py",
            "search/api/retrieval/pipeline.py",
            "search/planning/index_filters.py",
        ):
            with self.subTest(relative=relative):
                self.assertTrue(covered_by_roots(relative, lint_roots(style)))

    def test_style_gate_covers_product_roots_directly(
        self,
    ) -> None:
        source = (ROOT / "scripts/test-search-api.sh").read_text(
            encoding="utf-8"
        )
        self.assertEqual(LINT_ROOTS, lint_roots(source))
        self.assertIn('cd "$project_dir"', source)
        self.assertNotIn("api_python=", source)
        self.assertIn('"${lint_roots[@]}"', source)
        for relative in (
            "search/new_package/nested/new_component.py",
            "scripts/ci/new_operator_helper.py",
            "tests/new_area/test_new_feature.py",
            "deploy/docker/new_service/healthcheck.py",
        ):
            with self.subTest(relative=relative):
                self.assertTrue(covered_by_roots(relative, lint_roots(source)))
                self.assertNotIn(relative, source)
        for outside in (
            "model-cache/model.py",
            "runtime/private_config.py",
            "legacy/notebook.py",
        ):
            with self.subTest(outside=outside):
                self.assertFalse(covered_by_roots(outside, lint_roots(source)))

    def test_workflow_runs_only_the_search_product_suite(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(
            encoding="utf-8"
        )
        for check_id in ("core-host-tests", "api-images", "core-api"):
            self.assertIn(f"run: bash scripts/ci/ci.sh {check_id}", workflow)
        self.assertNotIn("research-components:", workflow)
        self.assertNotIn("calendar-research:", workflow)
        self.assertIn(
            "run: bash scripts/ci/ci.sh private-website-browser", workflow
        )
        self.assertNotIn("run: make ci", workflow)

    def test_search_suite_has_no_legacy_service_dependency(self) -> None:
        script = (ROOT / "scripts/ci/test-integration.sh").read_text(
            encoding="utf-8"
        )
        lowered = script.casefold()
        for excluded in (
            "jupyter",
            "openwebui",
            "inference-gateway",
            "long_context",
            "leetcode",
            "gptoss",
        ):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, lowered)
        for required in (
            "deploy/compose/compose.catalog.yaml",
            "python3 scripts/validate_catalog_compose.py",
        ):
            with self.subTest(required=required):
                self.assertIn(required, script)
        self.assertNotIn("compose.catalog.gpu.yaml", script)
        self.assertNotIn("SEARCH_OLLAMA_ACCELERATOR", script)
        self.assertNotIn("SEARCH_OLLAMA_GPU_DEVICE", script)

    def test_search_entrypoints_use_only_the_search_helper(self) -> None:
        entrypoints = ("bootstrap-catalog.sh",)
        for name in entrypoints:
            with self.subTest(name=name):
                source = (ROOT / "scripts" / name).read_text(encoding="utf-8")
                self.assertIn(
                    'source "$project_dir/scripts/search-lib.sh"', source
                )
                self.assertNotIn("scripts/lib.sh", source)

        ci_script = (ROOT / "scripts/ci/check-core-shell.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("scripts/search-lib.sh", ci_script)
        self.assertNotIn("scripts/lib.sh", ci_script)

        helper = (ROOT / "scripts/search-lib.sh").read_text(encoding="utf-8")
        functions = set(re.findall(r"(?m)^([a-z][a-z0-9_]*)\(\) \{$", helper))
        self.assertEqual(
            {
                "die",
                "require_command",
                "load_search_env",
                "require_env",
                "path_is_within",
            },
            functions,
        )
        self.assertIn('python3 "$parser" "$env_file"', helper)
        self.assertIn("scripts/read_env.py", helper)
        for excluded in (
            "backup",
            "jupyter",
            "openwebui",
            "inference-gateway",
            "notebook",
            "nvidia",
            "data_root",
        ):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, helper.casefold())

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
        allowed = {
            "check-embedded-programs",
            "ci",
            "ci-dev",
            "format",
            "help",
            "lint",
            "product-build-catalog-images",
            "product-build-vectors",
            "product-doctor",
            "product-import-index",
            "product-prepare-index",
            "product-prepare-query",
            "product-prepare-secrets",
            "product-reconcile-index",
            "product-start-index",
            "product-status",
            "product-sync",
            "regenerate-lint",
            "release",
            "static",
            "static-chart-config",
            "static-chart-policy",
            "static-chart-scan",
            "static-contribution",
            "static-contribution-fixtures",
            "static-docs",
            "static-duplication",
            "static-image-policy",
            "static-k3s-fixtures",
            "static-k3s-lint",
            "static-lint",
            "static-observability-fixtures",
            "static-observability-lint",
            "static-public-diff",
            "static-source",
            "static-types",
            "static-web",
            "test",
            "test-api",
            "test-image",
            "test-integration",
            "test-web",
            "typecheck",
            "verify-api-images",
            "images",
        }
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
            "Makefile",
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
                *WEBSITE_SUITES,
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
            "make static-source",
            [
                workflow_program(step.get("run", ""))
                for step in source_job["steps"]
            ],
        )
        for name, suite in WEBSITE_SUITES.items():
            with self.subTest(job=name):
                self.assert_website_job(name, suite, jobs[name])
        aggregate = jobs["private-website"]
        self.assertCountEqual(
            [*WEBSITE_SUITES, "prepare-ci-image"], aggregate["needs"]
        )
        self.assertEqual(AGGREGATE_GUARD, aggregate["if"])
        for step in aggregate["steps"]:
            self.assertNotIn(
                "make test-web", workflow_program(step.get("run", ""))
            )
        # PyYAML's YAML 1.1 resolver can read the unquoted `on` as True.
        events = workflow.get("on", workflow.get(True))
        for options in events.values():
            self.assertNotIn("paths-ignore", options or {})

    def assert_website_job(self, name, suite, job):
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
            f"make test-web SUITE={suite}",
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
        for name in (*WEBSITE_SUITES, "private-website"):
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
                if "make test-web" in workflow_program(step.get("run", "")):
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


class WebsiteNpmCacheInvocationTests(unittest.TestCase):
    def run_npm_install(self, cache_path=None):
        source = (ROOT / "scripts/test-search-web.sh").read_text()
        start = source.index("node_base=$(")
        end = source.index("\nif (( run_common )); then", start)
        program = (
            'set -euo pipefail\nproject_dir="$1"\n'
            "build_fixture=1\nrun_common=1\n" + source[start:end]
        )
        with tempfile.TemporaryDirectory(prefix="depositar-npm-cache-") as raw:
            directory = Path(raw)
            fake_docker = directory / "docker"
            fake_docker.write_text(
                f"#!{sys.executable}\n"
                "import json,os,sys\n"
                "with open(os.environ['NPM_CACHE_TEST_LOG'],'a') as stream:\n"
                "    stream.write(json.dumps(sys.argv[1:])+'\\n')\n"
            )
            fake_docker.chmod(0o700)
            log = directory / "calls.jsonl"
            environment = dict(os.environ)
            environment.pop("CI_NPM_CACHE", None)
            environment.update(
                PATH=str(directory) + os.pathsep + environment.get("PATH", ""),
                XDG_CACHE_HOME=str(directory / "cache root"),
                NPM_CACHE_TEST_LOG=str(log),
            )
            if cache_path is not None:
                environment["CI_NPM_CACHE"] = cache_path
            result = subprocess.run(
                ["bash", "-c", program, "npm-cache-test", str(ROOT)],
                env=environment,
                capture_output=True,
                text=True,
                timeout=10,
            )
            calls = (
                [json.loads(line) for line in log.read_text().splitlines()]
                if log.exists()
                else []
            )
            return (
                result,
                calls,
                str(directory / "cache root/depositar-ai/npm"),
            )

    def test_actual_install_mounts_persistent_download_cache_and_still_uses_ci(
        self,
    ):
        result, calls, expected_cache = self.run_npm_install()
        self.assertEqual(0, result.returncode, result.stderr)
        inspect, install = calls
        node = dockerfile.base(
            "deploy/docker/web-nginx/Dockerfile", "node-base"
        )
        image = "mirror.gcr.io/library/" + node
        self.assertEqual(["image", "inspect", image], inspect)
        self.assertIn(image, install)
        self.assertIn(f"type=bind,src={expected_cache},dst=/tmp/npm", install)
        self.assertIn("npm_config_cache=/tmp/npm", install)
        self.assertIn(
            f"type=bind,src={ROOT}/scripts/ci/install-npm.sh,"
            "dst=/install-npm.sh,readonly",
            install,
        )
        self.assertEqual(WEB_NPM_INSTALL, install[-len(WEB_NPM_INSTALL) :])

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

    def test_invalid_cache_paths_fail_before_any_docker_call(self):
        for value in (
            "relative",
            "/tmp/cache,other",
            "/tmp/cache\nother",
            "/tmp/cache\rother",
        ):
            with self.subTest(value=value):
                result, calls, _ = self.run_npm_install(value)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual([], calls)

    def test_workflow_cache_override_reaches_the_actual_docker_mount(self):
        with tempfile.TemporaryDirectory(prefix="depositar-ci-npm-") as raw:
            cache = str(Path(raw) / "runner cache")
            result, calls, _ = self.run_npm_install(cache)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn(f"type=bind,src={cache},dst=/tmp/npm", calls[-1])
            self.assertTrue(Path(cache).is_dir())


class SearchCIStyleInvocationTests(unittest.TestCase):
    """Run the real lint-loop bytes using a fake Docker binary, never a
    daemon.
    """

    image_id = "sha256:" + "a" * 64

    def run_lint_loop(self, failure: str = ""):
        source = (ROOT / "scripts/test-search-api.sh").read_text(
            encoding="utf-8"
        )
        start = source.index("lint_roots=(")
        end = source.index("\ndone", start) + len("\ndone")
        # Only the standalone reviewed loop runs. The build/runtime/network
        # phases outside it are intentionally not simulated as acceptance.
        program = 'set -euo pipefail\nproject_dir="$1"\n' + source[start:end]
        with tempfile.TemporaryDirectory(
            prefix="depositar-lint-scope-"
        ) as raw:
            temporary = Path(raw)
            fake_docker = temporary / "docker"
            fixture = ROOT / "tests/ci/fixtures/lint_scope_docker.py"
            fake_docker.write_text(
                f"#!{sys.executable}\n" + fixture.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            fake_docker.chmod(0o700)
            log = temporary / "calls.jsonl"
            environment = dict(os.environ)
            environment.update(
                PATH=str(temporary) + os.pathsep + environment.get("PATH", ""),
                DEPOSITAR_LINT_TEST_LOG=str(log),
                DEPOSITAR_LINT_TEST_FAILURE=failure,
                test_image=self.image_id,
            )
            result = subprocess.run(
                ["bash", "-c", program, "lint-scope-test", str(ROOT)],
                cwd=temporary,
                env=environment,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            calls = (
                [
                    json.loads(line)
                    for line in log.read_text(encoding="utf-8").splitlines()
                ]
                if log.exists()
                else []
            )
            return result, calls

    def test_both_actual_ruff_commands_use_all_roots_without_writing_source(
        self,
    ) -> None:
        result, calls = self.run_lint_loop()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(2, len(calls))
        for action, arguments in zip(("check", "format"), calls):
            with self.subTest(action=action):
                index = arguments.index("ruff")
                self.assertEqual(self.image_id, arguments[index - 1])
                expected = [
                    "ruff",
                    action,
                    "--config",
                    "ruff.toml",
                    "--no-cache",
                ]
                if action == "format":
                    expected.append("--check")
                self.assertEqual(
                    expected + list(LINT_ROOTS), arguments[index:]
                )
                self.assertEqual("run", arguments[0])
                self.assertIn("--rm", arguments)
                self.assertEqual(
                    "none", arguments[arguments.index("--network") + 1]
                )
                self.assertEqual(
                    "/source", arguments[arguments.index("--workdir") + 1]
                )
                self.assertEqual(
                    f"{os.geteuid()}:{os.getegid()}",
                    arguments[arguments.index("--user") + 1],
                )
                self.assertEqual(
                    f"type=bind,src={ROOT},dst=/source,readonly",
                    arguments[arguments.index("--mount") + 1],
                )
                for forbidden in (
                    "--fix",
                    "--publish",
                    "--gpus",
                    "--privileged",
                ):
                    self.assertNotIn(forbidden, arguments)

    def test_lint_failure_stops_before_format_and_propagates(self) -> None:
        result, calls = self.run_lint_loop("check")
        self.assertEqual(23, result.returncode)
        self.assertEqual(1, len(calls))
        self.assertEqual("check", calls[0][calls[0].index("ruff") + 1])

    def test_format_failure_is_not_ignored(self) -> None:
        result, calls = self.run_lint_loop("format")
        self.assertEqual(23, result.returncode)
        self.assertEqual(2, len(calls))
        self.assertEqual("format", calls[1][calls[1].index("ruff") + 1])


# A safety net for a hung collection, not a speed check: pytest collection
# takes several seconds when parallel CI lanes share the CPUs.
COLLECT_TIMEOUT_S = 120


@cache
def collected_runtime_ids(selector):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "tests/integration",
            "-m",
            selector,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=COLLECT_TIMEOUT_S,
    )
    return [line for line in result.stdout.splitlines() if "::" in line]


class WebsiteBrowserPullInvocationTests(unittest.TestCase):
    """Exercise the shell lifecycle with fake clients and real child groups."""

    @pytest.mark.xdist_group("website-runtime-collection")
    def test_oss_groups_partition_runtime_cases_exactly_once(self):
        selected = {}
        for suite in (
            "all",
            "oss",
            "oss-policy",
            "oss-gateway",
            "oss-gateway-a",
            "oss-gateway-b",
        ):
            result, calls, running = self.run_website_gate("cold", suite=suite)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertFalse(running)
            selected[suite] = Counter(self.invoked_runtime_ids(calls))
        self.assertEqual(selected["all"], selected["oss"])
        self.assertEqual(
            selected["all"], selected["oss-policy"] + selected["oss-gateway"]
        )
        self.assertEqual(
            selected["oss-gateway"],
            selected["oss-gateway-a"] + selected["oss-gateway-b"],
        )
        self.assertTrue(all(count == 1 for count in selected["all"].values()))

    @pytest.mark.xdist_group("website-runtime-collection")
    def test_oss_policy_shards_partition_runtime_ids_and_common_checks(self):
        full, full_calls, _ = self.run_website_gate("cold", suite="oss-policy")
        self.assertEqual(0, full.returncode, full.stderr)
        selected = Counter()
        for shard in ("anubis", "native", "runtime"):
            with self.subTest(shard=shard):
                result, calls, running = self.run_website_gate(
                    "cold", suite="oss-policy-" + shard
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertFalse(running)
                ids = self.invoked_runtime_ids(calls)
                self.assertTrue(ids)
                selected.update(ids)
                self.assert_policy_shard_is_runtime_only(result, calls)
        self.assertEqual(
            Counter(self.invoked_runtime_ids(full_calls)), selected
        )

    def test_office_gateway_shards_share_fixture_assertions(self):
        from tests.integration.public_entry.test_anubis_identity import (
            NativePublicGatewaySwitchTests,
            NativePublicGatewayTests,
        )

        for helper in ("assert_private_turn", "counter_snapshot"):
            self.assertIs(
                getattr(NativePublicGatewayTests, helper),
                getattr(NativePublicGatewaySwitchTests, helper),
            )

    def invoked_runtime_ids(self, calls):
        selectors = [
            args[-1]
            for kind, args in calls
            if kind == "python" and args[-1].startswith("oss_")
        ]
        self.assertEqual(1, len(selectors))
        return collected_runtime_ids(selectors[0])

    def assert_policy_shard_is_runtime_only(self, result, calls):
        phases = re.findall(r"(?m)^CI_PHASE phase=([a-z-]+) ", result.stdout)
        self.assertEqual(
            ["public-entry-images", "public-entry-runtime"], phases
        )
        self.assertFalse(
            any(
                "web_contract" in args
                or "web_common" in args
                or "npm" in args
                or "/install-npm.sh" in args
                or "ruff" in args
                or (kind == "docker" and args[:2] == ["buildx", "bake"])
                for kind, args in calls
            )
        )

    def test_policy_common_runs_once_without_public_runtime(self):
        result, calls, running = self.run_website_gate(
            "cold", suite="oss-policy-common"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        self.assertEqual(
            [
                "contracts",
                "python-images",
                "python-unit",
                "python-style",
                "npm",
                "web-image",
                "intranet-entry-runtime",
            ],
            re.findall(r"(?m)^CI_PHASE phase=([a-z-]+) ", result.stdout),
        )
        self.assertEqual(
            [
                "api-tests",
                "conversation-api",
                "web",
                "web-nginx",
            ],
            [
                args[-1]
                for kind, args in calls
                if kind == "docker" and args[:2] == ["buildx", "bake"]
            ],
        )

    def test_gateway_shard_runtime_signals_preserve_the_exit_status(self):
        for suite in ("oss-gateway-a", "oss-gateway-b"):
            for mode, status in (("signal-term", 143), ("signal-int", 130)):
                with self.subTest(suite=suite, mode=mode):
                    result, calls, running = self.run_website_gate(
                        mode, suite=suite
                    )
                    self.assertEqual(status, result.returncode, result.stderr)
                    self.assertFalse(running)
                    self.assertIn(
                        "CI_PHASE phase=public-entry-runtime", result.stdout
                    )
                    self.assertRegex(
                        result.stdout, rf"CI_TOTAL seconds=\d+ exit={status}"
                    )
                    self.assertFalse(
                        any("background-pull" in args for _, args in calls)
                    )

    def run_website_gate(
        self, mode: str, *, suite=None, arguments=None, environment=None
    ):
        with tempfile.TemporaryDirectory(prefix="depositar-web-pull-") as raw:
            temporary = Path(raw)
            log = temporary / "calls.jsonl"
            for command, module in (
                ("docker", "website_ci_docker"),
                ("python3", "website_ci_python"),
            ):
                executable = temporary / command
                executable.write_text(
                    f"#!{sys.executable}\n"
                    "import os, runpy, sys\n"
                    "sys.path.insert(0, os.getcwd())\n"
                    f"runpy.run_module('tests.support.{module}', "
                    "run_name='__main__')\n",
                    encoding="utf-8",
                )
                executable.chmod(0o700)
            client_environment = dict(os.environ)
            client_environment.update(environment or {})
            if mode == "redis-client":
                config = temporary / "runner-docker"
                plugin = config / "cli-plugins/docker-compose"
                plugin.parent.mkdir(parents=True)
                plugin.write_text("fixture verified plugin")
                (config / "config.json").write_text("{}")
                client_environment["DOCKER_CONFIG"] = str(config)
            client_environment.update(
                PATH=str(temporary)
                + os.pathsep
                + client_environment.get("PATH", ""),
                CI_NPM_CACHE=str(temporary / "npm"),
                DEPOSITAR_WEB_CI_TEST_ROOT=str(temporary),
                DEPOSITAR_WEB_CI_TEST_MODE=mode,
                DEPOSITAR_WEB_CI_TEST_SUITE=suite or "all",
                DEPOSITAR_WEB_CI_TEST_TIMEOUT=str(WEB_MARKER_TIMEOUT),
                PYTHONDONTWRITEBYTECODE="1",
            )
            if arguments is None:
                arguments = [] if suite is None else ["--suite", suite]
            result = subprocess.run(
                ["bash", "scripts/test-search-web.sh", *arguments],
                cwd=ROOT,
                env=client_environment,
                capture_output=True,
                text=True,
                timeout=WEB_SCRIPT_TIMEOUT,
                check=False,
            )
            calls = (
                [json.loads(line) for line in log.read_text().splitlines()]
                if log.exists()
                else []
            )
            running = any(
                self.pull_process_running(marker)
                for marker in temporary.glob("*-pid")
            )
            return result, calls, running

    def pull_process_running(self, marker):
        process = Path("/proc") / marker.read_text() / "stat"
        deadline = time.monotonic() + 1
        while True:
            try:
                running = (
                    process.read_text().split(")", 1)[1].split()[0] != "Z"
                )
            except (FileNotFoundError, ProcessLookupError):
                return False
            if not running or time.monotonic() >= deadline:
                return running
            time.sleep(0.01)

    def test_timing_capability_changes_only_the_reporting_option(self):
        result, calls, running = self.run_website_gate(
            "cached", suite="oss-gateway"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        invocations = [
            args
            for kind, args in calls
            if kind == "python" and args[:2] == ["-m", "pytest"]
        ]
        self.assertEqual(2, len(invocations))
        for args in invocations:
            self.assertIn("--durations=25", args)
        self.assertEqual("web_contract", invocations[0][-1])
        self.assertEqual("oss_gateway_a or oss_gateway_b", invocations[1][-1])

    def test_website_builds_use_exact_mirror_contexts(self):
        result, calls, running = self.run_website_gate(
            "cached", suite="browser"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        builds = [
            args for kind, args in calls if args[:2] == ["buildx", "bake"]
        ]
        self.assertEqual(4, len(builds))
        for arguments in builds[:3]:
            with self.subTest(image=arguments[-1]):
                self.assertEqual(1, arguments.count("--set"))
                self.assertIn(
                    f"{arguments[-1]}.contexts.{PYTHON_CONTEXT}", arguments
                )
        self.assertEqual(
            ["nginx", "node"],
            sorted(
                arg.removeprefix("web-nginx.contexts.").split(":", 1)[0]
                for arg in builds[3]
                if "=docker-image://mirror.gcr.io/library/" in arg
            ),
        )

    def test_python_build_failures_keep_exit_phase_and_stop_downstream(self):
        targets = (
            "api-tests",
            "conversation-api",
            "web",
        )
        for suite in ("all", "browser"):
            for index, target in enumerate(targets):
                with self.subTest(suite=suite, target=target):
                    result, calls, running = self.run_website_gate(
                        "cached",
                        suite=suite,
                        environment={"DEPOSITAR_TEST_FAILED_BUILD": target},
                    )
                    self.assertEqual(29, result.returncode, result.stderr)
                    self.assertFalse(running)
                    self.assertIn(
                        "fixture Python build refused", result.stderr
                    )
                    builds = [
                        args
                        for _, args in calls
                        if args[:2] == ["buildx", "bake"]
                    ]
                    self.assertEqual(
                        list(targets[: index + 1]),
                        [args[-1] for args in builds],
                    )
                    self.assertEqual(["docker", builds[-1]], calls[-1])
                    phase = "python-images" if index < 2 else "web-image"
                    self.assertRegex(
                        result.stdout,
                        rf"CI_PHASE phase={phase} seconds=\d+ exit=29\n",
                    )
                    self.assertNotIn(
                        "OSS runtime checks passed.", result.stdout
                    )

    def test_cold_pull_overlaps_oss_but_finishes_before_the_browser(self):
        result, calls, running = self.run_website_gate("cold")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        completed = next(
            i for i, row in enumerate(calls) if row[0] == "pull-completed"
        )
        browser = next(
            i
            for i, row in enumerate(calls)
            if row[0] == "docker" and row[1][-2:] == ["npm", "test"]
        )
        self.assertLess(completed, browser)
        self.assertEqual(
            1, sum("background-pull" in args for _, args in calls)
        )
        phases = [
            line
            for line in result.stdout.splitlines()
            if line.startswith("CI_PHASE ")
        ]
        self.assertEqual(15, len(phases))
        for line in phases:
            self.assertRegex(
                line, r"^CI_PHASE phase=[a-z-]+ seconds=\d+ exit=0$"
            )
        result, _, running = self.run_website_gate("missing-marker")
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertFalse(running)
        self.assertIn("fixture did not write pull-pid", result.stderr)

    def test_cached_image_is_not_pulled_again(self):
        result, calls, running = self.run_website_gate("cached")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        self.assertFalse(any(row[1][:1] == ["pull"] for row in calls))
        self.assertRegex(
            result.stdout, r"CI_PHASE phase=browser-image seconds=\d+ exit=0\n"
        )
        result, calls, running = self.run_website_gate(
            "cached",
            environment={"DEPOSITAR_TEST_STALL_BROWSER_INSPECT": "1"},
        )
        self.assertEqual(124, result.returncode, result.stderr)
        self.assertFalse(running)
        self.assertEqual(
            "CI registry operation exceeded its time budget.\n", result.stderr
        )
        self.assertFalse(any(row[1][:1] == ["pull"] for row in calls))

    def test_oss_probe_pull_recovers_from_the_reported_registry_limit(self):
        result, calls, _ = self.run_website_gate(
            "registry-limit", suite="oss-gateway-a"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        pulls = [args for kind, args in calls if args[:1] == ["pull"]]
        self.assertEqual(2, len(pulls))
        self.assertEqual(pulls[0], pulls[1])
        self.assertIn("mirror.gcr.io/library/python@sha256:", pulls[0][1])
        self.assertIn("toomanyrequests: Rate exceeded", result.stderr)
        self.assertIn("Retrying in 5s", result.stderr)
        self.assertIn("phase=public-entry-runtime", result.stdout)

    def test_redis_retries_with_the_fixture_client_and_starts_without_pull(
        self,
    ):
        result, calls, running = self.run_website_gate(
            "redis-client", suite="browser"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        commands = [
            args
            for kind, args in calls
            if kind == "docker" and args[0] == "--host"
        ]
        inspect, first, retry, up, suite, write, restart, ready, read, down = (
            commands
        )
        self.assertEqual(inspect[4:6], ["image", "inspect"])
        self.assertEqual(first[4:], ["pull", inspect[-1]])
        self.assertEqual(
            inspect[-1],
            dockerfile.base("deploy/docker/redis/Dockerfile", "redis-base"),
        )
        self.assertEqual(first, retry)
        self.assertTrue(all(args[:4] == inspect[:4] for args in commands))
        self.assertIn("tests.website_backend.test_shared_sessions", suite)
        self.assertTrue(write[-2].endswith(".test_write_restart_checkpoint"))
        self.assertTrue(read[-2].endswith(".test_read_restart_checkpoint"))
        self.assertEqual(
            restart[-4:], ["restart", "--timeout", "10", "session-redis"]
        )
        self.assertEqual(up, ready)
        self.assertIn("--wait", ready)
        self.assertEqual(ready[ready.index("--pull") + 1], "never")
        self.assertEqual(down[-3:], ["down", "--timeout", "5"])
        self.assertIn("Rate exceeded", result.stderr)

    def test_shared_session_tests_have_private_scratch_on_read_only_root(self):
        result, calls, _ = self.run_website_gate("cached", suite="browser")
        self.assertEqual(result.returncode, 0, result.stderr)
        containers = [
            args
            for kind, args in calls
            if kind == "docker"
            and "DEPOSITAR_TEST_SESSION_REDIS_HOST=session-redis" in args
        ]
        self.assertEqual(len(containers), 3)
        for args in containers:
            self.assertIn("--read-only", args)
            self.assertIn("--tmpfs", args)
            self.assertRegex(args[args.index("--tmpfs") + 1], r"^/tmp:rw,")

    def test_failed_or_timed_out_pull_fails_before_browser_and_cleans_fixture(
        self,
    ):
        for mode, status in (
            ("pull-failure", 23),
            ("timeout", 124),
            ("stubborn-timeout", 124),
        ):
            with self.subTest(mode=mode):
                result, calls, running = self.run_website_gate(mode)
                self.assertEqual(status, result.returncode, result.stderr)
                self.assertFalse(running)
                if status == 124:
                    self.assertEqual(
                        result.stderr,
                        "CI registry operation exceeded its time budget.\n",
                    )
                if mode == "stubborn-timeout":
                    self.assertTrue(
                        any(kind == "pull-child" for kind, _ in calls)
                    )
                self.assertFalse(
                    any(row[1][-2:] == ["npm", "test"] for row in calls)
                )
                self.assertTrue(
                    any(row[1][:2] == ["rm", "--force"] for row in calls)
                )
                self.assertTrue(
                    any(row[1][:2] == ["network", "rm"] for row in calls)
                )
                self.assertRegex(
                    result.stdout,
                    rf"CI_PHASE phase=browser-image-wait "
                    rf"seconds=\d+ exit={status}\n",
                )

    def test_oss_failure_terminates_pull_and_preserves_exit_code(
        self,
    ):
        result, calls, running = self.run_website_gate("early-failure")
        self.assertEqual(19, result.returncode, result.stderr)
        self.assertFalse(
            running, "background Docker pull survived the EXIT trap"
        )
        self.assertFalse(any(row[1][-2:] == ["npm", "test"] for row in calls))
        self.assertRegex(
            result.stdout,
            r"CI_PHASE phase=public-entry-runtime seconds=\d+ exit=19\n",
        )
        self.assertRegex(result.stdout, r"CI_TOTAL seconds=\d+ exit=19\n")

    def test_interruption_terminates_the_pull_and_preserves_signal_exit(self):
        for mode, status in (("signal-term", 143), ("signal-int", 130)):
            with self.subTest(mode=mode):
                result, calls, running = self.run_website_gate(mode)
                self.assertEqual(status, result.returncode, result.stderr)
                self.assertFalse(
                    running, "background pull survived interruption"
                )
                self.assertFalse(
                    any(row[1][-2:] == ["npm", "test"] for row in calls)
                )
                self.assertRegex(
                    result.stdout, rf"CI_TOTAL seconds=\d+ exit={status}\n"
                )

    def test_default_and_explicit_all_execute_the_same_commands(self):
        def manifest(calls):
            return sorted(
                (
                    kind,
                    tuple(
                        re.sub(
                            r"depositar-(?:web-(?:ci-\d+|pull-[^/]+)"
                            r"|codex-sessions-ci(?:-\d+-[a-z0-9]{6}|\.[^/,]+))",
                            "depositar-web-fixture",
                            value,
                        )
                        for value in arguments
                    ),
                )
                for kind, arguments in calls
                if kind != "pull-completed"
            )

        default, original, running = self.run_website_gate("cold")
        explicit, selected, selected_running = self.run_website_gate(
            "cold", suite="all"
        )
        self.assertEqual(0, default.returncode, default.stderr)
        self.assertEqual(0, explicit.returncode, explicit.stderr)
        self.assertFalse(running or selected_running)
        self.assertEqual(manifest(original), manifest(selected))
        self.assertIn("CI_SUITE suite=all\n", default.stdout)
        self.assertIn("CI_SUITE suite=all\n", explicit.stdout)

    def test_split_suites_keep_the_common_checks_and_select_the_runtime_phases(
        self,
    ):
        common_phases = {
            "contracts",
            "python-images",
            "python-unit",
            "python-style",
            "npm",
            "web-image",
        }
        oss_phases = {
            "intranet-entry-runtime",
            "public-entry-images",
            "public-entry-runtime",
        }
        browser_phases = {
            "browser-image",
            "shared-sessions",
            "gateway-bootstrap",
            "browser-fixture",
            "browser-image-wait",
            "browser",
        }
        for suite in (
            "oss",
            "oss-policy",
            "oss-gateway",
            "oss-gateway-a",
            "oss-gateway-b",
            "browser",
        ):
            with self.subTest(suite=suite):
                result, calls, running = self.run_website_gate(
                    "cold", suite=suite
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertFalse(running)
                docker = [args for kind, args in calls if kind == "docker"]
                python = [args for kind, args in calls if kind == "python"]
                self.assertEqual(
                    1,
                    sum("web_contract" in args for args in python),
                )
                unit = next(
                    args
                    for args in docker
                    if "--ci-test-suite=web-common" in args
                )
                self.assertIn("pytest", unit)
                self.assertEqual(
                    ["-m", "web_common and not web_trace"], unit[-2:]
                )
                if suite == "browser":
                    fixture = next(
                        args
                        for args in docker
                        if "tests.support.web_fixture:website" in args
                    )
                    browser = next(
                        args for args in docker if args[-2:] == ["npm", "test"]
                    )
                    self.assertIn("WEB_TRACE_ROOT=/tmp/trace-fixture", fixture)
                    self.assertIn("DEPOSITAR_TEST_TRACE_RUNTIME=1", browser)
                self.assertEqual(4, sum("ruff" in args for args in docker))
                self.assertEqual(
                    1,
                    sum(
                        args[-len(WEB_NPM_INSTALL) :] == WEB_NPM_INSTALL
                        for args in docker
                    ),
                )
                npm_checks = [
                    args for args in docker if args[-3:-1] == ["npm", "run"]
                ]
                self.assertEqual(
                    ["format:check", "lint"],
                    [args[-1] for args in npm_checks],
                )
                for args in npm_checks:
                    self.assertEqual("none", args[args.index("--network") + 1])
                self.assertEqual(
                    {"conversation", "web"},
                    {
                        args[-1]
                        for args in docker
                        if args[0] == "run" and "-I" in args
                    },
                )
                builds = [
                    args[-1]
                    for args in docker
                    if args[:2] == ["buildx", "bake"]
                ]
                expected_builds = [
                    "api-tests",
                    "conversation-api",
                    "web",
                    "web-nginx",
                ]
                self.assertEqual(expected_builds, builds)
                self.assertEqual(
                    suite != "browser",
                    any(
                        item.startswith("oss_")
                        for args in python
                        for item in args
                    ),
                )
                self.assertEqual(
                    1 if suite in {"oss", "oss-policy"} else 0,
                    sum("web_intranet" in args for args in python),
                )
                self.assertEqual(
                    suite != "browser",
                    ["-B", "-m", "scripts.ci.web_images"] in python,
                )
                self.assertEqual(
                    suite == "browser",
                    any("web_bootstrap" in args for args in python),
                )
                self.assertEqual(
                    suite == "browser",
                    any(args[-2:] == ["npm", "test"] for args in docker),
                )
                self.assertEqual(
                    suite == "browser",
                    any(args[0] == "pull" for args in docker),
                )
                gateways = [
                    args
                    for args in docker
                    if args[:2] == ["run", "-d"]
                    and "depositar-search-web-nginx:ci" in args
                ]
                self.assertEqual(1 if suite == "browser" else 0, len(gateways))
                for gateway in gateways:
                    self.assertEqual(
                        "depositar-search-web-nginx:ci", gateway[-1]
                    )
                    self.assertNotIn("--entrypoint", gateway)
                self.assertFalse(
                    any(
                        "gateway-control" in item
                        for args in docker
                        for item in args
                    )
                )
                self.assertEqual(
                    suite == "browser",
                    any(args[:2] == ["network", "create"] for args in docker),
                )
                phases = re.findall(
                    r"(?m)^CI_PHASE phase=([a-z-]+) seconds=\d+ exit=0$",
                    result.stdout,
                )
                if suite == "browser":
                    expected = common_phases | browser_phases
                else:
                    expected = common_phases | oss_phases
                    if suite in {
                        "oss-gateway",
                        "oss-gateway-a",
                        "oss-gateway-b",
                    }:
                        expected -= {"intranet-entry-runtime"}
                self.assertEqual(expected, set(phases))
                self.assertEqual(len(expected), len(phases))
                if suite != "browser":
                    self.assertIn("runtime checks passed.", result.stdout)
                    self.assertNotIn("browser checks passed.", result.stdout)
                else:
                    self.assertIn(
                        "real HTTP browser checks passed.", result.stdout
                    )
                    self.assertNotIn(
                        "OSS runtime checks passed.", result.stdout
                    )

    def test_invalid_suite_arguments_fail_before_any_client_is_invoked(self):
        for arguments in (
            ["--suite"],
            ["browser"],
            ["--suite", "unknown"],
            ["--suite", "oss-gateway-c"],
            ["--suite", "oss-gateway-a", "extra"],
            ["--suite", "oss-gateway-b", "--shard", "a"],
            ["--unknown", "oss"],
            ["--suite", "browser", "extra"],
            ["--suite", ""],
        ):
            with self.subTest(arguments=arguments):
                result, calls, running = self.run_website_gate(
                    "cold", arguments=arguments
                )
                self.assertEqual(64, result.returncode)
                self.assertFalse(running)
                self.assertEqual([], calls)

    def test_all_suites_propagate_contract_and_style_failures_before_runtime(
        self,
    ):
        for suite in (
            "all",
            "oss",
            "oss-policy",
            "oss-policy-common",
            "oss-gateway",
            "oss-gateway-a",
            "oss-gateway-b",
            "browser",
        ):
            for mode, status, phase in (
                ("contract-failure", 17, "contracts"),
                ("style-failure", 26, "python-style"),
            ):
                with self.subTest(suite=suite, mode=mode):
                    result, calls, running = self.run_website_gate(
                        mode, suite=suite
                    )
                    self.assertEqual(status, result.returncode, result.stderr)
                    self.assertFalse(running)
                    self.assertFalse(
                        any(args[-2:] == ["npm", "test"] for _, args in calls)
                    )
                    self.assertFalse(
                        any(
                            item.startswith("oss_")
                            for _, args in calls
                            for item in args
                        )
                    )
                    self.assertRegex(
                        result.stdout,
                        rf"CI_PHASE phase={phase} seconds=\d+ exit={status}\n",
                    )

    def test_oss_group_failures_keep_the_runtime_exit_code(self):
        for suite in (
            "oss",
            "oss-policy",
            "oss-policy-anubis",
            "oss-policy-native",
            "oss-policy-runtime",
            "oss-gateway",
            "oss-gateway-a",
            "oss-gateway-b",
        ):
            with self.subTest(suite=suite):
                result, calls, running = self.run_website_gate(
                    "early-failure", suite=suite
                )
                self.assertEqual(19, result.returncode, result.stderr)
                self.assertFalse(running)
                self.assertFalse(
                    any("background-pull" in args for _, args in calls)
                )
                self.assertRegex(
                    result.stdout,
                    "CI_PHASE phase=public-entry-runtime "
                    "seconds=\\d+ exit=19\\n",
                )
                self.assertRegex(
                    result.stdout, r"CI_TOTAL seconds=\d+ exit=19\n"
                )

    def test_browser_only_pull_failures_propagate_and_clean_the_fixture(self):
        for mode, status in (
            ("pull-failure", 23),
            ("timeout", 124),
            ("stubborn-timeout", 124),
        ):
            with self.subTest(mode=mode):
                result, calls, running = self.run_website_gate(
                    mode, suite="browser"
                )
                self.assertEqual(status, result.returncode, result.stderr)
                self.assertFalse(running)
                self.assertFalse(
                    any(args[-2:] == ["npm", "test"] for _, args in calls)
                )
                self.assertTrue(
                    any(args[:2] == ["rm", "--force"] for _, args in calls)
                )
                self.assertTrue(
                    any(args[:2] == ["network", "rm"] for _, args in calls)
                )
                self.assertRegex(
                    result.stdout, rf"CI_TOTAL seconds=\d+ exit={status}\n"
                )

    def test_browser_bootstrap_failure_stops_pull_before_fixture(
        self,
    ):
        result, calls, running = self.run_website_gate(
            "early-failure", suite="browser"
        )
        self.assertEqual(19, result.returncode, result.stderr)
        self.assertFalse(
            running, "background pull survived the bootstrap failure"
        )
        self.assertFalse(
            any(args[:2] == ["network", "create"] for _, args in calls)
        )
        self.assertFalse(
            any(args[-2:] == ["npm", "test"] for _, args in calls)
        )
        self.assertRegex(
            result.stdout,
            r"CI_PHASE phase=gateway-bootstrap seconds=\d+ exit=19\n",
        )

    def test_browser_only_failed_browser_command_cleans_the_fixture(self):
        result, calls, running = self.run_website_gate(
            "browser-failure", suite="browser"
        )
        self.assertEqual(27, result.returncode, result.stderr)
        self.assertFalse(running)
        self.assertTrue(any(args[-2:] == ["npm", "test"] for _, args in calls))
        self.assertTrue(
            any(args[:2] == ["rm", "--force"] for _, args in calls)
        )
        self.assertTrue(
            any(args[:2] == ["network", "rm"] for _, args in calls)
        )
        self.assertRegex(
            result.stdout, r"CI_PHASE phase=browser seconds=\d+ exit=27\n"
        )

    def test_browser_only_signals_terminate_the_pull_and_keep_signal_exit(
        self,
    ):
        for mode, status in (("signal-term", 143), ("signal-int", 130)):
            with self.subTest(mode=mode):
                result, calls, running = self.run_website_gate(
                    mode, suite="browser"
                )
                self.assertEqual(status, result.returncode, result.stderr)
                self.assertFalse(
                    running, "background pull survived interruption"
                )
                self.assertFalse(
                    any(args[-2:] == ["npm", "test"] for _, args in calls)
                )
                self.assertRegex(
                    result.stdout, rf"CI_TOTAL seconds=\d+ exit={status}\n"
                )


class CorePhaseInvocationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="core-ci-targets-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for relative in (
            "Makefile",
            "scripts/ci/check-core-shell.sh",
            "scripts/ci/check-api-images.sh",
            "scripts/ci/test-integration.sh",
            "scripts/ci/run-pytest.sh",
            "scripts/ci/registry.py",
            "scripts/ci/runtime_imports.py",
            "scripts/ci/runtime-imports.sh",
            "scripts/ci/api_payload.py",
            "scripts/test-search-api.sh",
            "scripts/test-search-web.sh",
            "deploy/docker/api/Dockerfile",
            "deploy/docker/bake.json",
        ):
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT / relative).read_bytes())
        shell_source = (ROOT / "scripts/ci/check-core-shell.sh").read_text()
        shell_paths = shell_source.split("shell_files=(", 1)[1].split(")", 1)[
            0
        ]
        for relative in shlex.split(shell_paths):
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.write_bytes((ROOT / relative).read_bytes())
        self.binary = self.root / "bin"
        self.binary.mkdir()
        fixture = ROOT / "tests/ci/fixtures/core_phase_cli.py"
        # The fake tools use only the standard library. The registry fixture
        # execs the regular interpreter with coverage enabled.
        program = f"#!{sys.executable} -S\n" + fixture.read_text(
            encoding="utf-8"
        )
        for name in ("python3", "docker", "shellcheck"):
            target = self.binary / name
            target.write_text(program)
            target.chmod(0o700)
        self.trace = self.root / "trace.jsonl"
        self.outputs = self.root / "github-output"
        inherited = {
            key: value
            for key, value in os.environ.items()
            if key
            not in {
                "COVERAGE_FILE",
                "MAKEFLAGS",
                "MAKELEVEL",
                "MFLAGS",
                "SHELLCHECK_BINARY",
                "SUITE",
            }
        }
        self.environment = {
            **inherited,
            "PATH": str(self.binary) + os.pathsep + os.environ["PATH"],
            "CI_FAKE_TRACE": str(self.trace),
            "GITHUB_OUTPUT": str(self.outputs),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def invoke(self, *command, failure="", image_ids=""):
        self.trace.unlink(missing_ok=True)
        self.outputs.unlink(missing_ok=True)
        result = subprocess.run(
            command,
            cwd=self.root,
            env={
                **self.environment,
                "CI_FAKE_FAILURE": failure,
                "API_IMAGE_IDS": image_ids,
            },
            capture_output=True,
            text=True,
            timeout=15,
        )
        rows = (
            [json.loads(line) for line in self.trace.read_text().splitlines()]
            if self.trace.exists()
            else []
        )
        return result, rows

    def test_full_local_gate_equals_the_ordered_union_of_host_and_api(self):
        complete, all_rows = self.invoke("make", "ci", "SUITE=core")
        self.assertEqual(0, complete.returncode, complete.stderr)
        separate = []
        for target in ("test", "test-integration", "test-image"):
            result, calls = self.invoke("make", target)
            self.assertEqual(0, result.returncode, result.stderr)
            if target == "test":
                self.assertTrue(calls)
                self.assertTrue(all(row["tool"] == "python3" for row in calls))
            separate.extend(calls)
        api_calls = calls
        self.assertEqual(all_rows, separate)

        images, preparation = self.invoke("make", "-s", "verify-api-images")
        self.assertEqual(0, images.returncode, images.stderr)
        runtime, tests = images.stdout.split()
        self.assertEqual("sha256:" + "a" * 64, runtime)
        self.assertEqual("sha256:" + "b" * 64, tests)
        self.assertIn(
            f"check=build-image-ids runtime={runtime} tests={tests}",
            images.stderr,
        )
        self.assertIn(
            "check=context-inventory target=context-inventory", images.stderr
        )
        export, inventory = preparation[:2]
        self.assertEqual("docker", export["tool"])
        self.assertEqual(
            [
                "buildx",
                "bake",
                "-f",
                "deploy/docker/bake.json",
                "--allow",
                "fs.write=context",
                "--set",
                "api-context.output=type=local,dest=context",
                "api-context",
            ],
            export["argv"],
        )
        self.assertEqual("python3", inventory["tool"])
        self.assertIn("check_api_context", inventory["argv"][2])
        self.assertEqual("context/ctx", inventory["argv"][-1])

        hosted, hosted_preparation = self.invoke(
            "bash", "scripts/ci/check-api-images.sh"
        )
        self.assertEqual(0, hosted.returncode, hosted.stderr)
        self.assertEqual(preparation, hosted_preparation)
        self.assertEqual("", hosted.stdout)
        self.assertEqual(f"ids={runtime} {tests}\n", self.outputs.read_text())

        result, consumer = self.invoke(
            "make", "test-api", image_ids=images.stdout.strip()
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(api_calls, preparation + consumer)
        image_runs = [
            [arg for arg in row["argv"] if arg in (runtime, tests)]
            for row in api_calls
            if row["tool"] == "docker" and row["argv"][0] == "run"
        ]
        self.assertEqual(
            [[runtime]] * 3 + [[tests]] * 3 + [[runtime]] + [[tests]] * 2,
            image_runs,
        )
        for row in consumer:
            args = row["argv"]
            self.assertIn("--pull", args)
            self.assertIn("never", args)
            self.assertNotIn("depositar-search-api:ci", args)
            self.assertNotIn("depositar-search-conversation:ci", args)

    def test_api_search_uses_shared_pytest_selection(self):
        result, consumer = self.invoke(
            "make",
            "test-api",
            image_ids=f"sha256:{'a' * 64} sha256:{'b' * 64}",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        command = consumer[-1]["argv"][-3:]
        self.assertEqual(
            ["bash", "scripts/ci/run-pytest.sh", "--search-image"], command
        )
        result, calls = self.invoke(*command)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            [
                "-B",
                "-m",
                "pytest",
                "-v",
                "--durations=25",
                "--ci-test-suite=search-image",
                "tests/api",
                "tests/http",
                "tests/planning",
                "tests/reranker",
                "tests/transport",
                "tests/test_eligibility.py",
                "tests/test_scope.py",
                "tests/test_secrets.py",
                "tests/test_serialization.py",
                "tests/website_backend/test_public_projection.py",
                "tests/website_backend/test_website.py",
                "tests/website_backend/test_website_identity.py",
                "tests/website_backend/test_website_overview.py",
                "tests/website_backend/test_website_trace.py",
                "-m",
                "image and not (dedicated or api_checkout)",
            ],
            calls[0]["argv"],
        )

    def test_hosted_host_partition_preserves_the_local_module_inventory(self):
        for name in ("pyproject.toml", "conftest.py"):
            (self.root / name).write_bytes((ROOT / name).read_bytes())
        tests = self.root / "tests"
        tests.mkdir()
        module = tests / "test_new.py"
        node_path = "tests/test_new.py"
        for contents, paths, diagnostic in (
            ("", (), "No collected tests from tests/test_new.py"),
            (
                "def test_unmarked(): pass\n",
                (),
                "needs exactly one module tier",
            ),
            (
                "import pytest\n"
                "pytestmark = [pytest.mark.unit, pytest.mark.integration]\n"
                "def test_conflict(): pass\n",
                (),
                "needs exactly one module tier",
            ),
            (
                "import pytest\n"
                "pytestmark = pytest.mark.integration\n"
                "def test_covered(): pass\n"
                "@pytest.mark.dedicated\n"
                "def test_uncovered(): pass\n",
                (),
                "Uncovered test IDs: tests/test_new.py::test_uncovered",
            ),
            (
                "import pytest\n"
                "pytestmark = pytest.mark.integration\n"
                "def test_repeated(): pass\n",
                ("--keep-duplicates", node_path, node_path),
                "Duplicate test IDs: tests/test_new.py::test_repeated "
                "(integration/core)",
            ),
        ):
            with self.subTest(diagnostic=diagnostic):
                module.write_text(contents)
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "--collect-only",
                        "-q",
                        "--check-test-tiers",
                        *paths,
                    ],
                    cwd=self.root,
                    capture_output=True,
                    text=True,
                    timeout=COLLECT_TIMEOUT_S,
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn(diagnostic, result.stderr)

    def test_tier_guard_accepts_the_current_tree(self):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "--check-test-tiers",
                "-m",
                "host_contracts",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(0, result.returncode, result.stderr or result.stdout)

    def test_split_host_failures_keep_their_unittest_exit_status(self):
        for suite in ("core", "contracts", "runtime"):
            with self.subTest(suite=suite):
                result, _ = self.invoke(
                    "bash",
                    "scripts/ci/test-integration.sh",
                    suite,
                    failure="host",
                )
                self.assertEqual(17, result.returncode, result.stderr)

    def test_invalid_phase_arguments_reject_before_any_tool(self):
        for arguments in (("host",), ("",), ("all", "extra"), ("--phase",)):
            with self.subTest(arguments=arguments):
                result, rows = self.invoke(
                    "bash", "scripts/ci/test-integration.sh", *arguments
                )
                self.assertEqual(64, result.returncode)
                self.assertEqual([], rows)

    def test_host_failures_prevent_api_and_preserve_exact_exit_status(self):
        for failure, code in (
            ("host", 17),
            ("syntax", 18),
            ("config", 19),
            ("shellcheck", 22),
            ("compose", 23),
        ):
            with self.subTest(failure=failure):
                result, calls = self.invoke(
                    "make", "ci", "SUITE=core", failure=failure
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"Error {code}", result.stderr)
                self.assertFalse(
                    any(
                        row["argv"][:2] == ["buildx", "bake"]
                        and row["argv"][-1] != "api-context"
                        for row in calls
                    )
                )

    def test_api_failures_preserve_exit_and_never_report_success(self):
        verify = "scripts/ci/verify-api-images.sh"
        consumer = "scripts/test-search-api.sh"
        runtime = "sha256:" + "a" * 64
        tests = "sha256:" + "b" * 64
        for script, failure, code in (
            (verify, "api-build", 20),
            (consumer, "api-tests", 21),
            (verify, "api-payload", 24),
        ):
            with self.subTest(failure=failure):
                result, _ = self.invoke(
                    "bash",
                    script,
                    failure=failure,
                    image_ids=f"{runtime} {tests}",
                )
                self.assertEqual(code, result.returncode, result.stderr)
                if script == verify:
                    self.assertEqual("", result.stdout)

        for failure, code in (("context-export", 25), ("api-context", 26)):
            with self.subTest(failure=failure):
                result, calls = self.invoke(
                    "bash", "scripts/ci/check-api-images.sh", failure=failure
                )
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn(f"Error {code}", result.stderr)
                self.assertEqual("", result.stdout)
                self.assertFalse(self.outputs.exists())
                self.assertFalse(
                    any(
                        row["argv"][:2] == ["buildx", "bake"]
                        and row["argv"][-1] != "api-context"
                        for row in calls
                    )
                )

        for image_tag in (
            "depositar-search-conversation:ci",
            "depositar-search-api:ci",
        ):
            with self.subTest(image_tag=image_tag):
                result, _ = self.invoke(
                    "bash",
                    "scripts/ci/check-api-images.sh",
                    failure="image-id-" + image_tag,
                )
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn("Error 1", result.stderr)
                self.assertNotIn("check=build-image-ids", result.stderr)
                self.assertFalse(self.outputs.exists())

        for ids in (
            "",
            runtime,
            f"{runtime} mutable:ci",
            f"{runtime} {tests}\nx",
        ):
            result, calls = self.invoke("bash", consumer, image_ids=ids)
            self.assertEqual(64, result.returncode, result.stderr)
            self.assertEqual([], calls)

    def test_each_python_build_failure_stops_before_later_builds(self):
        targets = ("conversation-api", "api-tests")
        for index, target in enumerate(targets):
            with self.subTest(target=target):
                result, rows = self.invoke(
                    "bash",
                    "scripts/ci/verify-api-images.sh",
                    failure="build-" + target,
                )
                self.assertEqual(29, result.returncode, result.stderr)
                self.assertIn("fixture Python build refused", result.stderr)
                builds = [
                    row["argv"]
                    for row in rows
                    if row["argv"][:2] == ["buildx", "bake"]
                    and row["argv"][-1] != "api-context"
                ]
                self.assertEqual(
                    list(targets[: index + 1]),
                    [args[-1] for args in builds],
                )
                self.assertEqual("docker", rows[-1]["tool"])
                self.assertEqual(builds[-1], rows[-1]["argv"])


if __name__ == "__main__":
    unittest.main()
