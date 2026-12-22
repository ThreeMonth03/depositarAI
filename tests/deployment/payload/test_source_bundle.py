"""Reviewed source closure and real-Git private staging; never operate
Docker.
"""

from __future__ import annotations

import ast
import copy
import errno
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from search.operations import dockerfile as dockerfile_parser
from search.operations import image_recipes
from search.operations.deployment import source_bundle as bundle
from search.operations.shared import private_io, source_identity
from search.operations.shared.paths import repository_root
from tests.deployment.images.fixtures import blob as blob
from tests.deployment.images.fixtures import (
    fixture_sources as fixture_sources,
)
from tests.deployment.images.fixtures import fixture_tree as fixture_tree

pytestmark = pytest.mark.integration

ROOT = repository_root()
REVISION = "a" * 40
IMAGE = "sha256:" + "b" * 64
LISTED_RECIPES = Path(__file__).with_name("fixtures") / (
    "listed_image_recipes.py"
)


class SourceBundlePlanTests(unittest.TestCase):
    def setUp(self):
        self.sources = fixture_sources()
        self.tree = fixture_tree(self.sources)

    def plan(self):
        return bundle.plan_source_bundle(REVISION, self.tree, self.sources)

    def test_four_reviewed_services_have_exact_canonical_source_maps(self):
        plan = self.plan()
        self.assertEqual(
            {"conversation-api", "web", "reranker", "web-nginx"},
            set(plan["services"]),
        )
        self.assertFalse(plan["images_built"])
        self.assertFalse(plan["runtime_verified"])
        self.assertEqual("source_plan_only", plan["status"])
        self.assertEqual(
            sum(map(len, self.sources.values())), plan["total_bytes"]
        )
        for name, service in plan["services"].items():
            self.assertEqual(
                hashlib.sha256(
                    private_io.canonical(service["source_map"])
                ).hexdigest(),
                service["source_sha256"],
            )
            self.assertEqual(
                name,
                service["required_labels"][bundle.LABEL_PREFIX + "service"],
            )
            self.assertTrue(
                all("@sha256:" in base for base in service["base_images"])
            )
            self.assertNotIn("project", service)

    def test_reranker_has_no_api_operator_or_browser_source_dependency(self):
        sources = self.plan()["services"]["reranker"]["source_map"]
        self.assertIn("search/serialization.py", sources)
        self.assertIn("search/secrets.py", sources)
        for path in sources:
            with self.subTest(path=path):
                self.assertFalse(
                    path.startswith(
                        (
                            "search/api/",
                            "search/web/",
                            "search/operations/",
                            "search/transport/",
                        )
                    )
                )

    def test_web_probe_imports_are_in_the_sealed_runtime_source(self):
        sources = self.plan()["services"]["web"]["source_map"]
        # Import the actual packaged transport with only its reviewed Python
        # sources and the standard library available, without the checkout or
        # installed host packages satisfying an accidentally missing module.
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            for relative in sources:
                if not relative.endswith(".py"):
                    continue
                target = staged / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((ROOT / relative).read_bytes())
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    (
                        "import pathlib, sys; sys.path.insert(0, "
                        "sys.argv[1]); import search.transport.http as "
                        "transport; assert "
                        "pathlib.Path(transport.__file__).is_relative_to("
                        "sys.argv[1])"
                    ),
                    str(staged),
                ],
                cwd=staged,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
            )
            self.assertEqual(0, result.returncode, result.stderr.decode())
            self.assertEqual(b"", result.stdout)

    def test_web_nginx_context_includes_all_website_sources(self):
        included = image_recipes.reviewed_recipes()["web-nginx"]["inputs"]
        tracked = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "web/src/"],
            cwd=ROOT,
            timeout=10,
        )
        sources = set()
        test_directories = {"__tests__", "test", "tests"}
        for name in os.fsdecode(tracked).split("\0"):
            path = Path(name)
            if path.suffix not in {".ts", ".tsx", ".css"}:
                continue
            if path.stem.endswith(
                (".test", ".spec")
            ) or test_directories.intersection(path.parts):
                continue
            sources.add(name)

        self.assertEqual(
            [],
            sorted(sources - included),
            "Website sources missing from context",
        )

    def test_reviewed_real_source_is_complete_without_working_tree_extras(
        self,
    ):
        sources = {path: (ROOT / path).read_bytes() for path in self.sources}
        tree = fixture_tree(sources)
        for path in (
            ".env.private",
            "research/private-note.txt",
        ):
            tree[path] = {"mode": "100644", "type": "blob", "object": "c" * 40}
        plan = bundle.plan_source_bundle(REVISION, tree, sources)
        self.assertIn("search/api/shared/readiness.py", plan["files"])
        website_sources = plan["services"]["web-nginx"]["source_map"]
        self.assertIn("web/src/search-help.tsx", website_sources)
        self.assertIn("web/src/search/verification.ts", website_sources)
        self.assertNotIn(".env.private", plan["files"])
        self.assertNotIn(
            "search/reranker/server.py",
            plan["services"]["web"]["source_map"],
        )
        self.assertEqual(
            [
                dockerfile_parser.base(
                    "deploy/docker/web/Dockerfile", "uv-base"
                ),
                dockerfile_parser.base(
                    "deploy/docker/web/Dockerfile", "web-python-base"
                ),
            ],
            plan["services"]["web"]["base_images"],
        )
        self.assertEqual(
            [
                dockerfile_parser.base(
                    "deploy/docker/web-nginx/Dockerfile", "node-base"
                ),
                image_recipes.NGINX_BASE,
            ],
            plan["services"]["web-nginx"]["base_images"],
        )
        conversation_sources = plan["services"]["conversation-api"][
            "source_map"
        ]
        self.assertIn("search/catalog/regions.py", conversation_sources)
        self.assertIn(
            "search/catalog/region_data/places.tsv", conversation_sources
        )
        self.assertIn("search/catalog/metadata.py", conversation_sources)
        for name, service in plan["services"].items():
            if name != "conversation-api":
                self.assertNotIn(
                    "search/catalog/metadata.py", service["source_map"]
                )
            self.assertFalse(
                any(
                    path.startswith("search/catalog/build/")
                    for path in service["source_map"]
                )
            )
            dockerfile = sources[service["dockerfile"]].decode("utf-8")
            actual_bases, stages = [], set()
            for line in dockerfile.splitlines():
                words = line.split()
                if not words or words[0] != "FROM":
                    continue
                if words[1] != "scratch" and words[1] not in stages:
                    actual_bases.append(words[1])
                if len(words) == 4 and words[2].upper() == "AS":
                    stages.add(words[3])
            self.assertEqual(actual_bases, service["base_images"])
            self.assertEqual(
                "**",
                sources[service["dockerignore"]]
                .decode("utf-8")
                .splitlines()[0],
            )

    def test_area_paths_are_literal_in_the_historical_recipe(self):
        raw = Path(image_recipes.__file__).read_bytes()
        self.assertEqual(
            image_recipes.RECIPES, bundle._historical_recipes(raw)
        )

    def test_input_order_does_not_change_identity_or_mutate_inputs(self):
        before = copy.deepcopy((self.tree, self.sources))
        forward = self.plan()
        reverse = bundle.plan_source_bundle(
            REVISION,
            dict(reversed(list(self.tree.items()))),
            dict(reversed(list(self.sources.items()))),
        )
        self.assertEqual(forward, reverse)
        self.assertEqual(before, (self.tree, self.sources))

    def test_git_mode_changes_are_bound_and_preserved(self):
        before = self.plan()
        self.tree["search/catalog/query.py"]["mode"] = "100755"
        after = self.plan()
        self.assertEqual(
            "100755", after["files"]["search/catalog/query.py"]["mode"]
        )
        self.assertNotEqual(
            before["source_map_sha256"], after["source_map_sha256"]
        )
        self.assertNotEqual(
            before["services"]["web"]["source_sha256"],
            after["services"]["web"]["source_sha256"],
        )
        self.assertEqual(
            before["services"]["reranker"], after["services"]["reranker"]
        )

    def test_changed_content_changes_only_dependent_services(self):
        before = self.plan()
        self.sources["web/src/styles.css"] += b"updated\n"
        self.tree["web/src/styles.css"]["object"] = blob(
            self.sources["web/src/styles.css"]
        )
        after = self.plan()
        self.assertNotEqual(
            before["services"]["web-nginx"]["source_sha256"],
            after["services"]["web-nginx"]["source_sha256"],
        )
        self.assertEqual(before["services"]["web"], after["services"]["web"])
        self.assertEqual(
            before["services"]["conversation-api"],
            after["services"]["conversation-api"],
        )

    def test_format_evidence_change_keeps_the_reranker_image_inputs(self):
        # Format rules are catalog data; a rule change must not alter the
        # reranker identity and force a GPU model restart during upgrades.
        path = "search/catalog/formats.py"
        before = self.plan()
        self.assertNotIn(path, before["services"]["reranker"]["source_map"])
        self.sources[path] += b"\n# changed format evidence rule\n"
        self.tree[path]["object"] = blob(self.sources[path])
        after = self.plan()
        self.assertEqual(
            before["services"]["reranker"], after["services"]["reranker"]
        )
        for service in ("conversation-api", "web"):
            self.assertNotEqual(
                before["services"][service]["source_sha256"],
                after["services"][service]["source_sha256"],
            )

    def test_reranker_server_imports_from_its_sealed_sources_alone(self):
        sources = self.plan()["services"]["reranker"]["source_map"]
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            for relative in sources:
                if relative.endswith(".py"):
                    target = staged / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes((ROOT / relative).read_bytes())
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    (
                        "import pathlib, sys; sys.path.insert(0, "
                        "sys.argv[1]); import search.reranker.server as "
                        "server; assert pathlib.Path(server.__file__)"
                        ".is_relative_to(sys.argv[1]); assert "
                        "'search.catalog.formats' not in sys.modules"
                    ),
                    str(staged),
                ],
                cwd=staged,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
            )
            self.assertEqual(0, result.returncode, result.stderr.decode())
            self.assertEqual(b"", result.stdout)

    def test_result_export_module_is_bound_only_to_frontend_source(self):
        before = self.plan()
        path = "web/src/search/export.ts"
        self.assertIn(path, before["files"])
        self.sources[path] += b"\n// changed export projection\n"
        self.tree[path]["object"] = blob(self.sources[path])
        after = self.plan()
        self.assertNotEqual(
            before["services"]["web-nginx"]["source_sha256"],
            after["services"]["web-nginx"]["source_sha256"],
        )
        for service in ("web", "conversation-api", "reranker"):
            self.assertEqual(
                before["services"][service], after["services"][service]
            )

    def test_structural_validation_binds_new_pins_to_committed_bytes(self):
        path = image_recipes.RECIPES["web"]["dockerfile"]
        old_pin = dockerfile_parser.base(path, "web-python-base")
        new_pin = old_pin.split("@", 1)[0] + "@sha256:" + "0" * 64
        self.sources[path] = self.sources[path].replace(
            old_pin.encode(), new_pin.encode()
        )
        self.tree[path]["object"] = blob(self.sources[path])
        plan = self.plan()
        self.assertEqual(plan["services"]["web"]["base_images"][-1], new_pin)
        self.assertEqual(
            plan["services"]["conversation-api"]["base_images"][-1],
            image_recipes.PYTHON_BASE,
        )

    def test_same_alias_cannot_switch_base_repository(self):
        path = image_recipes.RECIPES["web"]["dockerfile"]
        original = dockerfile_parser.base(path, "web-python-base").encode()
        replacement = b"fixture" + original[original.index(b":") :]
        self.sources[path] = self.sources[path].replace(original, replacement)
        self.tree[path]["object"] = blob(self.sources[path])
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "recipe_bases_changed"
        ):
            self.plan()

    def test_undeclared_dockerfile_sources_and_bases_fail_closed(self):
        path = image_recipes.RECIPES["web"]["dockerfile"]
        original = self.sources[path]
        for change, diagnostic in (
            (b'COPY ["missing.txt", "/tmp/"]', "recipe_unreviewed"),
            (b"ADD missing.txt /tmp/", "recipe_unreviewed"),
            (b"COPY --from=busybox /bin/sh /tmp/", "recipe_unreviewed"),
            (
                b"RUN --mount=from=missing-stage,target=/input true",
                "recipe_unreviewed",
            ),
            (
                b"RUN --mount=type=bind,target=/input,"
                b"from=example.test/input:v1 true",
                "recipe_unreviewed",
            ),
            (
                b"RUN --mount=target=/context \\\n"
                b" --mount='\"FROM=missing-stage\",target=/input' true",
                "recipe_unreviewed",
            ),
            (
                b"RUN --mount='from=uv,\"target=/build input\"' true",
                None,
            ),
            (b"FROM scratch AS stray", None),
            (
                b"FROM published:tag@sha256:" + b"a" * 64 + b" AS stray-base",
                "recipe_bases_changed",
            ),
            (b"FROM ${UNREVIEWED} AS stray-base", "recipe_unreviewed"),
        ):
            with self.subTest(change=change):
                self.sources[path] = original + b"\n" + change + b"\n"
                self.tree[path]["object"] = blob(self.sources[path])
                if diagnostic is None:
                    self.plan()
                else:
                    with self.assertRaisesRegex(
                        bundle.SourceBundleError, diagnostic
                    ):
                        self.plan()

    def add_source(self, path):
        self.sources[path] = b"added: " + path.encode()
        self.tree.update(fixture_tree({path: self.sources[path]}))

    def test_a_module_in_a_shipped_package_needs_no_recipe_edit(self):
        cases = {
            "search/api/conversation/check/new.py": {"conversation-api"},
            "search/api/shared/new.py": {"conversation-api"},
            "search/http/new.py": {"conversation-api", "web"},
            "search/reranker/new.py": {"conversation-api", "reranker"},
            "search/web/new.py": {"web"},
            "web/src/search/new.ts": {"web-nginx"},
        }
        for path in cases:
            self.add_source(path)
        services = self.plan()["services"]
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(
                    expected,
                    {
                        name
                        for name, service in services.items()
                        if path in service["source_map"]
                    },
                )

    def test_files_outside_the_named_packages_stay_out_of_every_image(self):
        before = self.plan()
        paths = (
            ".env.private",
            "search/api/README.md",
            "search/api/new_package/module.py",
            "search/catalog/build/new.py",
            "search/catalog/geometry_budget.py",
            "search/evaluation/new.py",
            "search/operations/new.py",
            "search/operations/shared/new.py",
            "scripts/ci/new.py",
            "tests/api/test_new.py",
            "web/public/private.txt",
            "web/src/new_package/page.ts",
            "web/tests/new.ts",
        )
        self.tree.update(fixture_tree(dict.fromkeys(paths, b"unlisted")))
        self.assertEqual(before, self.plan())

    def test_test_files_stay_out_of_admitted_directories(self):
        tracked = image_recipes.tracked_files()
        recipes = image_recipes.reviewed_recipes()
        added = [
            pattern.rpartition("/")[0] + "/" + name
            for recipe in recipes.values()
            for pattern in recipe["patterns"]
            for name in ("test_new.py", "page.test.ts", "page.spec.tsx")
        ]
        self.assertIn("search/web/test_new.py", added)
        self.assertEqual(
            recipes, image_recipes.reviewed_recipes(tracked=tracked + added)
        )

    def test_no_image_ships_a_test_file(self):
        test_name = re.compile(
            r"(?:^|/)(?:tests?|__tests__|fixtures)/|(?:^|/)(?:test_|conftest)"
            r"|\.(?:test|spec)\."
        )
        for name, recipe in image_recipes.reviewed_recipes().items():
            with self.subTest(image=name):
                self.assertEqual(
                    [], sorted(filter(test_name.search, recipe["inputs"]))
                )

    def test_a_deleted_module_leaves_the_image_and_a_deleted_name_fails(self):
        for path, named in (
            ("search/web/trace.py", False),
            ("search/api/conversation/cues.py", True),
        ):
            with self.subTest(path=path):
                sources, tree = dict(self.sources), dict(self.tree)
                del sources[path], tree[path]
                if named:
                    with self.assertRaisesRegex(
                        bundle.SourceBundleError, "copy_closure_incomplete"
                    ):
                        bundle.plan_source_bundle(REVISION, tree, sources)
                    continue
                plan = bundle.plan_source_bundle(REVISION, tree, sources)
                self.assertNotIn(path, plan["files"])

    def test_ignored_nested_files_are_not_implicitly_admitted_by_star(self):
        self.tree["search/api/unused/private.py"] = {
            "mode": "100644",
            "type": "blob",
            "object": "c" * 40,
        }
        self.assertNotIn("search/api/unused/private.py", self.plan()["files"])

    def test_context_rules_reject_broad_or_ambiguous_patterns(self):
        for raw in (
            b"!web/index.html\n",
            b"**\n",
            b"**\n!web/index.html\n!web/index.html\n",
            "**\n!web/\u9801.html\n".encode(),
            *(
                b"**\n" + rule + b"\n"
                for rule in (
                    b"!*",
                    b"!*.py",
                    b"!web/*",
                    b"!web/**",
                    b"!web/**/*.ts",
                    b"!web/*/main.ts",
                    b"!web/ma*.ts",
                    b"!web/src/",
                    b"!web/src/?.ts",
                    b"!web/../out",
                    b"!web/..",
                    b"!../out.ts",
                    b"!web//secret",
                    b"!/web/index.html",
                    b"! web/index.html",
                    b"!!web/index.html",
                    b"!**/test_*.py",
                    b"**/*.py",
                    b"**/index.html",
                    b"web/**/test_*.py",
                )
            ),
        ):
            with (
                self.subTest(raw=raw),
                self.assertRaisesRegex(
                    image_recipes.ImageRecipeError, "inventory_invalid"
                ),
            ):
                image_recipes._context_rules(raw)

    def test_the_last_matching_context_rule_decides(self):
        tracked = (
            *("a/one.py", "a/two.py", "a/b/three.py", "a/note.md"),
            *("a/test_one.py", "a/b/test_three.py"),
        )
        for rules, expected in (
            ("!a/*.py", {"a/one.py", "a/two.py", "a/test_one.py"}),
            ("!a/*.py\na/two.py", {"a/one.py", "a/test_one.py"}),
            ("a/two.py\n!a/*.py", {"a/one.py", "a/two.py", "a/test_one.py"}),
            (
                "!a/*.py\n!a/b/*.py\n**/test_*.py",
                {"a/one.py", "a/two.py", "a/b/three.py"},
            ),
            (
                "!a/*.py\n**/test_*.py\n!a/test_one.py",
                {"a/one.py", "a/two.py", "a/test_one.py"},
            ),
        ):
            with self.subTest(rules=rules):
                parsed = image_recipes._context_rules(
                    f"**\n{rules}\n".encode()
                )
                self.assertEqual(
                    expected, image_recipes._context_files(parsed, tracked)
                )
        with self.assertRaisesRegex(
            image_recipes.ImageRecipeError, "copy_closure_incomplete"
        ):
            image_recipes._context_files([(True, "gone/*.py")], tracked)

    def test_committed_closure_rejects_extra_and_missing_raw_bytes(self):
        for change in ("extra", "missing"):
            sources = dict(self.sources)
            if change == "extra":
                sources[".env.private"] = b"do not copy this\n"
            else:
                sources.pop("search/catalog/query.py")
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "committed_closure_invalid"
            ):
                bundle.plan_source_bundle(REVISION, self.tree, sources)

    def test_missing_tracked_source_and_selected_link_modes_rejected(self):
        tree = copy.deepcopy(self.tree)
        tree.pop("search/catalog/query.py")
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "copy_closure_incomplete"
        ):
            bundle.plan_source_bundle(REVISION, tree, self.sources)
        for mode, kind in (("120000", "blob"), ("160000", "commit")):
            tree = copy.deepcopy(self.tree)
            tree["search/catalog/query.py"].update(mode=mode, type=kind)
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "copy_mode_invalid"
            ):
                bundle.plan_source_bundle(REVISION, tree, self.sources)

    def test_git_blob_bytes_are_checked_not_only_caller_sha256(self):
        self.sources["search/catalog/query.py"] += b"different bytes\n"
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "git_blob_changed"
        ):
            self.plan()

    def test_file_total_tree_limits_and_exact_types(self):
        for raw in (b"", "not bytes", b"x" * (bundle.MAX_FILE_BYTES + 1)):
            with self.subTest(kind=type(raw)):
                sources = dict(
                    self.sources, **{"search/catalog/query.py": raw}
                )
                with self.assertRaisesRegex(
                    bundle.SourceBundleError, "file_byte_limit"
                ):
                    bundle.plan_source_bundle(REVISION, self.tree, sources)
        with mock.patch.object(bundle, "MAX_TOTAL_BYTES", 10):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "total_byte_limit"
            ):
                self.plan()
        with mock.patch.object(bundle, "MAX_TRACKED_FILES", 2):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "tree_limit"
            ):
                self.plan()
        with mock.patch.object(bundle, "MAX_SOURCE_FILES", 2):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "copy_closure_incomplete"
            ):
                self.plan()

    def test_a_malformed_bundle_cannot_exceed_the_file_ceiling(self):
        for index in range(bundle.MAX_SOURCE_FILES - len(self.sources)):
            self.add_source(f"search/web/generated_{index}.py")
        self.assertEqual(bundle.MAX_SOURCE_FILES, len(self.plan()["files"]))
        self.add_source("search/web/one_too_many.py")
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "copy_closure_incomplete"
        ):
            self.plan()

    def test_invalid_revision_path_tree_shapes_fail_with_fixed_codes(self):
        for revision in (True, "main", "a" * 39, "A" * 40, "a" * 40 + "\n"):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "revision_invalid"
            ):
                bundle.plan_source_bundle(revision, self.tree, self.sources)
        for path in (
            ".",
            "../private",
            "/private",
            "search//new",
            "search/new\n",
            "search\\new",
        ):
            tree = copy.deepcopy(self.tree)
            tree[path] = {"mode": "100644", "type": "blob", "object": "c" * 40}
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "path_invalid"
            ):
                bundle.plan_source_bundle(REVISION, tree, self.sources)
        for field, value in (
            ("mode", []),
            ("type", []),
            ("object", True),
            ("extra", "no"),
        ):
            tree = copy.deepcopy(self.tree)
            tree["search/catalog/query.py"][field] = value
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "tree_invalid"
            ):
                bundle.plan_source_bundle(REVISION, tree, self.sources)

    def test_image_summary_matches_client_lease_without_release_project(
        self,
    ):
        plan = self.plan()
        labels = dict(plan["services"]["conversation-api"]["required_labels"])
        labels["org.opencontainers.image.title"] = "public base label"
        environment = [
            "SOURCE_REVISION=" + REVISION,
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONUNBUFFERED=1",
            "PATH=/usr/local/bin:/usr/bin",
            "UNEXPECTED_PRIVATE_TOKEN=do-not-return-this-fixture-sentinel",
        ]
        inspection = {
            "Id": IMAGE,
            "Config": {"Labels": labels, "Env": environment},
            "RepoTags": ["not-authority:latest"],
        }
        summary = bundle.validate_built_image(
            plan, "conversation-api", IMAGE, inspection
        )
        self.assertEqual(
            {
                "schema_version",
                "revision",
                "service",
                "source_sha256",
                "image_id",
                "image_environment_sha256",
            },
            set(summary),
        )
        self.assertEqual(
            plan["services"]["conversation-api"]["source_sha256"],
            summary["source_sha256"],
        )
        self.assertEqual(
            hashlib.sha256(
                private_io.canonical(
                    bundle.parse_image_environment(environment)
                )
            ).hexdigest(),
            summary["image_environment_sha256"],
        )
        self.assertNotIn("UNEXPECTED_PRIVATE_TOKEN", str(summary))
        self.assertNotIn("do-not-return-this-fixture-sentinel", str(summary))

    def test_recipe_flags_are_required_without_nginx_revision_env(
        self,
    ):
        plan = self.plan()
        for name in plan["services"]:
            environment = bundle._required_environment(name, REVISION)
            entries = [key + "=" + value for key, value in environment.items()]
            inspection = {
                "Id": IMAGE,
                "Config": {
                    "Labels": plan["services"][name]["required_labels"],
                    "Env": entries,
                },
            }
            summary = bundle.validate_built_image(
                plan, name, IMAGE, inspection
            )
            self.assertEqual(name, summary["service"])
            if name != "web-nginx":
                inspection["Config"]["Env"] = [
                    entry
                    for entry in entries
                    if not entry.startswith("SOURCE_REVISION=")
                ]
                with self.assertRaisesRegex(
                    bundle.SourceBundleError, "environment_flags_changed"
                ):
                    bundle.validate_built_image(plan, name, IMAGE, inspection)
        self.assertEqual(
            {}, bundle._required_environment("web-nginx", REVISION)
        )
        inspection = {
            "Id": IMAGE,
            "Config": {
                "Labels": plan["services"]["conversation-api"][
                    "required_labels"
                ],
                "Env": [
                    "SOURCE_REVISION=" + REVISION,
                    "PYTHONDONTWRITEBYTECODE=1",
                    "PYTHONUNBUFFERED=0",
                ],
            },
        }
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "environment_flags_changed"
        ):
            bundle.validate_built_image(
                plan, "conversation-api", IMAGE, inspection
            )

    def test_built_image_requires_config(self):
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "image_labels_changed"
        ):
            bundle.validate_built_image(
                self.plan(), "conversation-api", IMAGE, {"Id": IMAGE}
            )

    def test_image_label_and_immutable_identity_mismatches_rejected(self):
        plan = self.plan()
        labels = plan["services"]["conversation-api"]["required_labels"]
        for key in labels:
            actual = dict(labels)
            actual[key] = "wrong"
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "image_labels_changed"
            ):
                bundle.validate_built_image(
                    plan,
                    "conversation-api",
                    IMAGE,
                    {"Id": IMAGE, "Config": {"Labels": actual}},
                )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "image_labels_changed"
        ):
            bundle.validate_built_image(
                plan, "conversation-api", IMAGE, {"Id": IMAGE, "Config": []}
            )
        for reference in ("image:latest", "sha256:" + "B" * 64, True):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "image_id_invalid"
            ):
                bundle.validate_built_image(
                    plan, "conversation-api", reference, {}
                )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "image_identity_changed"
        ):
            bundle.validate_built_image(
                plan, "conversation-api", IMAGE, {"Id": "sha256:" + "c" * 64}
            )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "service_invalid"
        ):
            bundle.validate_built_image(plan, "scope-model", IMAGE, {})

    def test_tampered_plan_digests_flags_pins_and_numeric_types_rejected(self):
        for change in (
            lambda p: p.update(total_bytes=True),
            lambda p: p.update(schema_version=True),
            lambda p: p.update(images_built=True),
            lambda p: p.update(images_built=float("nan")),
            lambda p: p["services"]["web"].update(
                base_images=["python:latest"]
            ),
            lambda p: p["services"]["web"].update(source_sha256="c" * 64),
            lambda p: p["files"]["search/catalog/query.py"].update(size=True),
            lambda p: p["files"]["search/catalog/query.py"].update(mode=[]),
            lambda p: p.update(extra="not allowed"),
        ):
            plan = self.plan()
            change(plan)
            with self.assertRaises(bundle.SourceBundleError):
                bundle.validate_built_image(plan, "web", IMAGE, {})


class ImageEnvironmentParserTests(unittest.TestCase):
    def test_environment_values_stay_in_memory_and_digest_is_order_independent(
        self,
    ):
        entries = [
            "PATH=/usr/bin",
            "SOURCE_REVISION=" + REVISION,
            "EMPTY=",
            "VALUE_WITH_EQUAL=a=b",
        ]
        forward = bundle.parse_image_environment(entries)
        reverse = bundle.parse_image_environment(list(reversed(entries)))
        self.assertEqual(forward, reverse)
        self.assertEqual("", forward["EMPTY"])
        self.assertEqual("a=b", forward["VALUE_WITH_EQUAL"])
        self.assertEqual(
            private_io.canonical(forward), private_io.canonical(reverse)
        )
        self.assertEqual({}, bundle.parse_image_environment([]))

    def test_environment_types_keys_duplicates_and_control_values_rejected(
        self,
    ):
        for entries in (
            None,
            {},
            ("PATH=/usr/bin",),
            [True],
            ["missing-equal"],
            ["=empty-key"],
            ["1BAD=value"],
            ["BAD-KEY=value"],
            ["KEY=value\x00private"],
            ["KEY=value\nprivate"],
            ["KEY=value\rprivate"],
            ["KEY=\ud800"],
            ["KEY=first", "KEY=second"],
            ["X" * 65 + "=too-long-key"],
        ):
            with self.subTest(entries=type(entries)):
                with self.assertRaisesRegex(
                    bundle.SourceBundleError, "environment_invalid"
                ) as caught:
                    bundle.parse_image_environment(entries)
                self.assertNotIn("private", str(caught.exception))

    def test_environment_count_per_entry_bytes_and_total_limits(self):
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "environment_invalid"
        ):
            bundle.parse_image_environment(
                ["K" + str(index) + "=x" for index in range(129)]
            )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "environment_invalid"
        ):
            bundle.parse_image_environment(["KEY=" + "x" * 4096])
        with mock.patch.object(bundle, "MAX_ENVIRONMENT_ENTRY_BYTES", 10):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "environment_limit"
            ):
                bundle.parse_image_environment(["KEY=中文中文"])
        with mock.patch.object(bundle, "MAX_ENVIRONMENT_BYTES", 10):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "environment_limit"
            ):
                bundle.parse_image_environment(["FIRST=1", "SECOND=2"])


class SourceBundleStageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="depositar-source-context-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "checkout"
        self.repo.mkdir(mode=0o700)
        self.sources = fixture_sources()
        for path, raw in self.sources.items():
            destination = self.repo / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
        (self.repo / "search/catalog/query.py").chmod(0o755)
        self.git("init", "--quiet")
        self.git("add", ".")
        self.commit()
        self.revision = self.git("rev-parse", "HEAD").strip()
        self.destination = self.root / "staged"

    def git(self, *arguments):
        result = subprocess.run(
            ["git", "-C", str(self.repo), *arguments],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        return result.stdout

    def commit(self):
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@invalid",
            "commit",
            "--quiet",
            "-m",
            "Fixture",
        )

    def stage(self, runner=None):
        return bundle.stage_source_bundle(
            self.repo, self.revision, self.destination, runner=runner
        )

    def test_committed_plan_is_readonly_and_matches_staged_manifest(
        self,
    ):
        planned = bundle.committed_source_plan(self.repo, self.revision)
        self.assertFalse(self.destination.exists())
        self.assertEqual(planned, self.stage())
        again = bundle.committed_source_plan(self.repo, self.revision)
        self.assertEqual(planned, again)

    def test_historical_recipe_rejects_a_dictionary_unpack(self):
        with self.assertRaisesRegex(ValueError, "unpacks a dictionary"):
            bundle._recipe_value(ast.parse("{**other}", mode="eval").body, {})

    def test_historical_plan_reads_both_recipe_locations(self):
        recipes = Path(image_recipes.__file__).read_bytes()
        expected = {}
        for name in (
            "search/operations/deployment/source_bundle.py",
            image_recipes.RECIPE_PATH,
        ):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(recipes)
            self.git("add", ".")
            self.commit()
            revision = self.git("rev-parse", "HEAD").strip()
            expected[revision] = bundle.committed_source_plan(
                self.repo, revision
            )
        (self.repo / "README").write_text("Later revision\n")
        self.git("add", ".")
        self.commit()
        operator = self.git("rev-parse", "HEAD").strip()
        for revision, plan in expected.items():
            with self.subTest(revision=revision):
                self.assertEqual(
                    plan,
                    bundle.committed_source_plan(
                        self.repo, revision, operator_revision=operator
                    ),
                )

    def write_listed_recipes(self, location=image_recipes.RECIPE_PATH):
        """Write a revision that listed every input, and return its sets."""
        expected = {
            name: recipe["inputs"]
            for name, recipe in image_recipes.reviewed_recipes().items()
        }
        modules = {"search/listed/__init__.py", "search/listed/app.py"}
        expected["conversation-api"] = modules | {
            "dependencies/pyproject.toml",
            "dependencies/uv.lock",
            "scripts/ci/install-os-packages.sh",
            "scripts/ci/install_python_profile.py",
            "scripts/ci/os-packages/bookworm.packages",
        }
        files = dict.fromkeys(modules, "listed = True\n")
        files[location] = LISTED_RECIPES.read_text()
        for name, inputs in expected.items():
            ignore = image_recipes.RECIPES[name]["dockerfile"]
            files[ignore + ".dockerignore"] = "**\n" + "".join(
                f"!{path}\n" for path in sorted(inputs)
            )
        files["deploy/docker/api/Dockerfile.dockerignore"] = (
            "**\n!search/listed/*.py\n"
        )
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return expected

    def historical_plan(self):
        """Commit the files, then plan them from a newer checkout."""
        self.git("add", ".")
        self.commit()
        revision = self.git("rev-parse", "HEAD").strip()
        (self.repo / "README").write_text(f"After {revision}\n")
        self.git("add", ".")
        self.commit()
        return bundle.committed_source_plan(
            self.repo,
            revision,
            operator_revision=self.git("rev-parse", "HEAD").strip(),
        )

    def test_recipes_that_listed_every_input_stay_readable(self):
        for location in (
            "search/operations/deployment/source_bundle.py",
            image_recipes.RECIPE_PATH,
        ):
            with self.subTest(location=location):
                expected = self.write_listed_recipes(location)
                services = self.historical_plan()["services"]
                self.assertEqual(
                    {name: sorted(paths) for name, paths in expected.items()},
                    {
                        name: service["copy_inputs"]
                        for name, service in services.items()
                    },
                )

    def test_listed_recipes_keep_their_own_input_checks(self):
        ignore = "deploy/docker/api/Dockerfile.dockerignore"
        for path, diagnostic in (
            ("search/listed/unlisted.py", "unreviewed_copy_input"),
            (ignore, "recipe_unreviewed"),
        ):
            with self.subTest(path=path):
                self.write_listed_recipes()
                with (self.repo / path).open("a") as file:
                    file.write("# changed\n")
                with self.assertRaisesRegex(
                    bundle.SourceBundleError, diagnostic
                ):
                    self.historical_plan()
                self.git("rm", "--quiet", path)

    def test_historical_recipe_rejects_dictionary_unpacking(self):
        path = self.repo / image_recipes.RECIPE_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("PRESET = {}\nRECIPES = {**PRESET}\n")
        self.git("add", ".")
        self.commit()
        revision = self.git("rev-parse", "HEAD").strip()
        (self.repo / "README").write_text("Operator fixture\n")
        self.git("add", ".")
        self.commit()
        operator = self.git("rev-parse", "HEAD").strip()
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "historical_recipes_invalid"
        ):
            bundle.committed_source_plan(
                self.repo, revision, operator_revision=operator
            )

    def test_committed_plan_rejects_dirty_or_different_revision(
        self,
    ):
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "revision_changed"
        ):
            bundle.committed_source_plan(self.repo, "b" * 40)
        (self.repo / "search/api/conversation/app.py").write_text(
            "dirty source\n"
        )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "clean_revision_required"
        ):
            bundle.committed_source_plan(self.repo, self.revision)
        self.assertFalse(self.destination.exists())

    def test_operator_checkout_refuses_a_newer_target(self):
        self.git("checkout", "--detach", self.revision)
        (self.repo / "search/catalog/query.py").write_text("other bytes\n")
        self.git("add", ".")
        self.commit()
        target = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "--detach", self.revision)
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "revision_not_ancestor"
        ):
            bundle.committed_source_plan(
                self.repo, target, operator_revision=self.revision
            )

    def test_real_git_context_manifest_modes_and_exact_closure(self):
        (self.repo / ".env.private").write_text(
            "must not enter build context\n"
        )
        commands = []

        def runner(argv, *, timeout):
            commands.append(argv)
            return bundle._runner(argv, timeout=timeout)

        plan = self.stage(runner)
        context = self.destination / "context"
        self.assertEqual(
            {"context", "manifest.json"},
            {path.name for path in self.destination.iterdir()},
        )
        self.assertEqual(0o700, self.destination.stat().st_mode & 0o777)
        self.assertEqual(0o700, context.stat().st_mode & 0o777)
        self.assertEqual(
            0o600, (self.destination / "manifest.json").stat().st_mode & 0o777
        )
        self.assertEqual(
            0o755, (context / "search/api").stat().st_mode & 0o777
        )
        self.assertEqual(
            0o755, (context / "search/catalog/query.py").stat().st_mode & 0o777
        )
        self.assertEqual(
            0o644,
            (context / "search/api/conversation/app.py").stat().st_mode
            & 0o777,
        )
        self.assertEqual(
            set(self.sources),
            {
                str(path.relative_to(context))
                for path in context.rglob("*")
                if path.is_file()
            },
        )
        self.assertEqual(
            plan, json.loads((self.destination / "manifest.json").read_text())
        )
        for path, raw in self.sources.items():
            self.assertEqual(raw, (context / path).read_bytes())
        self.assertTrue(all(command[0] == "git" for command in commands))
        self.assertTrue(
            all(command[1] == "--no-replace-objects" for command in commands)
        )
        self.assertEqual(
            4, sum("rev-parse" in command for command in commands)
        )

    def test_existing_or_partial_roots_never_overwritten_or_removed(self):
        self.destination.mkdir(mode=0o700)
        marker = self.destination / "evidence"
        marker.write_bytes(b"preserve\n")
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "staging_failed"
        ):
            self.stage()
        self.assertEqual(b"preserve\n", marker.read_bytes())
        self.assertEqual(
            {"evidence"}, {path.name for path in self.destination.iterdir()}
        )

    def test_restrictive_umask_does_not_break_nonroot_copy_modes(self):
        previous = os.umask(0o077)
        try:
            self.stage()
        finally:
            os.umask(previous)
        context = self.destination / "context"
        self.assertEqual(0o700, context.stat().st_mode & 0o777)
        self.assertEqual(
            0o755, (context / "search/api").stat().st_mode & 0o777
        )
        self.assertEqual(
            0o644,
            (context / "search/api/conversation/app.py").stat().st_mode
            & 0o777,
        )
        self.assertEqual(
            0o755, (context / "search/catalog/query.py").stat().st_mode & 0o777
        )

    def test_parent_mode_and_symlink_roots_are_rejected(self):
        self.root.chmod(0o755)
        try:
            with self.assertRaises(ValueError):
                self.stage()
        finally:
            self.root.chmod(0o700)
        self.destination.symlink_to(self.repo, target_is_directory=True)
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "host_path_invalid"
        ):
            self.stage()
        self.assertTrue(self.destination.is_symlink())

    def test_dirty_untracked_or_wrong_revision_source_blocks_staging(
        self,
    ):
        (self.repo / "search/api/conversation/app.py").write_text(
            "dirty source\n"
        )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "clean_revision_required"
        ):
            self.stage()
        self.assertFalse(self.destination.exists())
        (self.repo / "search/api/conversation/app.py").write_bytes(
            self.sources["search/api/conversation/app.py"]
        )
        (self.repo / "search/new-untracked.py").write_text(
            "source not committed\n"
        )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "clean_revision_required"
        ):
            self.stage()
        (self.repo / "search/new-untracked.py").unlink()
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "revision_changed"
        ):
            bundle.stage_source_bundle(self.repo, REVISION, self.destination)

    def test_replace_refs_cannot_seal_a_different_tree_under_the_same_revision(
        self,
    ):
        # Normal Git presents replacement B as commit A, and
        # core.filemode=false
        # makes the original working-file mode irrelevant. Every source read,
        # including the shared clean guard, must bypass refs/replace.
        self.git("config", "core.filemode", "false")
        self.git(
            "update-index", "--chmod=+x", "search/api/conversation/app.py"
        )
        self.commit()
        replacement = self.git("rev-parse", "HEAD").strip()
        self.git("replace", self.revision, replacement)
        self.git("update-ref", "HEAD", self.revision)
        self.assertEqual("", self.git("status", "--porcelain", "--", "search"))
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "clean_revision_required"
        ):
            self.stage()
        self.assertFalse(self.destination.exists())
        # Restoring the original literal index permits staging A even while its
        # unused replacement ref still exists; A's 0644 mode is not B's 0755.
        self.git("--no-replace-objects", "read-tree", self.revision)
        plan = self.stage()
        self.assertEqual(
            "100644", plan["files"]["search/api/conversation/app.py"]["mode"]
        )
        self.assertEqual(
            0o644,
            (self.destination / "context/search/api/conversation/app.py")
            .stat()
            .st_mode
            & 0o777,
        )

    def test_staged_source_change_retains_partial_evidence_only(
        self,
    ):
        real_write = bundle._write_source
        changed = False

        def change_after_write(*arguments):
            nonlocal changed
            real_write(*arguments)
            if not changed:
                changed = True
                (self.repo / "search/api/conversation/app.py").write_text(
                    "changed during stage\n"
                )

        with mock.patch.object(
            bundle, "_write_source", side_effect=change_after_write
        ):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "clean_revision_required"
            ):
                self.stage()
        self.assertTrue((self.destination / "context").is_dir())
        self.assertFalse((self.destination / "manifest.json").exists())

    def test_poststage_file_and_extra_closure_tampering_are_rejected(self):
        real_write = bundle._write_source
        count = 0

        def add_unexpected_file(*arguments):
            nonlocal count
            real_write(*arguments)
            count += 1
            if count == 1:
                (self.destination / "context/extra-private.txt").write_text(
                    "not allowed\n"
                )

        with mock.patch.object(
            bundle, "_write_source", side_effect=add_unexpected_file
        ):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "staged_closure_changed"
            ):
                self.stage()
        self.assertTrue(
            (self.destination / "context/extra-private.txt").exists()
        )
        self.assertFalse((self.destination / "manifest.json").exists())

    def test_stage_verification_detects_source_bytes_mode_and_link_replacement(
        self,
    ):
        real_verify = bundle._verify_context
        target = self.destination / "context/search/api/conversation/app.py"

        def change_before_verify(*arguments, **keywords):
            target.write_bytes(b"unexpected copied bytes\n")
            return real_verify(*arguments, **keywords)

        with mock.patch.object(
            bundle, "_verify_context", side_effect=change_before_verify
        ):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "staged_source_changed"
            ):
                self.stage()
        self.assertFalse((self.destination / "manifest.json").exists())
        self.assertTrue(target.exists())

        context = self.destination / "context"
        descriptor = private_io.open_directory(context)
        try:
            tree = fixture_tree(self.sources)
            tree["search/catalog/query.py"]["mode"] = "100755"
            records = bundle.plan_source_bundle(
                self.revision, tree, self.sources
            )["files"]
            target.write_bytes(self.sources["search/api/conversation/app.py"])
            target.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "file_unsafe"):
                bundle._verify_context(descriptor, records)
            target.chmod(0o644)
            # A second link outside the context leaves its exact name closure
            # unchanged, but still invalidates the single-link source proof.
            os.link(target, self.root / "source-hardlink")
            with self.assertRaisesRegex(ValueError, "file_unsafe"):
                bundle._verify_context(descriptor, records)
        finally:
            os.close(descriptor)

    def test_partial_write_failure_closes_all_acquired_directory_fds(self):
        descriptors, written = [], []
        real_parent = private_io.open_directory
        real_child = private_io.open_child_directory
        real_write = bundle._write_source

        def open_parent(*arguments, **keywords):
            descriptor = real_parent(*arguments, **keywords)
            descriptors.append(descriptor)
            return descriptor

        def open_child(*arguments, **keywords):
            descriptor = real_child(*arguments, **keywords)
            descriptors.append(descriptor)
            return descriptor

        def fail_after_first_write(*arguments):
            if written:
                raise OSError("PRIVATE_WRITE_SENTINEL")
            real_write(*arguments)
            written.append(arguments[1])

        with (
            mock.patch.object(
                private_io, "open_directory", side_effect=open_parent
            ),
            mock.patch.object(
                private_io, "open_child_directory", side_effect=open_child
            ),
            mock.patch.object(
                bundle, "_write_source", side_effect=fail_after_first_write
            ),
            self.assertRaisesRegex(
                bundle.SourceBundleError, "^source_bundle_staging_failed$"
            ) as caught,
        ):
            self.stage()

        # Check closed descriptors before any later IO can reuse their numbers.
        for descriptor in descriptors:
            with self.assertRaises(OSError) as closed:
                os.fstat(descriptor)
            self.assertEqual(errno.EBADF, closed.exception.errno)
        first_path, second_path = map(Path, sorted(self.sources)[:2])
        parents = set(first_path.parents) | set(second_path.parents)
        self.assertEqual(2 + len(parents), len(descriptors))
        self.assertEqual(len(descriptors), len(set(descriptors)))
        self.assertEqual(1, len(written))
        context = self.destination / "context"
        first = context / sorted(self.sources)[0]
        self.assertEqual(
            [first], [path for path in context.rglob("*") if path.is_file()]
        )
        self.assertEqual(
            self.sources[str(first.relative_to(context))], first.read_bytes()
        )
        self.assertFalse((self.destination / "manifest.json").exists())
        self.assertNotIn("PRIVATE_WRITE_SENTINEL", str(caught.exception))

    def test_postmanifest_source_tamper_preserves_failed_stage_evidence(self):
        real_write = private_io.write_json
        manifest = self.destination / "manifest.json"
        relative = "search/api/conversation/app.py"
        target = self.destination / "context" / relative
        published = []

        def tamper_after_manifest(parent_fd, name, value, **keywords):
            real_write(parent_fd, name, value, **keywords)
            self.assertEqual("manifest.json", name)
            self.assertEqual(
                private_io.canonical(value), manifest.read_bytes()
            )
            self.assertEqual(self.sources[relative], target.read_bytes())
            published.append(value)
            target.write_bytes(b"tampered after manifest publication\n")

        with (
            mock.patch.object(
                private_io, "write_json", side_effect=tamper_after_manifest
            ),
            self.assertRaisesRegex(
                bundle.SourceBundleError,
                "^source_bundle_staged_source_changed$",
            ),
        ):
            self.stage()

        self.assertEqual(1, len(published))
        self.assertEqual(
            private_io.canonical(published[0]), manifest.read_bytes()
        )
        self.assertEqual(self.revision, published[0]["revision"])
        self.assertEqual(
            b"tampered after manifest publication\n", target.read_bytes()
        )

    def test_git_runner_errors_and_output_limits_do_not_leak_private_stderr(
        self,
    ):
        def failed(argv, *, timeout):
            return subprocess.CompletedProcess(
                argv, 1, b"", b"private credentials must never appear"
            )

        with self.assertRaisesRegex(
            bundle.SourceBundleError, "clean_revision_required"
        ) as caught:
            self.stage(failed)
        self.assertNotIn("credentials", str(caught.exception))
        self.assertFalse(self.destination.exists())
        git = bundle._Git(
            self.repo,
            lambda argv, **kwargs: subprocess.CompletedProcess(
                argv, 0, b"x" * 11, b""
            ),
        )
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "git_output_limit"
        ):
            git.raw(["git"], max_bytes=10)


class ArchivedSourceTests(unittest.TestCase):
    def test_missing_archived_file_stream_does_not_verify(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.py"
            path.write_text("value = 1\n")
            archive = root / ".source.tar"
            with tarfile.open(
                archive, "w", pax_headers={"comment": REVISION}
            ) as writer:
                writer.add(path, arcname=path.name)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()

            self.assertTrue(
                source_identity.verify_archive_revision(root, REVISION, digest)
            )
            with mock.patch.object(
                tarfile.TarFile, "extractfile", return_value=None
            ):
                self.assertFalse(
                    source_identity.verify_archive_revision(
                        root, REVISION, digest
                    )
                )


class BoundedSourceGitRunnerTests(unittest.TestCase):
    def test_binary_output_and_nonzero_exit_keep_completed_process_contract(
        self,
    ):
        argv = [
            sys.executable,
            "-c",
            "import os; os.write(1, bytes([0,255,10])); "
            "os.write(2, bytes([128,0])); raise SystemExit(7)",
        ]
        result = bundle._runner(argv, timeout=2)
        self.assertIsInstance(result, subprocess.CompletedProcess)
        self.assertIs(result.args, argv)
        self.assertEqual(7, result.returncode)
        self.assertEqual(b"\x00\xff\n", result.stdout)
        self.assertEqual(b"\x80\x00", result.stderr)

    def test_pipe_cap_counts_stdout_and_stderr_together(self):
        argv = [
            sys.executable,
            "-c",
            "import os; os.write(1,b'abcd'); os.write(2,b'efgh')",
        ]
        with mock.patch.object(bundle, "MAX_GIT_OUTPUT_BYTES", 8):
            result = bundle._runner(argv, timeout=2)
        self.assertEqual((b"abcd", b"efgh"), (result.stdout, result.stderr))
        with (
            mock.patch.object(bundle, "MAX_GIT_OUTPUT_BYTES", 7),
            self.assertRaisesRegex(
                bundle.SourceBundleError, "^source_bundle_git_output_limit$"
            ),
        ):
            bundle._runner(argv, timeout=2)

    def test_eof_before_leader_exit_keeps_direct_and_git_wait_error_policy(
        self,
    ):
        original_popen = subprocess.Popen
        argv = [
            sys.executable,
            "-c",
            "import os,time; os.close(1); os.close(2); time.sleep(10)",
        ]
        for through_git in (False, True):
            created = []

            def spawn(*args, **kwargs):
                process = original_popen(*args, **kwargs)
                process.wait = mock.Mock(wraps=process.wait)
                created.append(process)
                return process

            with (
                self.subTest(through_git=through_git),
                mock.patch.object(
                    bundle.subprocess, "Popen", side_effect=spawn
                ),
            ):
                if through_git:
                    git = bundle._Git(
                        Path("/fixture"),
                        lambda _argv, **_kwargs: bundle._runner(
                            argv, timeout=1
                        ),
                    )
                    with self.assertRaisesRegex(
                        bundle.SourceBundleError, "^source_bundle_git_failed$"
                    ):
                        git.raw(["git", "--version"])
                else:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        bundle._runner(argv, timeout=1)
                self.assertEqual(1, len(created))
                process = created[0]
                # Prove EOF reached the final wait, rather than timing out
                # while
                # reading pipes and observing only the five-second cleanup
                # wait.
                self.assertLessEqual(
                    process.wait.call_args_list[0].kwargs["timeout"], 1
                )
                self.assertIsNotNone(process.returncode)
                self.assertTrue(process.stdout.closed)
                self.assertTrue(process.stderr.closed)

    def test_call_budget_includes_maximum_closure_and_all_staging_clean_checks(
        self,
    ):
        git = bundle._Git(
            Path("/fixture"),
            lambda argv, **kwargs: subprocess.CompletedProcess(
                argv, 0, b"ok", b""
            ),
        )
        for _ in range(bundle.MAX_SOURCE_FILES + 9):
            self.assertEqual(b"ok", git.raw(["git"]))
        self.assertEqual(b"ok", git.raw(["git"]))
        with self.assertRaisesRegex(
            bundle.SourceBundleError, "budget_exceeded"
        ):
            git.raw(["git"])

    def test_live_output_capture_stops_at_bound(self):
        with mock.patch.object(bundle, "MAX_GIT_OUTPUT_BYTES", 4096):
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "git_output_limit"
            ):
                bundle._runner(
                    [
                        sys.executable,
                        "-c",
                        "import os; os.write(1, b'x' * 65536)",
                    ],
                    timeout=2,
                )

    def test_live_timeout_stops_process_group(self):
        with self.assertRaisesRegex(bundle.SourceBundleError, "git_timeout"):
            bundle._runner(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                timeout=0.1,
            )

    def test_exited_leader_does_not_leave_child_holding_capture_pipe(self):
        program = (
            "import os, time; child = os.fork(); "
            "time.sleep(10) if child == 0 else os._exit(0)"
        )
        with mock.patch.object(bundle.os, "killpg", wraps=os.killpg) as kill:
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "git_timeout"
            ):
                bundle._runner([sys.executable, "-c", program], timeout=0.1)
        self.assertEqual(1, kill.call_count)

    def test_git_tree_duplicate_and_nonterminated_output_rejected(self):
        row = b"100644 blob " + b"a" * 40 + b"\tREADME.md\x00"
        for raw in (row + row, row[:-1]):
            git = bundle._Git(
                Path("/fixture"),
                lambda argv, **kwargs: subprocess.CompletedProcess(
                    argv, 0, raw, b""
                ),
            )
            with self.assertRaisesRegex(
                bundle.SourceBundleError, "git_tree_invalid"
            ):
                git.tree(REVISION)


if __name__ == "__main__":
    unittest.main()
