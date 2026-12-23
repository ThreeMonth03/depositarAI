"""Check Dependabot coverage and the dependency version gates."""

import json
import os
import subprocess
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path, PurePosixPath
from unittest.mock import Mock, patch

import yaml

from depositarai.operations.shared.paths import repository_root
from scripts.ci.source import (
    dependency_versions,
    exception_lifecycle,
    exception_registry,
    tool_policy,
)

TODAY = date(2026, 12, 18)


def python_lock(*versions):
    return "\n".join(
        f'[[package]]\nname = "example"\nversion = "{version}"\n'
        for version in versions
    )


class DependabotCoverageTests(unittest.TestCase):
    def test_tracked_manifests_have_an_update_directory(self):
        root = repository_root()
        config = yaml.safe_load((root / ".github/dependabot.yml").read_text())
        directories = {}
        for update in config["updates"]:
            ecosystem = update["package-ecosystem"]
            paths = update.get("directories", [update.get("directory")])
            directories.setdefault(ecosystem, set()).update(paths)

        ecosystems = {
            "action.yml": "github-actions",
            "action.yaml": "github-actions",
            "package-lock.json": "npm",
        }
        pathspecs = [f":(glob)**/{name}" for name in ecosystems]
        tracked = subprocess.check_output(
            ["git", "ls-files", "-z", "--", *pathspecs],
            cwd=root,
            timeout=10,
        )
        missing = []
        for name in os.fsdecode(tracked).split("\0"):
            if not name:
                continue
            manifest = PurePosixPath(name)
            ecosystem = ecosystems[manifest.name]
            directory = str(PurePosixPath("/") / manifest.parent)
            if directory not in directories.get(ecosystem, set()):
                missing.append(f"{ecosystem}: {manifest}")
        self.assertFalse(
            missing, "Missing Dependabot coverage: " + ", ".join(missing)
        )

    def test_dependabot_leaves_checked_base_copies_alone(self):
        # A base version that another file must repeat cannot pass a
        # Dependabot pull request, because Dependabot edits only Dockerfiles.
        root = repository_root()
        config = yaml.safe_load((root / ".github/dependabot.yml").read_text())
        (docker,) = (
            update
            for update in config["updates"]
            if update["package-ecosystem"] == "docker"
        )
        versions = {
            f"version-update:semver-{level}"
            for level in ("major", "minor", "patch")
        }
        ignored = {
            entry["dependency-name"]
            for entry in docker.get("ignore", [])
            if versions <= set(entry.get("update-types", []))
        }

        def dependabot_name(image):
            name = image.split("@", 1)[0].rsplit(":", 1)[0]
            first, _, rest = name.partition("/")
            return rest if rest and ("." in first or ":" in first) else name

        checked = set()
        for path in root.glob("deploy/docker/*/Dockerfile"):
            for match in tool_policy.DOCKER_RUNTIME.finditer(path.read_text()):
                image = match.group(0).split()[-1]
                checked.add(dependabot_name(image))
        checked.add("ubuntu")  # tools.env installs Docker packages for 24.04.
        for path in root.glob("deploy/edge-tls/*.compose.json"):
            for service in json.loads(path.read_text())["services"].values():
                checked.add(dependabot_name(service["image"]))
        self.assertTrue(checked)
        self.assertFalse(
            sorted(checked - ignored),
            "Dependabot would bump base versions that another file pins",
        )


class DependencyVersionTests(unittest.TestCase):
    def test_chromium_is_the_build_of_the_installed_playwright(self):
        # With only a new revision, the old archive would pass as the new one.
        packages = Path(os.environ["CI_ENV"], "npm/web/node_modules")
        listed = (packages / "playwright-core/browsers.json").read_text()
        (chromium,) = (
            browser
            for browser in json.loads(listed)["browsers"]
            if browser["name"] == "chromium-headless-shell"
        )
        tools = repository_root() / "scripts/ci/install/tools.env"
        pins = tools.read_text().splitlines()
        self.assertIn(f"chromium_version={chromium['browserVersion']}", pins)
        self.assertIn(f"chromium_revision={chromium['revision']}", pins)

    def test_python_fork_requires_exact_unexpired_registration(self):
        repo = Mock(spec=exception_registry.Repository)
        repo.text.return_value = python_lock("1.0", "2.0")
        reviews = {}
        source = exception_registry.Source(
            "python-version-forks",
            dependency_versions.PYTHON_LOCK,
            exception_registry.TEMPORARY,
            913,
            reviews=reviews,
        )

        def entries(day=TODAY):
            run = exception_registry.Run(repo, day)
            return list(exception_lifecycle.python_fork_entries(run, source))

        with self.assertRaisesRegex(
            ValueError, "unregistered Python fork example"
        ):
            entries()

        reviews["example"] = {
            "versions": ["1.0", "2.0"],
            "issue": 913,
            "owner": "fixture-reviewer",
            "reason": "One runtime still requires the older version.",
            "reviewed": "2026-12-18",
            "expires": "2027-01-17",
        }
        self.assertEqual(
            [
                exception_registry.Entry(
                    "example (1.0, 2.0)", 913, date(2027, 1, 17)
                )
            ],
            entries(),
        )
        with self.assertRaisesRegex(ValueError, "expired acceptance"):
            entries(date(2027, 1, 18))

        repo.text.return_value = python_lock("1.0", "2.0", "3.0")
        with self.assertRaisesRegex(ValueError, "versions changed"):
            entries()

    def test_npm_forks_include_aliases_across_the_two_locks(self):
        repo = Mock(spec=exception_registry.Repository)
        repo.text.return_value = python_lock("1.0")
        sources = [
            exception_registry.Source(
                "python-version-forks",
                dependency_versions.PYTHON_LOCK,
                exception_registry.TEMPORARY,
                913,
            ),
            exception_registry.Source(
                "npm-version-forks", ".", exception_registry.POLICY, 913
            ),
        ]
        repo.read.side_effect = [
            b'{"packages":{"":{"version":"5.0.0"},'
            b'"node_modules/example":{"version":"1.0.0"}}}',
            b'{"packages":{"node_modules/renamed":{"name":"example",'
            b'"version":"2.0.0"},"node_modules/workspace":{"link":true}}}',
        ]

        output = StringIO()
        with (
            patch.object(
                exception_lifecycle, "load_sources", return_value=sources
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(
                0, exception_lifecycle.dependency_version_check(repo, None)
            )
        self.assertIn("example (1.0.0, 2.0.0): unreviewed", output.getvalue())
