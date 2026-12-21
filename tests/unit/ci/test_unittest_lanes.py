"""Check the import dependencies of suites run by plain unittest."""

import json
import re
import subprocess
import sys
import sysconfig
from importlib.metadata import packages_distributions

import pytest

from scripts.ci.ci_job import manifest
from scripts.ci.image_python_lock import canonical_name, lock_packages
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
ROOT = repository_root()
IMPORT_PROBE = ROOT / "tests/support/unittest_lane_imports.py"
PROOF_CALL = re.compile(
    r"(?<!\S)(?:-m scripts\.ci\.unittest_proof|/app/unittest_proof\.py)"
    r" ([a-z0-9-]+) ([^\n]+)"
)
TEST_NAME = re.compile(r"\b(?:search\.)?tests(?:\.\w+)+")
LINT_SUITES = {
    "tool-policy",
    "dependency-versions",
    "python-gates",
    "shellcheck-changed",
    "dockerfile-style",
    "yaml-lint",
    "lua-lint",
}
LOCK_GROUPS = {
    **dict.fromkeys(LINT_SUITES, ("lint", "lint-ci")),
    "embedded-programs": ("checkout", "typecheck"),
    "contribution-fixtures": ("checkout",),
    "k3s-fixtures": ("checkout",),
    "observability-chart": ("checkout",),
    "observability-pipeline": ("checkout",),
    "image-policy": ("checkout",),
    "inventory": (),
    "document-extractor": (),
    "runtime-tls": ("api",),
    "catalog-staging": ("api",),
    "shared-sessions": ("api", "web"),
    "session-checkpoint-write": ("api", "web"),
    "session-checkpoint-read": ("api", "web"),
}


def unittest_commands():
    paths = [
        ROOT / "Makefile",
        ROOT / "scripts/test-search-api.sh",
        ROOT / "scripts/ci/jobs.toml",
        *sorted((ROOT / "scripts/ci").glob("*.sh")),
    ]
    suites = {}
    for path in paths:
        for suite, arguments in PROOF_CALL.findall(
            path.read_text().replace("\\\n", " ")
        ):
            names = TEST_NAME.findall(arguments)
            assert names, f"{path} has no unittest targets for {suite}"
            suites.setdefault(suite, set()).update(names)
    return suites


def manifest_unittest_suites():
    jobs = manifest(ROOT)
    return {
        suite.removeprefix("unittest/")
        for job in jobs.values()
        for entry in (job, job.get("local", {}))
        for suite in entry.get("suites", [])
        if suite.startswith("unittest/")
    }


def test_unittest_lanes_import_with_their_dependencies():
    suites = unittest_commands()
    assert set(suites) == manifest_unittest_suites()
    suites["document-extractor"] = {
        "tests.integration.documents.test_extractor"
    }
    assert set(suites) == LOCK_GROUPS.keys()

    installed = packages_distributions()
    groups = {
        group: lock_packages(group, None)
        for group in set(LOCK_GROUPS.values())
    }
    package_paths = [sysconfig.get_path(key) for key in ("purelib", "platlib")]
    for suite, names in suites.items():
        lane_packages = set(groups[LOCK_GROUPS[suite]])
        # The inventory job uses Ubuntu's python3-yaml system package.
        if suite == "inventory":
            lane_packages = {"pyyaml"}
        available = {
            module
            for module, distributions in installed.items()
            if any(
                canonical_name(name) in lane_packages for name in distributions
            )
        }
        payload = json.dumps((package_paths, sorted(available), sorted(names)))
        # -I -S disables startup hooks and the default site packages.
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(IMPORT_PROBE), payload],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, (
            f"{suite}\n{result.stdout}{result.stderr}"
        )
