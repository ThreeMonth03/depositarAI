"""Test the history scan with real Git and a fake Gitleaks."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from depositarai import serialization
from depositarai.operations.shared.paths import repository_root
from scripts.ci.source import secret_scan

ROOT = repository_root()


class SecretScanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-secret-scan-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "checkout"
        self.repo.mkdir(mode=0o700)
        for directory in (
            "src/depositarai/operations/shared",
            "scripts/ci/install",
            "scripts/ci/source",
            ".github/workflows",
        ):
            (self.repo / directory).mkdir(parents=True, exist_ok=True)
        source = ROOT / "src/depositarai/operations/shared/source_identity.py"
        (
            self.repo / "src/depositarai/operations/shared/source_identity.py"
        ).write_bytes(source.read_bytes())
        for relative in (
            "src/depositarai/__init__.py",
            "src/depositarai/operations/__init__.py",
            "src/depositarai/operations/shared/__init__.py",
        ):
            (self.repo / relative).write_text('"""Fixture package."""\n')
        (self.repo / "scripts/depositarai.py").write_text(
            "import argparse\n"
            "parser = argparse.ArgumentParser()\n"
            "parser.add_argument('--config', required=True)\n"
            "parser.parse_args()\n"
        )
        (self.repo / "README.md").write_text("Public source fixture.\n")
        (self.repo / "scripts/ci/install/tools.env").write_bytes(
            (ROOT / "scripts/ci/install/tools.env").read_bytes()
        )
        (self.repo / "scripts/ci/tracked-helper.sh").write_text(
            "#!/bin/bash\nexit 0\n"
        )
        self.git("init", "--quiet")
        self.commit("Fixture")
        self.scanner = self.root / "gitleaks"
        self.scanner.write_text(
            (ROOT / "tests/ci/fixtures/secret_scanner.py").read_text()
        )
        self.scanner.chmod(0o700)
        self.scan_log = self.root / "scan.json"
        self.environment = mock.patch.dict(
            os.environ,
            TEST_SCAN_LOG=str(self.scan_log),
            TEST_SCANNER_VERSION=secret_scan.SCANNER_VERSION,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def git(self, *args):
        result = subprocess.run(
            ["git", "-C", str(self.repo), *map(str, args)],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        return result.stdout

    def commit(self, message, *paths):
        self.git("add", *(paths or (".",)))
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@invalid",
            "commit",
            "--quiet",
            "-m",
            message,
        )
        self.revision = self.git("rev-parse", "HEAD").strip()
        return self.revision

    def scan(self):
        return secret_scan.scan(self.scanner, repo_root=self.repo)

    def assert_rejected(self, code, action):
        with self.assertRaisesRegex(secret_scan.ScanError, code):
            action()

    def reviewed_entry(self):
        return {
            "fingerprint": self.revision + ":README.md:generic-api-key:1",
            "reasonCode": "public_source_revision",
        }

    def commit_policy(self, value):
        path = self.repo / secret_scan.REVIEWED_MANIFEST
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        self.commit("Reviewed fixture policy", secret_scan.REVIEWED_MANIFEST)
        return path

    def test_history_scan_binds_commit_and_rejects_inherited_ignores(
        self,
    ):
        with mock.patch.dict(
            os.environ,
            GITLEAKS_CONFIG="/do/not/use",
            GITLEAKS_LICENSE="not-needed",
        ):
            self.scan()
        scan = json.loads(self.scan_log.read_text())
        log_options = (
            next(
                value
                for value in scan["argv"]
                if value.startswith("--log-opts=")
            )
            .removeprefix("--log-opts=")
            .split()
        )
        self.assertEqual(self.revision, log_options[-1])
        self.assertIn("--ignore-gitleaks-allow", scan["argv"])
        self.assertIn("--redact=100", scan["argv"])
        self.assertFalse(
            any(name.startswith("GITLEAKS_") for name in scan["env_keys"])
        )
        self.assertNotIn("--all", log_options)
        self.assertEqual("", scan["ignore"])

    def test_history_scan_rejects_merge_only_additions(self):
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.test")
        base_tree = self.git("write-tree").strip()
        canary = "synthetic merge-only fixture"
        (self.repo / "resolution.txt").write_text(canary + "\n")
        self.git("add", "resolution.txt")
        resolution_tree = self.git("write-tree").strip()
        run = secret_scan._run

        def scan_patch(argv, **kwargs):
            if argv[:2] == [self.scanner, "git"]:
                (options,) = [
                    value.removeprefix("--log-opts=").split()
                    for value in argv
                    if str(value).startswith("--log-opts=")
                ]
                patch = self.git("log", "-p", "-U0", *options)
                if "+" + canary in patch.splitlines():
                    raise secret_scan.ScanError("source_command_failed")
            return run(argv, **kwargs)

        parents = [self.revision]
        for side in ("first side", "second side"):
            parents.append(
                self.git(
                    "commit-tree", base_tree, "-p", self.revision, "-m", side
                ).strip()
            )
            parent_args = [
                flag for parent in parents for flag in ("-p", parent)
            ]
            merge = self.git(
                "commit-tree",
                resolution_tree,
                *parent_args,
                "-m",
                "Resolution",
            ).strip()
            tree = secret_scan._tree(self.repo, merge)
            with (
                self.subTest(parent_count=len(parents)),
                mock.patch.object(secret_scan, "_run", side_effect=scan_patch),
            ):
                self.assert_rejected(
                    "source_secret_scan_failed",
                    partial(
                        secret_scan._scan, self.repo, merge, self.scanner, tree
                    ),
                )

    def test_committed_policy_reports_digest_without_rule_skip(
        self,
    ):
        entry = self.reviewed_entry()
        path = self.commit_policy({"schema_version": 1, "entries": [entry]})
        report = self.scan()
        self.assertEqual(
            self.revision, report["reviewed_policy"]["source_revision"]
        )
        self.assertEqual(
            hashlib.sha256(path.read_bytes()).hexdigest(),
            report["reviewed_policy"]["sha256"],
        )
        self.assertEqual(1, report["reviewed_policy"]["fingerprint_count"])
        scan = json.loads(self.scan_log.read_text())
        self.assertEqual(entry["fingerprint"] + "\n", scan["ignore"])
        self.assertNotIn("--enable-rule", scan["argv"])

    def test_empty_committed_policy_still_scans_history_with_no_exceptions(
        self,
    ):
        path = self.commit_policy({"schema_version": 1, "entries": []})
        report = self.scan()
        self.assertEqual(
            self.revision, report["reviewed_policy"]["source_revision"]
        )
        self.assertEqual(
            hashlib.sha256(path.read_bytes()).hexdigest(),
            report["reviewed_policy"]["sha256"],
        )
        self.assertEqual(0, report["reviewed_policy"]["fingerprint_count"])
        scan = json.loads(self.scan_log.read_text())
        self.assertEqual("", scan["ignore"])
        self.assertTrue(
            any(
                value.startswith("--log-opts=")
                and value.endswith(" " + self.revision)
                for value in scan["argv"]
            )
        )
        self.assertNotIn("--enable-rule", scan["argv"])

    def test_uncommitted_policy_cannot_override_selected_commit(self):
        path = self.repo / secret_scan.REVIEWED_MANIFEST
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {"schema_version": 1, "entries": [self.reviewed_entry()]}
            )
        )
        report = self.scan()
        self.assertIsNone(report["reviewed_policy"]["sha256"])
        self.assertEqual(0, report["reviewed_policy"]["fingerprint_count"])
        self.assertEqual("", json.loads(self.scan_log.read_text())["ignore"])

    def test_same_path_line_in_new_commit_does_not_match_old_exception(self):
        entry = self.reviewed_entry()
        self.commit_policy({"schema_version": 1, "entries": [entry]})
        fingerprints, _ = secret_scan._reviewed_entries(
            self.repo,
            self.revision,
            secret_scan._tree(self.repo, self.revision),
        )
        self.assertIn(entry["fingerprint"], fingerprints)
        self.assertNotIn(
            self.revision + ":README.md:generic-api-key:1", fingerprints
        )
        with mock.patch.dict(os.environ, TEST_SCAN_STATUS="1"):
            self.assert_rejected("source_secret_scan_failed", self.scan)

    def test_reviewed_manifest_rejects_unknown_duplicate_and_nonfinite_schema(
        self,
    ):
        cases = (
            {"schema_version": True, "entries": []},
            {"schema_version": 1, "entries": [], "extra": []},
            '{"schema_version":1,"schema_version":1,"entries":[]}',
            '{"schema_version":1,"entries":NaN}',
        )
        for value in cases:
            with self.subTest(value=value):
                self.commit_policy(value)
                self.assert_rejected(
                    "source_review_manifest_invalid", self.scan
                )
        self.assertFalse(self.scan_log.exists())

    def test_policy_rejects_rule_path_pattern_and_duplicate_exceptions(
        self,
    ):
        entry = self.reviewed_entry()
        cases = (
            [{**entry, "reasonCode": "ignore_all"}],
            [
                {
                    **entry,
                    "fingerprint": self.revision + ":README.md:github-pat:1",
                }
            ],
            [
                {
                    **entry,
                    "fingerprint": self.revision
                    + ":../outside:generic-api-key:1",
                }
            ],
            [
                {
                    **entry,
                    "fingerprint": self.revision
                    + ":README.md:generic-api-key:0",
                }
            ],
            [{**entry, "rule": "generic-api-key"}],
            [entry, entry],
        )
        for entries in cases:
            with self.subTest(entries=entries):
                self.commit_policy({"schema_version": 1, "entries": entries})
                with self.assertRaises(secret_scan.ScanError):
                    self.scan()
        self.assertFalse(self.scan_log.exists())

    def test_policy_requires_real_reachable_commit_file_and_line(self):
        entry = self.reviewed_entry()
        cases = (
            [
                {
                    **entry,
                    "fingerprint": "0" * 40 + ":README.md:generic-api-key:1",
                }
            ],
            [
                {
                    **entry,
                    "fingerprint": self.revision
                    + ":missing.txt:generic-api-key:1",
                }
            ],
            [
                {
                    **entry,
                    "fingerprint": self.revision
                    + ":README.md:generic-api-key:2",
                }
            ],
        )
        for entries in cases:
            with self.subTest(entries=entries):
                self.commit_policy({"schema_version": 1, "entries": entries})
                self.assert_rejected(
                    "source_review_position_unavailable", self.scan
                )
        self.assertFalse(self.scan_log.exists())

    def test_a_finding_fails_the_scan(self):
        with mock.patch.dict(os.environ, TEST_SCAN_STATUS="1"):
            self.assert_rejected("source_secret_scan_failed", self.scan)

    def test_scanner_version_mismatch_prevents_history_scan(self):
        with mock.patch.dict(os.environ, TEST_SCANNER_VERSION="8.18.4"):
            self.assert_rejected("source_scanner_version_invalid", self.scan)
        self.assertFalse(self.scan_log.exists())

    def test_dirty_tracked_docs_prevent_the_scan(self):
        (self.repo / "README.md").write_text("Uncommitted modification.\n")
        self.assert_rejected("source_command_failed", self.scan)
        self.assertFalse(self.scan_log.exists())

    def test_untracked_ci_helper_prevents_the_scan(self):
        (self.repo / "scripts/ci/new-helper.sh").write_text("#!/bin/bash\n")
        self.assert_rejected("source_helpers_dirty", self.scan)
        self.assertFalse(self.scan_log.exists())

    def test_untracked_workflow_prevents_the_scan(self):
        (self.repo / ".github/workflows/untracked.yml").write_text(
            "name: Untracked\n"
        )
        self.assert_rejected("source_helpers_dirty", self.scan)
        self.assertFalse(self.scan_log.exists())

    def test_untracked_content_and_shallow_history_prevent_the_scan(self):
        (self.repo / "link").symlink_to("README.md")
        self.commit("Unsupported tree entry")
        self.assert_rejected("source_tree_entry_unsupported", self.scan)
        (self.repo / ".git/shallow").write_text(self.revision + "\n")
        self.assert_rejected("source_history_incomplete", self.scan)
        self.assertFalse(self.scan_log.exists())

    def test_command_reports_a_code_without_private_paths(self):
        script = self.repo / "scripts/ci/source/secret_scan.py"
        script.write_bytes(Path(secret_scan.__file__).read_bytes())
        reader = self.repo / "src/depositarai/serialization.py"
        reader.write_bytes(Path(serialization.__file__).read_bytes())
        self.commit("Add the scan")

        def run(**environment):
            return subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(script)],
                env={
                    **os.environ,
                    "GITLEAKS_BINARY": str(self.scanner),
                    **environment,
                },
                capture_output=True,
                text=True,
                timeout=30,
            )

        passed = run()
        self.assertEqual(0, passed.returncode, passed.stderr)
        self.assertEqual("scanned", json.loads(passed.stdout)["status"])
        failed = run(TEST_SCAN_STATUS="1")
        self.assertEqual(1, failed.returncode)
        self.assertEqual("", failed.stdout)
        self.assertEqual(
            {"status": "failed", "code": "source_secret_scan_failed"},
            json.loads(failed.stderr),
        )

    def test_invalid_fingerprint_never_queries_a_history_position(self):
        for suffix, code in (
            (
                "README.md:generic-api-key:0",
                "source_review_fingerprint_invalid",
            ),
            (
                "README.md:generic-api-key:10000001",
                "source_review_fingerprint_invalid",
            ),
            ("../outside:generic-api-key:1", "source_path_invalid"),
            ("README.md:other-rule:1", "source_review_fingerprint_invalid"),
        ):
            with self.subTest(suffix=suffix):
                entry = {
                    **self.reviewed_entry(),
                    "fingerprint": self.revision + ":" + suffix,
                }
                self.commit_policy({"schema_version": 1, "entries": [entry]})
                tree = secret_scan._tree(self.repo, self.revision)
                with mock.patch.object(
                    secret_scan, "_git", wraps=secret_scan._git
                ) as git:
                    self.assert_rejected(
                        code,
                        partial(
                            secret_scan._reviewed_entries,
                            self.repo,
                            self.revision,
                            tree,
                        ),
                    )
                self.assertEqual(
                    [
                        mock.call(
                            self.repo,
                            "show",
                            self.revision
                            + ":"
                            + secret_scan.REVIEWED_MANIFEST,
                        )
                    ],
                    git.call_args_list,
                )

    def test_history_cache_is_per_commit_path_and_per_invocation(self):
        original = self.revision
        (self.repo / "README.md").write_text("first\nsecond\n")
        (self.repo / "other.txt").write_text("another file\n")
        source = self.commit("Two positions in one source")
        positions = (
            (source, "README.md", 1),
            (source, "README.md", 2),
            (source, "other.txt", 1),
            (original, "README.md", 1),
        )
        entries = [
            {
                "fingerprint": f"{commit}:{path}:generic-api-key:{line}",
                "reasonCode": "public_source_revision",
            }
            for commit, path, line in positions
        ]
        manifest = self.commit_policy(
            {"schema_version": 1, "entries": entries}
        )
        tree = secret_scan._tree(self.repo, self.revision)
        expected_calls = [
            mock.call(
                self.repo,
                "show",
                self.revision + ":" + secret_scan.REVIEWED_MANIFEST,
            )
        ]
        for commit, path in (
            (source, "README.md"),
            (source, "other.txt"),
            (original, "README.md"),
        ):
            expected_calls += [
                mock.call(
                    self.repo,
                    "merge-base",
                    "--is-ancestor",
                    commit,
                    self.revision,
                ),
                mock.call(self.repo, "show", commit + ":" + path),
            ]
        with mock.patch.object(
            secret_scan, "_git", wraps=secret_scan._git
        ) as git:
            for _ in range(2):
                fingerprints, digest = secret_scan._reviewed_entries(
                    self.repo, self.revision, tree
                )
                self.assertEqual(
                    [e["fingerprint"] for e in entries], fingerprints
                )
                self.assertEqual(
                    hashlib.sha256(manifest.read_bytes()).hexdigest(), digest
                )
        self.assertEqual(expected_calls * 2, git.call_args_list)

    def test_duplicate_review_refuses_without_requerying_position(self):
        entry = self.reviewed_entry()
        commit = self.revision
        self.commit_policy({"schema_version": 1, "entries": [entry, entry]})
        tree = secret_scan._tree(self.repo, self.revision)
        with mock.patch.object(
            secret_scan, "_git", wraps=secret_scan._git
        ) as git:
            self.assert_rejected(
                "source_review_fingerprint_invalid",
                lambda: secret_scan._reviewed_entries(
                    self.repo, self.revision, tree
                ),
            )
        self.assertEqual(
            [
                mock.call(
                    self.repo,
                    "show",
                    self.revision + ":" + secret_scan.REVIEWED_MANIFEST,
                ),
                mock.call(
                    self.repo,
                    "merge-base",
                    "--is-ancestor",
                    commit,
                    self.revision,
                ),
                mock.call(self.repo, "show", commit + ":README.md"),
            ],
            git.call_args_list,
        )

    def test_unreachable_real_commit_refuses_before_file_lookup(self):
        tree_id = self.git("rev-parse", "HEAD^{tree}").strip()
        orphan = self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@invalid",
            "commit-tree",
            tree_id,
            "-m",
            "Unreachable source fixture",
        ).strip()
        entry = {
            **self.reviewed_entry(),
            "fingerprint": orphan + ":README.md:generic-api-key:1",
        }
        self.commit_policy({"schema_version": 1, "entries": [entry]})
        tree = secret_scan._tree(self.repo, self.revision)
        with mock.patch.object(
            secret_scan, "_git", wraps=secret_scan._git
        ) as git:
            self.assert_rejected(
                "source_review_position_unavailable",
                lambda: secret_scan._reviewed_entries(
                    self.repo, self.revision, tree
                ),
            )
        self.assertEqual(
            [
                mock.call(
                    self.repo,
                    "show",
                    self.revision + ":" + secret_scan.REVIEWED_MANIFEST,
                ),
                mock.call(
                    self.repo,
                    "merge-base",
                    "--is-ancestor",
                    orphan,
                    self.revision,
                ),
            ],
            git.call_args_list,
        )
