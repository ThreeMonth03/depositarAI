from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
CI_WORKFLOW = ROOT / ".github/workflows/ci.yml"


class ProjectEntryPointTests(unittest.TestCase):
    def test_project_entrypoints_expose_product_and_checks(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        rules = re.findall(
            r"^([^\s#.][^:]*):(?!=)(.*)\n((?:\t.*\n)*)", makefile, re.MULTILINE
        )
        # This public target list may only shrink as entry points retire.
        self.assertEqual(
            ["help", "test", "format", "ci-dev", "images", "release"],
            [name for name, _, _ in rules],
        )
        for name, description, recipe in rules:
            with self.subTest(target=name):
                self.assertRegex(description, r"^ ## [A-Z].{10,}")
                self.assertEqual(1, recipe.count("\n"))
                files = re.findall(r"\b(?:scripts|deploy)/[\w./-]+", recipe)
                self.assertEqual(0 if name == "help" else 1, len(files))
                self.assertTrue(all((ROOT / file).is_file() for file in files))
        listed = subprocess.check_output(["make"], cwd=ROOT, text=True)
        self.assertEqual(
            [f"make {name}" for name, _, _ in rules],
            [" ".join(line.split()[:2]) for line in listed.splitlines()],
        )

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
            "src/depositarai/shared.py",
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
            "depositar_ci_changed_scope",
            ROOT / "scripts/ci/runner/changed-scope.py",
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
            (["scripts/ci/web/test-search-web.sh"], {"private-website"}),
            ([".github/workflows/ci.yml"], {"docs", "private-website"}),
        )
        for paths, expected in cases:
            with self.subTest(paths=paths):
                self.assertEqual(expected, self.scope.required_jobs(paths))

    def test_shared_and_unknown_paths_keep_the_website_gate(self):
        for paths in (
            [],
            ["src/depositarai/catalog/query.py"],
            ["src/depositarai/api/conversation/turn_replies.py"],
            ["scripts/ci/runner/changed-scope.py"],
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
            "docs/../src/depositarai/catalog/query.py",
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
            (directory / "src/depositarai/http_server").mkdir(parents=True)
            (directory / "web/App.tsx").write_text("old frontend\n")
            (directory / "src/depositarai/http_server/shared.py").write_text(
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
            (directory / "src/depositarai/http_server/shared.py").rename(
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
            "tests/ci/runner/test_ci_workflows.py",
            "tests/ci/source/test_python_lint_gate.py",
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
                [candidate, "src/depositarai/catalog/query.py"],
                verified,
                {"private-website"},
            ),
            (
                [candidate, "scripts/ci/runner/changed-scope.py"],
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
            "tests/deployment/k3s/test_tls.py",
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
                [("edit", candidate, "src/depositarai/shared.py")],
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

    def test_the_npm_cache_holds_only_downloads(self):
        jobs = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]
        fixture, browser = (
            [
                step
                for step in jobs[name]["steps"]
                if "depositar-npm/_cacache" in str(step.get("with"))
            ]
            for name in ("private-website-fixture", "private-website-browser")
        )
        restore, save = fixture
        self.assertEqual([restore], browser)
        for step in fixture:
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
        self.assertIn(
            "github.event.pull_request.head.repo.full_name == "
            "github.repository",
            save["if"],
        )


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
                    "scripts/ci/install/install-npm.sh",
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
