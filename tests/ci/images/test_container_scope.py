"""PR image selection and skipped Code Scanning categories."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from depositarai.operations import image_recipes
from scripts.ci.images import (
    container_inventory,
    container_scan,
    container_scope,
)


class ScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Only the changed paths and the old pins vary between cases.
        cls.inventory = container_inventory.inventory()
        cls.recipes = image_recipes.reviewed_recipes()
        cls.extractor_paths = frozenset(container_scope.extractor_test_paths())

    def setUp(self):
        self.images = copy.deepcopy(self.inventory)
        self.names = {image["name"] for image in self.images}

    def selected(self, *paths, old_pins=None):
        with (
            patch.object(
                image_recipes,
                "reviewed_recipes",
                return_value=copy.deepcopy(self.recipes),
            ),
            patch.object(
                container_scope,
                "extractor_test_paths",
                return_value=self.extractor_paths,
            ),
        ):
            return {
                row["name"]
                for row in container_scope.required_images(
                    self.images, set(paths), old_pins
                )
            }

    def test_exact_paths_and_single_directory_globs(self):
        cases = (
            ("docs/guide/development.md", set()),
            ("web/tests/privacy.spec.ts", set()),
            ("web/src/main.tsx", {"web-nginx"}),
            ("web/src/added.tsx", {"web-nginx"}),
            ("web/src/new_package/added.tsx", set()),
            ("src/depositarai/website_backend/deleted.py", {"web"}),
            ("web/src-other/added.tsx", set()),
            ("web/src/assets/unused.ts", set()),
            ("web/src/generated/public-validators.mjs", {"web-nginx"}),
            ("src/depositarai/website_backend/public_models.py", {"web"}),
            ("web/package-lock.json", {"web-nginx"}),
            ("web/package-lock.json.bak", set()),
            ("dependencies/uv.lock", {"conversation-api", "web", "reranker"}),
            (
                "dependencies/pyproject.toml",
                {"conversation-api", "web", "reranker"},
            ),
            (
                "deploy/docker/web-nginx/Dockerfile.dockerignore",
                {"web-nginx", "public-edge"},
            ),
            (
                "deploy/docker/redis/Dockerfile",
                {"session-redis"},
            ),
            ("deploy/docker/opensearch/.dockerignore", {"opensearch-search"}),
            ("deploy/docker/extractor/log4j2.xml", {"resource-extractor"}),
            (
                "tests/integration/documents/test_extractor_service.py",
                {"resource-extractor"},
            ),
            (
                "tests/integration/documents/fixtures.py",
                {"resource-extractor"},
            ),
            (
                "tests/integration/documents/test_extractor.py",
                {"resource-extractor"},
            ),
            (
                "scripts/ci/runner/unittest_proof.py",
                {"resource-extractor"},
            ),
            (
                "scripts/ci/images/collect-extractor-jars.sh",
                {"resource-extractor"},
            ),
            # The extractor client imports this shared module.
            (
                "src/depositarai/operations/shared/bounded_process.py",
                {"resource-extractor"},
            ),
            (
                str(container_inventory.OBSERVABILITY),
                {
                    "observability-alloy",
                    "observability-grafana",
                    "observability-loki",
                    "observability-prometheus",
                    "observability-python",
                },
            ),
            (str(container_inventory.GPU_PLUGIN), {"gpu-device-plugin"}),
            ("deploy/edge-tls/vm.compose.json", {"office-vm-edge"}),
            (
                "src/depositarai/operations/deployment/session_redis_config.py",
                set(),
            ),
        )
        for path, expected in cases:
            with self.subTest(path=path):
                self.assertEqual(self.selected(path), expected)

    def test_os_package_lists_select_their_runtime_images(self):
        cases = {
            "alpine": {"public-edge", "session-redis", "web-nginx"},
            "bookworm": {"conversation-api", "web"},
            "noble": {
                "filtered-embedding",
                "scope-model",
                "reranker",
                "reranker-base",
            },
        }
        for distro, expected in cases.items():
            with self.subTest(distro=distro):
                path = f"scripts/ci/install/os-packages/{distro}.packages"
                self.assertEqual(self.selected(path), expected)

    def test_base_pin_files_select_the_built_image_and_base(self):
        self.assertEqual(
            self.selected("deploy/docker/opensearch/Dockerfile"),
            {"opensearch-search"},
        )
        self.assertEqual(
            self.selected("deploy/docker/reranker/Dockerfile"),
            {"reranker", "reranker-base"},
        )

    def test_chart_changes_select_changed_registry_images_and_the_reader(self):
        chart = str(container_inventory.CHART)
        pins = {
            row["name"]: row["pin"]
            for row in self.images
            if row["path"] == chart
        }
        # The tests of the reader start it as the chart does.
        self.assertEqual(
            self.selected(chart, old_pins=pins), {"resource-extractor"}
        )
        pins["antibot"] = "example.test/antibot@sha256:" + "c" * 64
        del pins["public-entry"]
        self.assertEqual(
            self.selected(chart, old_pins=pins),
            {"antibot", "public-entry", "resource-extractor"},
        )

    def test_global_inputs_select_the_whole_inventory(self):
        for path in container_scope.FULL_SCAN_PATHS:
            with self.subTest(path=path):
                self.assertEqual(self.selected(path), self.names)

    def test_a_helper_of_the_scan_programs_selects_the_whole_inventory(self):
        for path in (
            "scripts/ci/images/source_imports.py",
            "scripts/ci/runner/changed_paths.py",
            "scripts/ci/source/exception_list.py",
            "src/depositarai/operations/recipe_hash.py",
            "src/depositarai/serialization.py",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.selected(path), self.names)

    def test_cli_rejects_stale_scope_paths(self):
        stderr = StringIO()
        with (
            patch.object(sys, "argv", ["container_scope"]),
            patch.object(container_scope, "FULL_SCAN_PATHS", {"missing/full"}),
            patch.object(
                container_scope, "PYTHON_LOCK_PATHS", {"missing/lock"}
            ),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as error,
        ):
            container_scope.main()
        self.assertEqual(error.exception.code, 2)
        self.assertIn(
            "Scope paths match no file: missing/full, missing/lock",
            stderr.getvalue(),
        )

    def partition(self, root, names):
        reports = root / "reports"
        reports.mkdir()
        for index, group in enumerate((names[:10], names[10:])):
            container_scan.skipped_sarif(reports / f"{index}.sarif", group)
        return subprocess.run(
            ["bash", "scripts/ci/images/partition-container-sarif.sh"],
            env={
                **os.environ,
                "GITHUB_OUTPUT": str(root / "output"),
                "REPORT_DIR": str(reports),
                "RUNNER_TEMP": str(root),
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def test_publication_preserves_every_category_within_the_upload_limit(
        self,
    ):
        for count in (20, 21, 40):
            with (
                tempfile.TemporaryDirectory() as tmp,
                self.subTest(count=count),
            ):
                root = Path(tmp)
                names = [f"fixture-{index}" for index in range(count)]
                result = self.partition(root, names)
                self.assertEqual(result.returncode, 0, result.stderr)
                primary, overflow = (
                    json.loads(
                        (root / f"container-{group}.sarif").read_text()
                    )["runs"]
                    for group in ("primary", "overflow")
                )
                flag = str(count > 20).lower()
                self.assertEqual(
                    (root / "output").read_text(), f"overflow={flag}\n"
                )
                self.assertEqual(len(primary), 20)
                self.assertEqual(len(overflow), count - 20)
                self.assertCountEqual(
                    [
                        run["automationDetails"]["id"]
                        for run in primary + overflow
                    ],
                    [container_scan.sarif_category(name) for name in names],
                )

    def test_publication_reports_when_two_uploads_are_insufficient(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self.partition(root, [f"fixture-{n}" for n in range(41)])
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Found 41 container SARIF runs", result.stderr)
            self.assertIn("at most 40 runs", result.stderr)
            self.assertFalse((root / "output").exists())

    def test_non_pr_events_and_unavailable_pr_diff_select_all_images(self):
        for event in ("push", "schedule", "workflow_dispatch", "pull_request"):
            with self.subTest(event=event):
                self.assertEqual(
                    container_scope.select_images(
                        self.images,
                        {"GITHUB_EVENT_NAME": event},
                        cwd=Path.cwd(),
                    ),
                    self.images,
                )

    def test_pr_checkout_classifies_both_paths_of_a_rename(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)

            def git(*args):
                return container_scope.git(
                    repo,
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.test",
                    "-c",
                    "commit.gpgSign=false",
                    *args,
                )

            git("init", "--initial-branch=base")
            old = repo / "web/src/main.tsx"
            old.parent.mkdir(parents=True)
            old.write_text("export {};\n")
            git("add", ".")
            git("commit", "-m", "base")
            base = git("rev-parse", "HEAD").decode().strip()
            git("switch", "-c", "feature")
            new = repo / "docs/example.ts"
            new.parent.mkdir()
            git("mv", str(old), str(new))
            git("commit", "-m", "move")
            git("switch", "base")
            git("merge", "--no-ff", "feature")
            head = git("rev-parse", "HEAD").decode().strip()
            env = {
                "GITHUB_EVENT_NAME": "pull_request",
                "CI_BASE_SHA": base,
                "CI_HEAD_SHA": head,
            }
            self.assertCountEqual(
                container_scope.changed_paths(repo, base, head),
                {"web/src/main.tsx", "docs/example.ts"},
            )
            self.assertEqual(
                [
                    row["name"]
                    for row in container_scope.select_images(
                        self.images, env, cwd=repo
                    )
                ],
                ["web-nginx"],
            )
            env["CI_BASE_SHA"] = head
            self.assertEqual(
                container_scope.select_images(self.images, env, cwd=repo),
                self.images,
            )

    def test_skipped_sarif_uses_same_trivy_categories_as_scanned_images(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "skipped.sarif"
            container_scan.skipped_sarif(
                path, ["web", "reranker", "session-redis"]
            )
            report = json.loads(path.read_text())
        self.assertEqual(report["version"], "2.1.0")
        self.assertEqual(
            [run["automationDetails"]["id"] for run in report["runs"]],
            ["trivy/web/", "trivy/reranker/", "trivy/session-redis/"],
        )
        for run in report["runs"]:
            self.assertEqual(run["tool"]["driver"]["name"], "Trivy")
            self.assertEqual(run["results"], [])
