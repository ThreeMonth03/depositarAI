from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import changed_paths, changed_scope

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

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.revision = 0
        self.git("init", "-q")
        for relative in (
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


WEBSITE_AND_SPECS = {"private-website", "website-browser"}


class SpecialistChangedScopeTests(unittest.TestCase):
    scope = changed_scope

    def test_only_explicitly_unrelated_paths_skip_specialist_builds(self):
        cases = (
            (["README.md", "docs/guide/architecture.md"], {"docs"}),
            (["mkdocs.zh-TW.yml"], {"docs", "private-website"}),
            (
                ["web/src/App.tsx", "web/package-lock.json"],
                WEBSITE_AND_SPECS,
            ),
            (["src/depositarai/catalog/query.py"], WEBSITE_AND_SPECS),
            (["tests/ci/runner/test_ci_job.py"], {"private-website"}),
            (["scripts/ci/runner/ci_job.py"], {"docs", *WEBSITE_AND_SPECS}),
            ([".github/workflows/ci-image.yml"], WEBSITE_AND_SPECS),
            ([".github/workflows/ci.yml"], {"docs", *WEBSITE_AND_SPECS}),
        )
        for paths, expected in cases:
            with self.subTest(paths=paths):
                self.assertEqual(expected, self.scope.required_jobs(paths))

    def test_shared_and_unknown_paths_keep_the_website_gate(self):
        for paths in (
            [],
            ["tests/new_dependency.py"],
            [".dockerignore"],
            ["unknown/new_dependency.py"],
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

    def test_bad_paths_and_nested_names_cannot_skip_a_gate(self):
        for path in ("", "/docs/a", "docs/../a", "docs/a\n"):
            self.assertEqual(self.scope.required_jobs([path]), self.scope.JOBS)
        self.assertEqual(
            self.scope.required_jobs(["mkdocs/sub.yml"]), {"private-website"}
        )

    def test_push_keeps_every_gate_except_unrelated_handbook_work(self):
        with patch.object(
            self.scope, "changed_paths", return_value=["web/app.tsx"]
        ):
            result = self.scope.changed_jobs(
                {"GITHUB_EVENT_NAME": "push"}, cwd=ROOT
            )
        self.assertEqual(result, WEBSITE_AND_SPECS)

    def test_non_pr_events_and_invalid_sha_do_not_even_query_git(self):
        environments = [
            {"GITHUB_EVENT_NAME": event}
            for event in ("push", "workflow_dispatch", "")
        ]
        environments.append(
            {"GITHUB_EVENT_NAME": "pull_request", "CI_BASE_SHA": "main"}
        )
        with patch.object(
            changed_paths.subprocess, "run", side_effect=AssertionError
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
        commits = b"b" * 40 + b"\n" + b"a" * 40
        for error in (OSError(), subprocess.TimeoutExpired("git", 10)):
            for command, answers in (
                ("rev-parse", [error]),
                ("diff", [commits, error]),
            ):
                with (
                    self.subTest(command=command, error=type(error).__name__),
                    patch.object(
                        changed_paths.subprocess,
                        "check_output",
                        side_effect=answers,
                    ) as git,
                ):
                    jobs = self.scope.changed_jobs(environment, cwd=ROOT)
                    self.assertEqual(git.call_args.args[0][1], command)
                    self.assertEqual(self.scope.JOBS, jobs)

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
                WEBSITE_AND_SPECS,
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

    def test_diff_requires_two_commit_ids_and_keeps_both_rename_paths(self):
        base, head = "a" * 40, "b" * 40
        with patch.object(changed_paths, "git") as git:
            with self.assertRaises(ValueError):
                changed_paths.changed_paths(ROOT, "main", head)
            git.assert_not_called()
        commits = f"{head}\n{base}\n".encode()
        paths = b"web/app.tsx\0docs/guide/new.md\0"
        with patch.object(
            changed_paths, "git", side_effect=[commits, paths]
        ) as git:
            self.assertEqual(
                changed_paths.changed_paths(ROOT, base, head),
                ["web/app.tsx", "docs/guide/new.md"],
            )
        self.assertIn("--no-renames", git.call_args.args)

    def test_diff_at_the_byte_limit_is_still_readable(self):
        base, head = "a" * 40, "b" * 40
        commits = f"{head}\n{base}\n".encode()
        raw = b"docs/a.\0" * (1024**2 // 8)
        with patch.object(changed_paths, "git", side_effect=[commits, raw]):
            paths = changed_paths.changed_paths(ROOT, base, head)
        self.assertEqual(len(paths), 1024**2 // 8)

    def test_an_unreadable_list_of_changes_keeps_all_gates(self):
        environment = {
            "GITHUB_EVENT_NAME": "pull_request",
            "CI_BASE_SHA": "a" * 40,
            "CI_HEAD_SHA": "b" * 40,
        }
        for diff, expected in (
            (b"docs/a.md\0", set()),
            (b"docs/a.md\0docs/b", self.scope.JOBS),
            (b"docs/\xff\0", self.scope.JOBS),
            (b"docs/a.md\0" * 2**17, self.scope.JOBS),
        ):
            commits = b"b" * 40 + b"\n" + b"a" * 40
            answers = [commits, diff]
            with (
                self.subTest(diff=diff[:20]),
                patch.object(changed_paths, "git", side_effect=answers),
            ):
                self.assertEqual(
                    expected, self.scope.changed_jobs(environment, cwd=ROOT)
                )

    def test_a_real_diff_selects_the_jobs_of_its_paths(self):
        website = {"private-website"}
        with tempfile.TemporaryDirectory(
            prefix="depositar-ci-fixture-"
        ) as raw:
            fixture = GitFixture(Path(raw))
            for event, paths, expected in (
                ("pull_request", ["docs/guide.md"], set()),
                (
                    "pull_request",
                    ["docs/guide.md", "web/App.tsx"],
                    WEBSITE_AND_SPECS,
                ),
                ("pull_request", ["tests/test_new.py"], website),
                ("pull_request", [], website),
                ("push", ["docs/guide.md"], self.scope.JOBS - {"docs"}),
            ):
                with self.subTest(event=event, paths=paths):
                    base = fixture.commit()
                    fixture.edit(*paths)
                    head = fixture.commit()
                    self.assertEqual(
                        expected, self.changed(fixture, base, head, event)
                    )
            # A head that is not the checked-out commit never earns the skip.
            base = fixture.commit()
            fixture.edit("docs/guide.md")
            head = fixture.commit()
            fixture.commit()
            self.assertEqual(
                self.scope.JOBS, self.changed(fixture, base, head)
            )

    def test_real_git_base_must_be_a_commit_identity(self):
        with tempfile.TemporaryDirectory(
            prefix="depositar-ci-base-kind-"
        ) as raw:
            fixture = GitFixture(Path(raw))
            base = fixture.commit()
            fixture.edit("docs/guide.md")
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
        restore, save = fixture = [
            step
            for step in jobs["website-fixture"]["steps"]
            if "depositar-npm/_cacache" in str(step.get("with"))
        ]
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
