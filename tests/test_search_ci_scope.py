from __future__ import annotations

from collections import Counter

import json
import importlib.util
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
LINT_ROOTS = ("search", "scripts", "tests", "deploy/docker")
PYTHON_BASE = (
    "python:3.13.18-slim-bookworm@sha256:"
    "f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"
)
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
        suite = (ROOT / "scripts/search-ci.sh").read_text(encoding="utf-8")
        for module in (
            "search.tests.test_readiness",
            "tests.unit.deployment.frontend.test_access",
            "tests.unit.deployment.frontend.test_wrapper",
            "tests.unit.catalog.test_transport",
            "tests.unit.catalog.test_query",
            "tests.unit.catalog.test_client_lease",
            "tests.unit.deployment.test_composition",
            "tests.unit.deployment.gpu.test_snapshot",
            "tests.unit.deployment.gpu.test_collect",
            "tests.unit.deployment.gpu.test_volumes",
            "tests.unit.deployment.test_edge_tls",
            "tests.unit.deployment.test_tls_expiry",
            "tests.unit.deployment.test_source_bundle",
            "tests.unit.deployment.images.test_build",
            "tests.unit.deployment.images.test_staging",
            "tests.unit.deployment.release.test_runtime",
            "tests.unit.deployment.gateway.test_runtime",
            "tests.unit.deployment.gateway.test_preparation",
            "tests.unit.deployment.release.test_host",
            "tests.unit.deployment.release.test_controller",
            "tests.unit.deployment.release.test_probe",
            "tests.unit.deployment.gateway.test_probe_script",
            "tests.unit.deployment.gateway.test_probe_runtime",
            "tests.unit.deployment.gateway.test_activation",
            "tests.unit.deployment.candidate.test_cli",
            "tests.unit.deployment.frontend.test_policy",
            "tests.unit.deployment.provider.test_contract",
            "tests.unit.deployment.provider.test_authority",
            "tests.unit.deployment.provider.test_adoption",
            "tests.unit.deployment.provider.test_runtime",
            "tests.unit.operations.test_state_binding",
            "tests.unit.operations.test_bounded_http",
            "tests.unit.operations.test_cli",
            "tests.unit.operations.metadata.test_source",
            "tests.unit.operations.documents.test_source",
            "tests.unit.operations.documents.test_cache",
            "tests.unit.operations.documents.test_derivation",
            "tests.unit.operations.documents.test_extractor",
            "tests.unit.operations.documents.test_controller",
            "tests.unit.operations.documents.test_batches",
            "tests.unit.operations.documents.test_sets",
            "tests.unit.operations.documents.test_enrichment",
            "tests.unit.operations.test_namespace",
            "tests.unit.jobs.test_queue",
            "tests.unit.jobs.test_cli",
            "tests.unit.jobs.test_pueue",
            "tests.unit.jobs.test_namespace",
            "tests.unit.jobs.test_sources",
            "tests.unit.jobs.test_profiles",
            "tests.unit.jobs.test_execution",
            "tests.unit.jobs.test_archive",
            "tests.unit.jobs.test_archive_sources",
            "tests.unit.jobs.test_archive_integration",
            "tests.integration.test_product_compose",
        ):
            with self.subTest(module=module):
                self.assertIn(module, suite)
        api_gate = (ROOT / "scripts/test-search-api.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("search.tests.test_readiness", api_gate)
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("product-up-private", makefile)
        self.assertIn("product-stage-catalog", makefile)
        self.assertIn("product-build-images", makefile)
        self.assertIn("product-prepare-query", makefile)
        self.assertIn("product-start-release", makefile)
        self.assertIn("product-prepare-gateway", makefile)
        self.assertIn("product-activate-gateway", makefile)
        self.assertNotRegex(
            makefile, r"(?m)^product-(?:install|update|rollback):"
        )

    def test_quality_and_native_components_remain_in_current_product_checks(
        self,
    ) -> None:
        suite = (ROOT / "scripts/search-ci.sh").read_text(encoding="utf-8")
        self.assertIn("search.tests.test_reranker_service", suite)
        style = (ROOT / "scripts/test-search-api.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("search.tests.test_pipeline", style)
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
            "tests/unit/new_area/test_new_feature.py",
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
        for phase in ("host", "api"):
            self.assertIn("scripts/search-ci.sh --phase " + phase, workflow)
        self.assertNotIn("research-components:", workflow)
        self.assertNotIn("calendar-research:", workflow)
        self.assertIn("bash scripts/test-search-web.sh", workflow)
        self.assertNotIn("run: make ci", workflow)

    def test_search_suite_has_no_legacy_service_dependency(self) -> None:
        script = (ROOT / "scripts/search-ci.sh").read_text(encoding="utf-8")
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
            "search.tests.test_catalog_bundle",
            "search.tests.test_retrieval_results",
            "search.tests.test_scope",
            "tests.unit.catalog.test_direct_writer",
            "tests.test_validate_catalog_compose",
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

        ci_script = (ROOT / "scripts/search-ci.sh").read_text(encoding="utf-8")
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
            for group in re.findall(
                r"^([a-z][a-z0-9 -]*):", makefile, flags=re.MULTILINE
            )
            for name in group.split()
        }
        required = {
            "help",
            "lint",
            "format",
            "search-ci",
            "test",
            "ci",
            "search-web-ci",
            "product-package",
            "product-activate-gateway",
            "product-up-private",
        }
        self.assertTrue(required <= targets)
        self.assertTrue(
            all(
                name in required or name.startswith("product-")
                for name in targets
            )
        )
        self.assertRegex(makefile, r"(?m)^test: search-ci$")
        self.assertRegex(makefile, r"(?m)^ci: search-ci$")
        self.assertIn(".DEFAULT_GOAL := help", makefile)

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        lowered = readme.casefold()
        for excluded in ("jupyterhub", "openwebui", "inference-gateway"):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, lowered)


class GitFixture:
    """A disposable local repository; no remote, Docker or network calls."""

    CANDIDATE = "tests/unit/deployment/test_product_module_boundaries.py"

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
        cls.scope = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.scope)

    def test_only_explicitly_unrelated_paths_skip_specialist_builds(self):
        cases = (
            (["README.md", "docs/guide/architecture.md"], set()),
            (
                ["web/src/App.tsx", "web/package-lock.json"],
                {"private-website"},
            ),
            (["scripts/test-search-web.sh"], {"private-website"}),
        )
        for paths, expected in cases:
            with self.subTest(paths=paths):
                self.assertEqual(expected, self.scope.required_jobs(paths))

    def test_shared_unknown_empty_and_malformed_paths_keep_all_gates(self):
        for paths in (
            [],
            ["search/catalog/query.py"],
            ["search/api/requirements.lock"],
            ["search/api/conversation/contract.py"],
            [".github/workflows/ci.yml"],
            ["scripts/ci/changed-scope.py"],
            ["tests/unit/new_dependency.py"],
            ["Makefile"],
            [".dockerignore"],
            ["unknown/new_dependency.py"],
            ["web/src/App.tsx", "unknown/new_dependency.py"],
            ["docs/../search/catalog/query.py"],
            ["docs/report\nmalformed.md"],
        ):
            with self.subTest(paths=paths):
                self.assertEqual(
                    self.scope.JOBS, self.scope.required_jobs(paths)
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
            (directory / "search").mkdir()
            (directory / "web/App.tsx").write_text("old frontend\n")
            (directory / "search/shared.py").write_text("shared dependency\n")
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
            (directory / "docs").mkdir()
            (directory / "search/shared.py").rename(
                directory / "docs/moved.md"
            )
            environment["CI_HEAD_SHA"] = commit()
            # Treating a rename as just its destination would miss removed
            # code.
            self.assertEqual(
                self.scope.JOBS,
                self.scope.changed_jobs(environment, cwd=directory),
            )
            (directory / "docs/moved.md").write_text(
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
        candidate = "tests/unit/deployment/test_product_module_boundaries.py"
        lint_only = {
            "tests/test_complexity.py",
            "tests/unit/deployment/test_python_lint_gate.py",
        }
        self.assertEqual({candidate, *lint_only}, self.scope.CORE_ONLY_TESTS)
        for path in lint_only:
            with self.subTest(path=path):
                self.assertEqual(
                    set(), self.scope.required_jobs([path], frozenset({path}))
                )
                self.assertEqual(
                    self.scope.JOBS, self.scope.required_jobs([path])
                )
        verified = frozenset({candidate})
        website = {"private-website"}
        for paths, edits, expected in (
            ([candidate], verified, set()),
            ([candidate, "docs/guide/development.md"], verified, set()),
            ([candidate, "web/src/App.tsx"], verified, website),
            ([candidate], frozenset(), self.scope.JOBS),
            (
                [candidate, "search/catalog/query.py"],
                verified,
                self.scope.JOBS,
            ),
            (
                [candidate, "scripts/ci/changed-scope.py"],
                verified,
                self.scope.JOBS,
            ),
        ):
            with self.subTest(paths=paths, edits=edits):
                self.assertEqual(
                    expected, self.scope.required_jobs(paths, edits)
                )
        # Verification names only the exact candidate; siblings, the shared
        # release host fixture and look-alikes are never exempt.
        for other in (
            "tests/unit/deployment/release/test_host.py",
            "tests/unit/deployment/gateway/test_activation.py",
            "tests/unit/deployment/test_product_module_boundaries.pyc",
            "tests/unit/deployment/test_product_module_boundaries.py/x",
            "tests/unit/deployment/test_other.py",
        ):
            with self.subTest(other=other):
                self.assertEqual(
                    self.scope.JOBS,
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
            (jobs, "pull_request", [("edit", candidate, "search/shared.py")]),
            (jobs, "push", [("edit", candidate)]),
            (jobs, "pull_request", []),
            (jobs, "pull_request", [("chmod", 0o755)]),
            (jobs, "pull_request", [("chmod", 0o644), ("edit", candidate)]),
            (set(), "pull_request", [("edit", candidate)]),
            (jobs, "pull_request", [("symlink",)]),
            (jobs, "pull_request", [("delete",), ("edit", candidate)]),
            (jobs, "pull_request", [("delete",)]),
            (jobs, "pull_request", [("edit", candidate)]),
            (jobs, "pull_request", [("move", candidate, "docs/moved.md")]),
            (jobs, "pull_request", [("move", "docs/moved.md", candidate)]),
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
        source = (ROOT / ".github/workflows/ci.yml").read_text()
        jobs = {
            match[1]: match[2]
            for match in re.finditer(
                r"(?m)^  ([a-z][a-z-]*):\n(.*?)(?=^  [a-z][a-z-]*:|\Z)",
                source.split("\njobs:\n", 1)[1],
                re.S,
            )
        }
        website_jobs = {
            "private-website-oss-policy-common",
            "private-website-oss-policy",
            "private-website-oss-policy-native",
            "private-website-oss-policy-runtime",
            "private-website-oss-gateway",
            "private-website-oss-gateway-b",
            "private-website-browser",
        }
        self.assertEqual(
            {
                "lint",
                "core-source",
                "core-host",
                "core-host-contracts",
                "core-api",
                "validate",
                *self.scope.JOBS,
                *website_jobs,
            },
            set(jobs),
        )
        self.assertIn(
            "needs: [lint, core-source, core-host, "
            "core-host-contracts, core-api]",
            jobs["validate"],
        )
        self.assertIn("if: always()", jobs["validate"])
        self.assertIn(
            "LINT_RESULT: ${{ needs.lint.result }}", jobs["validate"]
        )
        self.assertIn('test "$LINT_RESULT" = success', jobs["validate"])
        self.assertNotIn("needs:", jobs["core-source"])
        self.assertIn("scripts/ci/source-package.sh", jobs["core-source"])
        for name, phase in (
            ("core-host", "host-core"),
            ("core-host-contracts", "host-contracts"),
            ("core-api", "api"),
        ):
            job = jobs[name]
            self.assertIn("needs: [core-source]", job)
            self.assertIn("bash scripts/search-ci.sh --phase " + phase, job)
        self.assertIn(
            "run: |\n"
            "          bash scripts/search-ci.sh --phase host-contracts"
            "\n          bash scripts/search-ci.sh --phase host-runtime",
            jobs["core-host-contracts"],
        )
        for name in sorted(website_jobs):
            gate = "private-website"
            self.assertIn("runs-on: ubuntu-24.04", jobs[name])
            if name in {
                "private-website-oss-policy",
                "private-website-oss-policy-native",
                "private-website-oss-policy-runtime",
            }:
                self.assertIn(
                    "needs: [private-website-oss-policy-common]", jobs[name]
                )
            else:
                self.assertNotIn("needs:", jobs[name])
            depth = 0 if name == "private-website-browser" else 2
            self.assertIn(f"fetch-depth: {depth}", jobs[name])
            self.assertIn(f"scripts/ci/changed-scope.py {gate}", jobs[name])
            self.assertIn(
                "CI_BASE_SHA: ${{ github.event.pull_request.base.sha }}",
                jobs[name],
            )
            self.assertIn("CI_HEAD_SHA: ${{ github.sha }}", jobs[name])
            self.assertIn("if: steps.scope.outputs.run != 'false'", jobs[name])
            self.assertIn("Report unaffected gate", jobs[name])
        for suite in (
            "oss-policy-common",
            "oss-policy",
            "oss-policy-native",
            "oss-policy-runtime",
            "oss-gateway",
            "oss-gateway-b",
            "browser",
        ):
            job = jobs["private-website-" + suite]
            self.assertIn(
                "run: bash scripts/test-search-web.sh --suite "
                + {
                    "oss-policy": "oss-policy-anubis",
                    "oss-gateway": "oss-gateway-a",
                }.get(suite, suite),
                job,
            )
            self.assertIn("id: website", job)
            for field, value in (
                ("scope_run", "steps.scope.outputs.run"),
                ("gate_outcome", "steps.website.outcome"),
                ("source_sha", "steps.source.outputs.sha"),
                ("source_tree", "steps.source.outputs.tree"),
            ):
                self.assertIn(field + ": ${{ " + value + " }}", job)
        aggregate = jobs["private-website"]
        needs = aggregate.split("needs:\n", 1)[1].split("    if:", 1)[0]
        self.assertCountEqual(
            website_jobs, re.findall(r"(?m)^      - (.+)$", needs)
        )
        self.assertIn("if: always()", aggregate)
        self.assertNotIn("run: bash scripts/test-search-web.sh", aggregate)
        self.assertNotIn("paths-ignore:", source)

    def test_cache_is_downloads_only_bounded_and_not_a_test_skip(self):
        source = (ROOT / ".github/workflows/ci.yml").read_text()
        jobs = dict(
            re.findall(
                r"(?m)^  ([a-z][a-z-]*):\n(.*?)(?=^  [a-z][a-z-]*:|\Z)",
                source.split("\njobs:\n", 1)[1],
                re.S,
            )
        )
        for name in (
            "private-website-oss-policy-common",
            "private-website-oss-gateway",
            "private-website-oss-gateway-b",
            "private-website-browser",
        ):
            job = jobs[name]
            for action in ("restore", "save"):
                self.assertIn(
                    f"actions/cache/{action}@"
                    f"55cc8345863c7cc4c66a329aec7e433d2d1c52a9 # v6.1.0",
                    job,
                )
            self.assertEqual(
                2, job.count("path: ${{ runner.temp }}/depositar-npm/_cacache")
            )
            self.assertIn("hashFiles('web/package-lock.json')", job)
            self.assertIn("runner.arch", job)
            self.assertEqual(2, job.count("timeout-minutes: 2\n"))
            self.assertEqual(2, job.count("continue-on-error: true"))
            self.assertIn("SEGMENT_DOWNLOAD_TIMEOUT_MINS: 1", job)
            self.assertIn(
                "github.event.pull_request.head.repo.full_name == "
                "github.repository",
                job,
            )
            self.assertIn(
                "success() && steps.scope.outputs.run != 'false'", job
            )
        self.assertNotIn(
            "continue-on-error", jobs["private-website-oss-policy-runtime"]
        )
        self.assertNotIn("path: web/node_modules", source)
        self.assertNotRegex(
            source, r"if:.*cache-hit.*\n.*run: bash scripts/test-search-web"
        )


class WebsiteNpmCacheInvocationTests(unittest.TestCase):
    def run_npm_install(self, cache_path=None):
        source = (ROOT / "scripts/test-search-web.sh").read_text()
        start = source.index("npm_cache_dir=")
        end = source.index("\n  docker run --rm --network none", start)
        program = (
            'set -euo pipefail\nproject_dir="$1"\nnode_image=fixture-node\n'
            + source[start:end]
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
        self.assertEqual(["image", "inspect", "fixture-node"], inspect)
        self.assertIn(f"type=bind,src={expected_cache},dst=/tmp/npm", install)
        self.assertIn("npm_config_cache=/tmp/npm", install)
        self.assertEqual(
            [
                "npm",
                "ci",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--prefer-offline",
            ],
            install[-6:],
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
            fake_docker.write_text(
                f"#!{sys.executable}\n"
                "import json, os, sys\n"
                "arguments = sys.argv[1:]\n"
                "with open(os.environ['DEPOSITAR_LINT_TEST_LOG'], "
                "'a') as log:\n"
                "    log.write(json.dumps(arguments) + '\\n')\n"
                "failure = os.environ.get('DEPOSITAR_LINT_TEST_FAILURE', '')\n"
                "if 'ruff' in arguments and failure in {'check', 'format'}:\n"
                "    if arguments[arguments.index('ruff') + 1] == failure:\n"
                "        sys.exit(23)\n",
                encoding="utf-8",
            )
            fake_docker.chmod(0o700)
            log = temporary / "calls.jsonl"
            environment = dict(os.environ)
            environment.update(
                PATH=str(temporary) + os.pathsep + environment.get("PATH", ""),
                DEPOSITAR_LINT_TEST_LOG=str(log),
                DEPOSITAR_LINT_TEST_FAILURE=failure,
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
                expected = ["ruff", action, "--no-cache"]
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


class WebsiteBrowserPullInvocationTests(unittest.TestCase):
    """Exercise the shell lifecycle with fake clients and real child groups."""

    def runtime_ids(self, names):
        pending = [unittest.defaultTestLoader.loadTestsFromNames(names)]
        result = []
        while pending:
            case = pending.pop()
            if isinstance(case, unittest.TestSuite):
                pending.extend(case)
            else:
                result.append(case.id())
        return result

    def test_oss_groups_partition_runtime_cases_exactly_once(self):
        expected = {
            "public_entry.test_identity_adapter.IdentityAdapterRuntimeTests."
            "test_real_lua_identity_and_bounded_quota_response",
            "public_entry.test_challenge_edge.ChallengeEdgeRuntimeTests."
            "test_guest_identity_needs_a_verified_pass_and_a_trusted_network",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_body_size_limit_is_applied_at_the_edge",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_client_request_id_is_replaced_before_proxying",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_container_refuses_config_changed_after_verification",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_each_source_has_its_own_slots_before_http",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_header_size_preserves_room_for_both_cookies",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_invalid_upstream_request_ids_use_local_id",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_long_search_completes_while_other_source_remains_usable",
            "public_entry.test_first_hop_budget.NativeFirstHopBudgetTests."
            "test_response_and_log_use_upstream_request_id_when_present",
            "public_entry.test_anubis_identity.RealAnubisIdentityTests."
            "test_adaptive_tiers_and_pass_continuity",
            "public_entry.test_anubis_identity.RealAnubisIdentityTests."
            "test_global_rate_saturation_does_not_block_visitors",
            "public_entry.test_anubis_identity.RealAnubisIdentityTests."
            "test_anubis_version_switch_keeps_pass_and_renews_challenge",
            "public_entry.test_anubis_identity.RealAnubisIdentityTests."
            "test_real_pass_cookie_and_guest_binding",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_office_https_response_policy_and_cache",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_office_https_local_anubis_upstream_failure",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_office_https_local_denial_and_rate_limit",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_office_https_maintenance_still_applies_http_rate_limit",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_incomplete_office_transfers_release_the_source_budget",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_office_https_local_origin_upstream_failure",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_office_planned_maintenance_keeps_healthy_origin_closed",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_origin_published_port_reaches_apisix",
            "public_entry.test_anubis_identity.NativePublicGatewayTests."
            "test_origin_requires_source_and_approved_certificate",
            "public_entry.test_anubis_identity.NativePublicGatewaySwitchTests."
            "test_public_route_and_counters_follow_switch_and_rollback",
            "public_entry.test_anubis_identity.NativePublicKeepaliveTests."
            "test_mtls_upstream_pool_expires_before_five_second_boundary",
            "public_entry.test_anubis_identity.NativePublicKeepaliveTests."
            "test_only_edge_is_on_ingress_and_publishes_loopback",
            "public_entry.test_anubis_identity.NativePublicKeepaliveTests."
            "test_published_information_routes_serve_the_app_shell",
            "public_entry.test_anubis_identity.NativePublicKeepaliveTests."
            "test_published_loopback_serves_readiness_and_large_assets",
            "public_entry.test_anubis_identity.NativePublicTraceTests."
            "test_both_listeners_capture_consented_turns",
            "public_entry.test_anubis_identity.OfficeAbuseTests."
            "test_classifies_anubis_proof_responses",
            "public_entry.test_anubis_identity.OfficeAbuseTests."
            "test_classifies_apisix_rejections",
            "public_entry.test_anubis_identity.OfficeAbuseTests."
            "test_joins_edge_events_and_real_application_records",
            "public_entry.test_anubis_identity.OfficeRollbackAuditTests."
            "test_can_follow_browser_id_after_bff_rollback",
            "public_entry.test_anubis_identity.SSHReverseOfficeEdgeTests."
            "test_forwarded_mtls_reaches_apisix_and_fails_closed",
            "public_entry.test_anubis_identity.SSHReverseOfficeEdgeTests."
            "test_loopback_still_requires_the_enrolled_client_leaf",
            "public_entry.test_anubis_identity.SSHReverseOfficeEdgeTests."
            "test_reverse_origin_shares_total_budget_without_peer_throttle",
            "public_entry.test_quota_refund.QuotaRefundRuntimeTests."
            "test_real_lua_releases_only_proven_busy_reservations",
            "public_entry.test_quota_refund.QuotaRefundRuntimeTests."
            "test_real_redis_release_never_creates_or_underflows_counters",
            "public_entry.test_antibot_runtime.AntibotRuntimeTests."
            "test_real_challenge_gate_keeps_json_and_post_boundaries_across_restart",
            "public_entry.test_antibot_gateway.AntibotGatewayTests."
            "test_guest_challenges_preserve_durable_quotas",
            "public_entry.test_antibot_gateway.AntibotGatewayTests."
            "test_shared_nat_keeps_paced_visitors_working",
            "public_entry.test_antibot_gateway.AntibotSessionManagementTests."
            "test_session_management_keeps_identity_and_quota_boundaries",
            "public_entry.test_storage_failures.PublicEntryStorageFailureTests."
            "test_anubis_challenges_do_not_depend_on_file_writes",
            "public_entry.test_storage_failures.PublicEntryStorageFailureTests."
            "test_redis_aof_append_failure_never_reaches_the_backend",
            "public_entry.test_storage_failures.PublicEntryStorageFailureTests."
            "test_redis_automatically_rewrites_quota_aof",
            "public_entry.test_storage_failures.PublicEntryStorageFailureTests."
            "test_redis_maxmemory_refusal_never_reaches_the_backend",
            "public_entry.test_runtime.PublicEntryConcurrencyTests."
            "test_guest_bursts_keep_individual_network_and_session_caps",
            "public_entry.test_runtime.PublicEntryGuestAccessTests."
            "test_guest_identity_network_limits_and_durable_quotas",
            "public_entry.test_runtime.PublicEntryNetworkConcurrencyTests."
            "test_parallel_guests_share_a_source_network_budget",
            "public_entry.test_runtime.PublicEntryRuntimeTests."
            "test_guest_quotas_restart_and_fail_closed",
            "public_entry.test_runtime.PublicEntrySessionManagementTests."
            "test_session_management_keeps_identity_and_quota_boundaries",
            "public_entry.test_runtime.PublicEntryTracePolicyTests."
            "test_public_gateway_without_persistent_capture_keeps_search",
            "public_entry.test_identity_gateway.IdentityGatewayTests."
            "test_tampered_guest_cookie_and_fresh_challenge_keep_session_ownership",
            "public_entry.test_identity_gateway.GuestSessionManagementTests."
            "test_session_management_keeps_identity_and_quota_boundaries",
            "public_entry.test_updates.PublicEntryUpdatesRuntimeTests."
            "test_pair_update_manual_rollback_and_failed_frontend_preserve_quotas",
            "public_entry.test_updates.PublicEntryModeRuntimeTests."
            "test_switch_modes_preserves_inflight_requests_and_rollback_state",
            "test_gpu_local_volume.LocalVolumeMetadataRuntimeTests."
            "test_real_local_volume_metadata_and_container_shape_without_gpu_probe",
        }
        expected = {"tests.integration." + suffix for suffix in expected}
        selected = {}
        for suite in (
            "all",
            "oss",
            "oss-policy",
            "oss-gateway",
            "oss-gateway-a",
            "oss-gateway-b",
        ):
            with self.subTest(suite=suite):
                result, calls, running = self.run_website_gate(
                    "cold", suite=suite
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertFalse(running)
                invocation = [
                    args
                    for kind, args in calls
                    if kind == "python"
                    and any(
                        item.startswith("tests.integration.public_entry.")
                        for item in args
                    )
                ]
                self.assertEqual(1, len(invocation))
                names = invocation[0][2:-1]
                if names[:2] == ["--durations", "25"]:
                    names = names[2:]
                selected[suite] = self.runtime_ids(names)
                self.assertEqual(
                    len(selected[suite]), len(set(selected[suite]))
                )
        policy_modules = {
            "tests.integration.public_entry.test_identity_adapter",
            "tests.integration.public_entry.test_challenge_edge",
            "tests.integration.public_entry.test_first_hop_budget",
            "tests.integration.public_entry.test_anubis_identity",
            "tests.integration.public_entry.test_quota_refund",
            "tests.integration.public_entry.test_antibot_runtime",
            "tests.integration.public_entry.test_runtime",
            "tests.integration.test_gpu_local_volume",
        }
        policy = {
            name
            for name in expected
            if name.rsplit(".", 2)[0] in policy_modules
        }
        self.assertEqual(expected, set(selected["all"]))
        self.assertEqual(expected, set(selected["oss"]))
        self.assertEqual(policy, set(selected["oss-policy"]))
        self.assertEqual(expected - policy, set(selected["oss-gateway"]))
        self.assertEqual(11, len(selected["oss-gateway"]))
        self.assertFalse(
            set(selected["oss-policy"]) & set(selected["oss-gateway"])
        )
        self.assertEqual(
            expected,
            set(selected["oss-policy"]) | set(selected["oss-gateway"]),
        )
        self.assertEqual(7, len(selected["oss-gateway-a"]))
        self.assertEqual(4, len(selected["oss-gateway-b"]))
        self.assertEqual(
            Counter(selected["oss-gateway"]),
            Counter(selected["oss-gateway-a"])
            + Counter(selected["oss-gateway-b"]),
        )
        self.assertFalse(
            set(selected["oss-gateway-a"]) & set(selected["oss-gateway-b"])
        )
        self.assertEqual(
            {
                name
                for name in expected
                if ".test_antibot_gateway." in name
                or ".test_storage_failures." in name
            },
            set(selected["oss-gateway-a"]),
        )

    def test_oss_policy_shards_partition_runtime_ids_and_common_checks(self):
        expected_sizes = {"anubis": 25, "native": 9, "runtime": 12}
        full, full_calls, _ = self.run_website_gate("cold", suite="oss-policy")
        self.assertEqual(0, full.returncode, full.stderr)
        selected = Counter()
        for shard, size in expected_sizes.items():
            with self.subTest(shard=shard):
                result, calls, running = self.run_website_gate(
                    "cold", suite="oss-policy-" + shard
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertFalse(running)
                ids = self.invoked_runtime_ids(calls)
                self.assertEqual(size, len(ids))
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
        names = [
            [name for name in args if name.startswith("tests.integration.")]
            for kind, args in calls
            if kind == "python"
            and any(
                name.startswith("tests.integration.public_entry.")
                for name in args
            )
        ]
        self.assertEqual(1, len(names))
        return self.runtime_ids(names[0])

    def assert_policy_shard_is_runtime_only(self, result, calls):
        phases = re.findall(r"(?m)^CI_PHASE phase=([a-z-]+) ", result.stdout)
        self.assertEqual(
            ["public-entry-images", "public-entry-runtime"], phases
        )
        self.assertFalse(
            any(
                "tests.test_search_web_deploy" in args
                or "search.tests.test_conversation" in args
                or "npm" in args
                or "ruff" in args
                or (kind == "docker" and args[0] == "build")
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
                "depositar-search-api:ci",
                "depositar-search-conversation:ci",
                "depositar-search-web:ci",
                "depositar-search-web-nginx:ci",
            ],
            [
                args[args.index("-t") + 1]
                for kind, args in calls
                if kind == "docker" and args[0] == "build"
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
            common = (
                f"#!{sys.executable}\n"
                "import json, os, pathlib, signal, sys, time\n"
                "root = pathlib.Path(os.environ['DEPOSITAR_WEB_CI_TE"
                "ST_ROOT'])\n"
                "mode = os.environ['DEPOSITAR_WEB_CI_TEST_MODE']\n"
                "suite = os.environ['DEPOSITAR_WEB_CI_TEST_SUITE']\n"
                "arguments = sys.argv[1:]\n"
                "def record(kind):\n"
                "    with (root / 'calls.jsonl').open('a') as stream:\n"
                "        stream.write(json.dumps([kind, arguments]) + '\\n')\n"
            )
            fake_docker = temporary / "docker"
            fake_docker.write_text(
                common + "record('docker')\n"
                "probe = 'mirror.gcr.io/library/python@'\n"
                "if arguments[:1] == ['build'] and "
                "os.environ.get('DEPOSITAR_TEST_FAILED_BUILD') == "
                "arguments[arguments.index('-t') + 1]:\n"
                "    print('fixture Python build refused', file=sys.stderr)\n"
                "    sys.exit(29)\n"
                "if mode == 'style-failure' and 'ruff' in arguments "
                "and 'check' in arguments:\n"
                "    sys.exit(26)\n"
                "if mode == 'browser-failure' and arguments[-2:] == "
                "['npm', 'test']:\n"
                "    sys.exit(27)\n"
                "if mode == 'redis-client' and arguments[0] == '--host':\n"
                "    command = arguments[4:]\n"
                "    old = '8.4.2-alpine' in command[-1]\n"
                "    cached = root / ('redis-old' if old else 'redis-new')\n"
                "    if command[:2] == ['image', 'inspect']:\n"
                "        if not cached.exists(): sys.exit(1)\n"
                "        print(json.dumps({'Id': 'fixture-image'}))\n"
                "    if command[0] == 'pull':\n"
                "        failed = root / 'redis-first-attempt'\n"
                "        if not failed.exists():\n"
                "            failed.touch()\n"
                "            sys.exit('toomanyrequests: Rate exceeded')\n"
                "        cached.touch()\n"
                "    if command == ['info', '--format', '{{json .ID}}']:\n"
                "        print(json.dumps('fixture-daemon'))\n"
                "    if command[0] == 'compose':\n"
                "        assert cached.exists()\n"
                "        assert command[command.index('--pull') + 1] "
                "== 'never'\n"
                "    sys.exit(0)\n"
                "if mode == 'redis-client' and 'redis:' in arguments[-1] "
                "and arguments[0] in {'image', 'pull'}:\n"
                "    sys.exit('current context refused Redis')\n"
                "if arguments[:2] == ['image', 'inspect']:\n"
                "    if 'playwright' in arguments[-1]:\n"
                "        sys.exit(0 if mode in {'cached', 'redis-client'} "
                "else 1)\n"
                "    if mode == 'registry-limit' and "
                "arguments[-1].startswith(probe): sys.exit(1)\n"
                "    print('sha256:' + 'a' * 64)\n"
                "if (arguments[:1] == ['pull'] "
                "and arguments[-1].startswith(probe)):\n"
                "    attempt = root / 'probe-pull-attempt'\n"
                "    if not attempt.exists():\n"
                "        attempt.touch()\n"
                "        sys.exit('toomanyrequests: Rate exceeded')\n"
                "    sys.exit(0)\n"
                "if arguments[:1] == ['pull']:\n"
                "    if mode in {'early-failure', 'signal-term', "
                "'signal-int', 'stubborn-timeout'}:\n"
                "        signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "    if mode == 'stubborn-timeout':\n"
                "        child = os.fork()\n"
                "        if not child:\n"
                "            time.sleep(10)\n"
                "            os._exit(0)\n"
                "        (root / 'child-pid').write_text(str(child))\n"
                "        record('pull-child')\n"
                # Publish readiness only after signal setup and the full PID
                # write.
                "    ready = root / 'pull-pid.tmp'\n"
                "    ready.write_text(str(os.getpid()))\n"
                "    ready.replace(root / 'pull-pid')\n"
                "    if mode in {'early-failure', 'signal-term', "
                "'signal-int'}:\n"
                "        time.sleep(10)\n"
                "    deadline = time.monotonic() + 3\n"
                "    while not (root / 'work-started').exists():\n"
                "        if time.monotonic() > deadline: sys.exit(24)\n"
                "        time.sleep(0.005)\n"
                "    if mode in {'timeout', 'stubborn-timeout'}:\n"
                "        time.sleep(10)\n"
                "    if mode == 'pull-failure':\n"
                "        sys.exit(23)\n"
                "    record('pull-completed')\n",
                encoding="utf-8",
            )
            fake_python = temporary / "python3"
            fake_python.write_text(
                common + "record('python')\n"
                "if arguments[:3] == ['-B', 'scripts/ci/registry.py', "
                "'background-pull'] and mode in {'timeout', "
                "'stubborn-timeout'}:\n"
                "    sys.path.insert(0, os.getcwd())\n"
                "    from scripts.ci import registry\n"
                "    assert registry.PULL_TIMEOUT == 180\n"
                "    registry.PULL_TIMEOUT = 0.8\n"
                "    sys.exit(registry._background_pull(arguments[3:]))\n"
                "if arguments[:2] == ['-B', 'scripts/ci/registry.py']:\n"
                "    os.execv(sys.executable, [sys.executable, *arguments])\n"
                "if arguments == ['-B', '-']:\n"
                "    program = sys.stdin.read()\n"
                "    assert 'import pull_images' in program\n"
                "    sys.path.insert(0, os.getcwd())\n"
                "    from scripts.ci import registry\n"
                "    registry._Budget.sleep = lambda budget, delay: None\n"
                "    exec(program)\n"
                "    sys.exit(0)\n"
                "if arguments[:2] == ['-B', '-'] and mode == 'redis-client':\n"
                "    if arguments[-1] in {'upgrade', 'downgrade'}:\n"
                "        record('session-transition')\n"
                "        sys.exit(0)\n"
                "    sys.path.insert(0, os.getcwd())\n"
                "    from scripts.ci import registry\n"
                "    from search.operations.deployment import "
                "runtime_docker, session_store\n"
                "    from tests.unit.deployment.network_fixtures "
                "import NetworkCommands\n"
                "    from unittest.mock import Mock\n"
                "    class FixtureDocker(runtime_docker.Docker):\n"
                "        def __init__(self, client, runner):\n"
                "            super().__init__(client, runner)\n"
                "            self.pool = NetworkCommands()\n"
                "            self.environment.update({key: os.environ[key] "
                "for key in os.environ if key == 'PATH' or "
                "key.startswith('DEPOSITAR_WEB_CI_TEST_')})\n"
                "        def call(self, args, **options):\n"
                "            output = self.pool.call(args)\n"
                "            if output is not None:\n"
                "                return output.encode()\n"
                "            return super().call(args, **options)\n"
                "    runtime_docker.Docker = FixtureDocker\n"
                "    runtime_docker.project_inventory = Mock(return_value="
                "([], set()))\n"
                "    session_store._observe = Mock(return_value=("
                "[{'Id': 'fixture-container'}], {'Id': 'fixture-network'}))\n"
                "    session_store._verify = Mock()\n"
                "    session_store._verified_restart = Mock()\n"
                "    session_store._restart_verified = Mock()\n"
                "    registry._Budget.sleep = lambda budget, delay: None\n"
                "    sys.argv = arguments[1:]\n"
                "    exec(sys.stdin.read())\n"
                "    sys.exit(0)\n"
                "if arguments[:1] == ['-c'] and 'supported = sys."
                "version_info' in arguments[1]:\n"
                "    sys.exit(0 if os.environ."
                "get('DEPOSITAR_TEST_DURATION_SUPPORT') == '1' else "
                "1)\n"
                "if mode == 'contract-failure' and 'tests."
                "test_search_web_deploy' in arguments:\n"
                "    sys.exit(17)\n"
                "is_oss = any(item.startswith('tests.integration."
                "public_entry.') for item in arguments)\n"
                "is_bootstrap = 'tests.unit.deployment.gateway."
                "test_activation.NativeBootstrapTests' in arguments\n"
                "if is_oss or (suite == 'browser' and is_bootstrap):\n"
                "    (root / 'work-started').touch()\n"
                "    if suite in {'all', 'browser'} and mode not in "
                "{'cached', 'redis-client'}:\n"
                "        deadline = time.monotonic() + 3\n"
                "        while not (root / 'pull-pid').exists():\n"
                "            if time.monotonic() > deadline: sys.exit(24)\n"
                "            time.sleep(0.005)\n"
                "    if mode == 'early-failure': sys.exit(19)\n"
                "    signals = {'signal-term': signal.SIGTERM, "
                "'signal-int': signal.SIGINT}\n"
                "    if mode in signals:\n"
                "        os.kill(os.getppid(), signals[mode])\n"
                "        sys.exit(0)\n"
                "if arguments == ['-'] or arguments[:1] == "
                "['scripts/validate_search_web.py']:\n"
                "    sys.stdin.read()\n",
                encoding="utf-8",
            )
            for executable in (fake_docker, fake_python):
                executable.chmod(0o700)
            client_environment = dict(os.environ)
            client_environment.update(environment or {})
            client_environment.update(
                PATH=str(temporary)
                + os.pathsep
                + client_environment.get("PATH", ""),
                CI_NPM_CACHE=str(temporary / "npm"),
                DEPOSITAR_WEB_CI_TEST_ROOT=str(temporary),
                DEPOSITAR_WEB_CI_TEST_MODE=mode,
                DEPOSITAR_WEB_CI_TEST_SUITE=suite or "all",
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
                timeout=8,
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
        commands = {}
        for supported in (False, True):
            with self.subTest(supported=supported):
                result, calls, running = self.run_website_gate(
                    "cached",
                    suite="oss-gateway",
                    environment={
                        "DEPOSITAR_TEST_DURATION_SUPPORT": str(int(supported))
                    },
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertFalse(running)
                invocations = [
                    args
                    for kind, args in calls
                    if kind == "python" and args[:2] == ["-m", "unittest"]
                ]
                self.assertEqual(2, len(invocations))
                for args in invocations:
                    options = args[2:4]
                    self.assertEqual(
                        supported, options == ["--durations", "25"]
                    )
                commands[supported] = invocations
        self.assertEqual(
            commands[False], [args[:2] + args[4:] for args in commands[True]]
        )

    def test_website_builds_use_exact_mirror_contexts(self):
        result, calls, running = self.run_website_gate(
            "cached", suite="browser"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        builds = [args for kind, args in calls if args[:1] == ["build"]]
        self.assertEqual(4, len(builds))
        for arguments in builds[:3]:
            with self.subTest(image=arguments[arguments.index("-t") + 1]):
                self.assertEqual(1, arguments.count("--build-context"))
                self.assertEqual(
                    PYTHON_CONTEXT,
                    arguments[arguments.index("--build-context") + 1],
                )
        self.assertEqual(
            ["nginx", "node"],
            sorted(
                arg.split(":", 1)[0]
                for arg in builds[3]
                if "=docker-image://mirror.gcr.io/library/" in arg
            ),
        )

    def test_python_build_failures_keep_exit_phase_and_stop_downstream(self):
        targets = (
            "depositar-search-api:ci",
            "depositar-search-conversation:ci",
            "depositar-search-web:ci",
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
                        args for _, args in calls if args[:1] == ["build"]
                    ]
                    self.assertEqual(
                        list(targets[: index + 1]),
                        [args[args.index("-t") + 1] for args in builds],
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

    def test_cached_image_is_not_pulled_again(self):
        result, calls, running = self.run_website_gate("cached")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(running)
        self.assertFalse(any(row[1][:1] == ["pull"] for row in calls))
        self.assertIn(
            "CI_PHASE phase=browser-image seconds=0 exit=0", result.stdout
        )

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
        new, first, retry, old, pull_old, info, compose, provision = commands
        self.assertEqual(new[4:6], ["image", "inspect"])
        self.assertTrue(new[-1].startswith("redis:8.4.10-alpine@sha256:"))
        self.assertEqual(first[4:], ["pull", new[-1]])
        self.assertEqual(first, retry)
        self.assertEqual(old[4:6], ["image", "inspect"])
        self.assertTrue(old[-1].startswith("redis:8.4.2-alpine@sha256:"))
        self.assertEqual(pull_old[4:], ["pull", old[-1]])
        self.assertEqual(
            provision[4:],
            ["image", "inspect", "--format", "{{json .}}", old[-1]],
        )
        self.assertEqual(info[4:], ["info", "--format", "{{json .ID}}"])
        self.assertTrue(all(args[:4] == new[:4] for args in commands))
        self.assertEqual(compose[compose.index("--pull") + 1], "never")
        self.assertEqual(
            [args[-1] for kind, args in calls if kind == "session-transition"],
            ["upgrade", "downgrade", "upgrade", "downgrade"],
        )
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
        self.assertEqual(len(containers), 8)
        routine_checkpoint = (
            "DEPOSITAR_TEST_SESSION_RESTART_FILE=/checkpoint/routine-restart"
        )
        routine = [args for args in containers if routine_checkpoint in args]
        self.assertEqual(len(routine), 2)
        for args in routine:
            self.assertIn("DEPOSITAR_TEST_SESSION_TRANSITION=0", args)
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
                            r"|codex-sessions-ci(?:-\d+|\.[^/,]+))",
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
                    sum(
                        "tests.test_search_web_deploy" in args
                        for args in python
                    ),
                )
                unit = next(
                    args
                    for args in docker
                    if "search.tests.test_conversation" in args
                )
                self.assertEqual(
                    [
                        "search.tests.test_conversation",
                        "search.tests.test_conversation_calendar",
                        "search.tests.test_conversation_time",
                        "search.tests.test_conversation_decisions",
                        "search.tests.test_search_web",
                        "search.tests.test_search_web_trace",
                        "search.tests.test_search_web_identity",
                        "search.tests.test_web_overview",
                        "search.tests.test_local_backend",
                        "-v",
                    ],
                    unit[-10:],
                )
                if suite == "browser":
                    fixture = next(
                        args
                        for args in docker
                        if "search.tests.web_fixture:website" in args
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
                        args[-6:]
                        == [
                            "npm",
                            "ci",
                            "--ignore-scripts",
                            "--no-audit",
                            "--no-fund",
                            "--prefer-offline",
                        ]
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
                    args[args.index("-f") + 1]
                    for args in docker
                    if args[0] == "build"
                ]
                expected_builds = [
                    "deploy/docker/api/Dockerfile",
                    "deploy/docker/api/Dockerfile",
                    "deploy/docker/web/Dockerfile",
                    "deploy/docker/web-nginx/Dockerfile",
                ]
                self.assertEqual(expected_builds, builds)
                self.assertEqual(
                    suite != "browser",
                    any(
                        item.startswith("tests.integration.public_entry.")
                        for args in python
                        for item in args
                    ),
                )
                self.assertEqual(
                    1 if suite in {"oss", "oss-policy"} else 0,
                    sum(
                        "tests.integration.test_intranet_web_runtime" in args
                        for args in python
                    ),
                )
                self.assertEqual(suite != "browser", ["-B", "-"] in python)
                self.assertEqual(
                    suite == "browser",
                    any(
                        "tests.unit.deployment.gateway.test_activation.NativeBootstrapTests"
                        in args
                        for args in python
                    ),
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
                            item.startswith("tests.integration.public_entry.")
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
        temporary = tempfile.TemporaryDirectory(prefix="core-ci-phase-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        source = (ROOT / "scripts/search-ci.sh").read_text()
        shell_files = source.split("shell_files=(", 1)[1].split(")", 1)[0]
        for relative in shlex.split(shell_files):
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT / relative).read_bytes())
            target.chmod(0o700)
        for relative in (Path("deploy/docker/api"),):
            target = self.root / relative / "Dockerfile"
            target.parent.mkdir(parents=True)
            target.write_bytes((ROOT / relative / "Dockerfile").read_bytes())
        registry = Path("scripts/ci/registry.py")
        (self.root / registry).write_bytes((ROOT / registry).read_bytes())
        (self.root / "Makefile").write_bytes((ROOT / "Makefile").read_bytes())
        binary = self.root / "bin"
        binary.mkdir()
        program = (
            f"#!{sys.executable}\n"
            + r"""
import json, os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
arguments = sys.argv[1:]
record = {"tool": name, "argv": arguments}
if name == "python3" and arguments == ["-"]:
    record["stdin"] = sys.stdin.read()
with open(os.environ["CI_FAKE_TRACE"], "a") as stream:
    stream.write(json.dumps(record) + "\n")
if name == "bash":
    os.execv("/bin/bash", ["/bin/bash", *arguments])
mode = os.environ.get("CI_FAKE_FAILURE", "")
if name == "python3":
    if arguments[:2] == ["-B", "scripts/ci/registry.py"]:
        os.execv(sys.executable, [sys.executable, *arguments])
    if mode == "host" and (
            arguments[:2] == ["-m", "unittest"]
            or arguments[:4] == ["-S", "-B", "-m", "unittest"]):
        raise SystemExit(17)
    if mode == "syntax" and arguments == ["-"]:
        raise SystemExit(18)
    if (mode == "config"
            and arguments == ["scripts/validate_catalog_compose.py"]):
        raise SystemExit(19)
if name == "docker":
    if (arguments[0] == "build"
            and mode == "build-" + arguments[arguments.index("-t") + 1]):
        print("fixture Python build refused", file=sys.stderr)
        raise SystemExit(29)
    if mode == "api-build" and arguments[0] == "build":
        raise SystemExit(20)
    if (mode == "api-tests"
            and "search.tests.test_conversation_boundary" in arguments):
        raise SystemExit(21)
    if (mode == "shellcheck" and arguments[0] == "run"
            and any("koalaman/shellcheck:" in a for a in arguments)):
        raise SystemExit(22)
    if (mode == "compose" and arguments[0] == "compose"
            and "config" in arguments):
        raise SystemExit(23)
raise SystemExit(0)
"""
        )
        for name in ("bash", "python3", "docker"):
            target = binary / name
            target.write_text(program)
            target.chmod(0o700)
        self.trace = self.root / "trace.jsonl"
        self.environment = {
            **os.environ,
            "PATH": str(binary) + os.pathsep + os.environ["PATH"],
            "CI_FAKE_TRACE": str(self.trace),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def invoke(self, arguments=(), *, failure="", make=False):
        self.trace.unlink(missing_ok=True)
        command = (
            ["make", "search-ci"]
            if make
            else ["/bin/bash", "scripts/search-ci.sh", *arguments]
        )
        result = subprocess.run(
            command,
            cwd=self.root,
            env={**self.environment, "CI_FAKE_FAILURE": failure},
            capture_output=True,
            text=True,
            timeout=10,
        )
        rows = (
            [json.loads(line) for line in self.trace.read_text().splitlines()]
            if self.trace.exists()
            else []
        )
        return result, rows

    @staticmethod
    def product_commands(rows):
        # Only repeated process preflight and the make entry are excluded.
        return [
            row
            for row in rows
            if not (
                row["tool"] == "docker"
                and row["argv"] == ["compose", "version"]
                or row["tool"] == "bash"
                and row["argv"] == ["./scripts/search-ci.sh"]
            )
        ]

    def test_full_local_gate_equals_the_ordered_union_of_host_and_api(self):
        complete, all_rows = self.invoke(make=True)
        explicit, explicit_rows = self.invoke(("--phase", "all"))
        host, host_rows = self.invoke(("--phase", "host"))
        api, api_rows = self.invoke(("--phase", "api"))
        for result in (complete, explicit, host, api):
            self.assertEqual(0, result.returncode, result.stderr)
        expected = self.product_commands(all_rows)
        self.assertEqual(expected, self.product_commands(explicit_rows))
        self.assertEqual(expected, self.product_commands(host_rows + api_rows))
        unit_commands = [
            row for row in host_rows if row["argv"][:2] == ["-m", "unittest"]
        ]
        self.assertEqual(1, len(unit_commands))
        self.assertIn("tests.unit.jobs.test_archive", unit_commands[0]["argv"])
        self.assertIn(
            "tests.unit.catalog.test_projection", unit_commands[0]["argv"]
        )
        self.assertFalse(any(row["argv"][0] == "build" for row in host_rows))
        self.assertFalse(
            any(row["argv"][:2] == ["-m", "unittest"] for row in api_rows)
        )
        self.assertIn("CI_PHASE phase=host-unit", host.stdout)
        self.assertNotIn("CI_PHASE phase=api", host.stdout)
        self.assertIn("CI_PHASE phase=api", api.stdout)
        self.assertNotIn("CI_PHASE phase=host-unit", api.stdout)

    def test_hosted_host_partition_preserves_the_local_module_inventory(self):
        invocations = {}
        for phase in ("host", "host-core", "host-contracts", "host-runtime"):
            result, rows = self.invoke(("--phase", phase))
            self.assertEqual(0, result.returncode, result.stderr)
            args = [
                row["argv"]
                for row in rows
                if row["tool"] == "python3" and "unittest" in row["argv"]
            ]
            self.assertEqual(1, len(args))
            invocations[phase] = Counter(
                target
                for target in args[0]
                if target.startswith(("tests.", "search.tests."))
            )
            if phase == "host-contracts":
                self.assertEqual(["-S", "-B", "-m", "unittest"], args[0][:4])
                self.assertFalse(any(row["tool"] == "docker" for row in rows))
                self.assertIn("CI_PHASE phase=host-contracts", result.stdout)
        self.assertEqual(
            Counter(
                {
                    "tests.test_search_ci_scope": 1,
                    "tests.unit.deployment.candidate.test_policy": 1,
                }
            ),
            invocations["host-contracts"],
        )
        self.assertEqual(
            invocations["host"],
            invocations["host-core"]
            + invocations["host-contracts"]
            + invocations["host-runtime"],
        )

    def test_split_host_failures_keep_their_unittest_exit_status(self):
        for phase in ("host-core", "host-contracts", "host-runtime"):
            with self.subTest(phase=phase):
                result, _ = self.invoke(("--phase", phase), failure="host")
                self.assertEqual(17, result.returncode, result.stderr)
                self.assertNotIn("CI_PHASE phase=", result.stdout)

    def test_invalid_phase_arguments_reject_before_any_tool(self):
        for arguments in (
            ("host",),
            ("--phase",),
            ("--phase", ""),
            ("--phase", "unknown"),
            ("--phase", "host", "extra"),
            ("--unknown", "host"),
        ):
            with self.subTest(arguments=arguments):
                result, rows = self.invoke(arguments)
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
            for phase in ("all", "host"):
                with self.subTest(failure=failure, phase=phase):
                    result, rows = self.invoke(
                        ("--phase", phase), failure=failure
                    )
                    self.assertEqual(code, result.returncode, result.stderr)
                    self.assertFalse(
                        any(row["argv"][0] == "build" for row in rows)
                    )
                    self.assertNotIn("CI_PHASE phase=api", result.stdout)

    def test_api_failures_preserve_exit_and_never_report_success(self):
        for failure, code in (("api-build", 20), ("api-tests", 21)):
            for phase in ("all", "api"):
                with self.subTest(failure=failure, phase=phase):
                    result, _ = self.invoke(
                        ("--phase", phase), failure=failure
                    )
                    self.assertEqual(code, result.returncode, result.stderr)
                    self.assertNotIn("CI_PHASE phase=api", result.stdout)

    def test_each_python_build_failure_stops_before_later_builds(self):
        targets = (
            "depositar-search-conversation:ci",
            "depositar-search-api:ci",
        )
        for index, target in enumerate(targets):
            with self.subTest(target=target):
                result, rows = self.invoke(
                    ("--phase", "api"), failure="build-" + target
                )
                self.assertEqual(29, result.returncode, result.stderr)
                self.assertIn("fixture Python build refused", result.stderr)
                builds = [
                    row["argv"] for row in rows if row["argv"][:1] == ["build"]
                ]
                self.assertEqual(
                    list(targets[: index + 1]),
                    [args[args.index("-t") + 1] for args in builds],
                )
                self.assertEqual("docker", rows[-1]["tool"])
                self.assertEqual(builds[-1], rows[-1]["argv"])
                self.assertNotIn("CI_PHASE phase=api", result.stdout)


if __name__ == "__main__":
    unittest.main()
