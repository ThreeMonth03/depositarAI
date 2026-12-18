"""Check repository Dockerfile ownership and Dependabot coverage."""

import re
import subprocess
import unittest
from collections import Counter
from pathlib import Path

import yaml

from search.operations import dockerfile

ROOT = Path(__file__).resolve().parents[3]

FRONTEND = "# syntax=docker/dockerfile:"
SYNTAX = re.compile(rf"{FRONTEND}1\.\d+\.\d+@sha256:[0-9a-f]{{64}}")
BASE_LINE = re.compile(
    rf"FROM ({dockerfile.PIN.pattern}) AS [a-z0-9][a-z0-9.-]*-base"
)
PIN_LITERAL = re.compile(
    dockerfile.PIN.pattern.replace("@sha256:", r"""@sha256:(?:["']\s+["'])?""")
)
FINAL_USER = re.compile(r"[1-9][0-9]*(?::[0-9]+)?")
FROZEN_DOCKERFILE = Path("deploy/docker/opensearch/Dockerfile")  # #910
# Existing chart-owned UIDs. Adding USER would change the product image config.
CHART_USER = {
    Path("deploy/docker/ollama/Dockerfile"),
    Path("deploy/docker/redis/Dockerfile"),
}
# Remove entries and lower limits in phase 4 as shell is moved into files.
HEREDOC_LIMITS = {
    Path("deploy/docker/extractor/Dockerfile"): {
        (
            "--mount=type=bind,from=extractor-jar-cache,"
            "target=/jar-cache <<'SH'"
        ): (50,),
    },
}
# Frozen catalog files (#910), independently pinned runtimes and historical
# receipt references. Each limit bounds the matching literals in that file.
PIN_EXCEPTIONS = {
    FROZEN_DOCKERFILE: 1,
    Path("deploy/env/catalog.env.example"): 2,
    Path("scripts/bootstrap-catalog.sh"): 1,
    Path("scripts/validate_catalog_compose.py"): 2,
    Path("search/catalog/embedding.py"): 1,
    Path("search/operations/catalog/backend.py"): 1,
    Path("deploy/charts/observability/values.yaml"): 1,
    Path("deploy/edge-tls/native.compose.json"): 1,
    Path("deploy/edge-tls/vm.compose.json"): 1,
    Path("search/operations/deployment/edge_tls.py"): 1,
    Path("search/operations/deployment/redis_session_assets.py"): 1,
    Path("search/operations/documents/extractor.py"): 1,
    Path("search/operations/image_recipes.py"): 1,
    Path("tests/unit/operations/documents/test_batches.py"): 1,
}


def tracked_paths(*patterns):
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *patterns], cwd=ROOT
    )
    return [Path(path) for path in paths.decode().split("\0") if path]


def dockerfiles():
    return tracked_paths(
        ":(glob)**/Dockerfile",
        ":(glob)**/*.Dockerfile",
        ":(glob)**/Dockerfile.*",
        ":(exclude,glob)**/*.dockerignore",
    )


def _final_user(source, rows):
    stages = {stage.line: stage for stage in dockerfile.from_stages(source)}
    user = ""
    users = {}
    alias = ""
    for row in rows:
        if row.command == "FROM":
            if alias:
                users[alias] = user
            image, alias, _ = stages[row.number]
            user = users.get(image.lower(), "")
        elif row.command == "USER":
            user = row.arguments
    return user


def _base_outside_from(source):
    other_lines = "\n".join(
        line
        for line in source.splitlines()
        if not SYNTAX.fullmatch(line) and not BASE_LINE.fullmatch(line)
    )
    return PIN_LITERAL.search(other_lines) is not None


def _long_heredoc(path, rows):
    limits = dict(HEREDOC_LIMITS.get(path, {}))
    for row in rows:
        lengths = tuple(length for length in row.heredocs if length > 5)
        if row.command != "RUN" or not lengths:
            continue
        limit = limits.pop(row.arguments, ())
        if len(lengths) > len(limit) or any(
            length > maximum
            for length, maximum in zip(lengths, limit, strict=False)
        ):
            return True
    return False


def violations(path, source):
    rows = tuple(dockerfile.instructions(source))
    diagnostics = set()
    if path != FROZEN_DOCKERFILE:
        syntax, check = (source.splitlines() + ["", ""])[:2]
        if not SYNTAX.fullmatch(syntax) or check != "# check=error=true":
            diagnostics.add("pinned frontend and error=true required")
        if _base_outside_from(source):
            diagnostics.add("base outside literal FROM")
        try:
            dockerfile.external_stages(source)
        except ValueError:
            diagnostics.add("invalid base or stage")
    user = _final_user(source, rows)
    if (user or path not in CHART_USER) and not FINAL_USER.fullmatch(user):
        diagnostics.add("final USER must be numeric and non-root")
    if _long_heredoc(path, rows):
        diagnostics.add("RUN heredoc exceeds five lines")
    return diagnostics


def _repository(pin):
    return (
        pin.group("repository")
        .removeprefix("docker.io/")
        .removeprefix("mirror.gcr.io/")
        .removeprefix("library/")
    )


class DockerfilePolicyTests(unittest.TestCase):
    def test_dependabot_covers_every_dockerfile_directory(self):
        settings = yaml.safe_load(
            (ROOT / ".github/dependabot.yml").read_text()
        )
        (docker,) = (
            update
            for update in settings["updates"]
            if update["package-ecosystem"] == "docker"
        )
        expected = {
            "/" if file.parent == Path(".") else "/" + file.parent.as_posix()
            for file in dockerfiles()
        }
        self.assertCountEqual(docker["directories"], expected)

    def test_dockerfiles_follow_the_template(self):
        for path in dockerfiles():
            with self.subTest(path=path):
                self.assertEqual(
                    violations(path, (ROOT / path).read_text()), set()
                )

    def test_pin_literals_outside_dockerfiles_are_registered(self):
        files = set(dockerfiles()) - {FROZEN_DOCKERFILE}
        repositories = {
            _repository(match)
            for path in files
            for line in (ROOT / path).read_text().splitlines()
            if (match := BASE_LINE.fullmatch(line))
        }
        paths = (
            subprocess.check_output(
                ["git", "grep", "-Ilz", "-F", "@sha256:", "--"], cwd=ROOT
            )
            .decode()
            .split("\0")
        )
        for path in {Path(path) for path in paths if path} - files:
            with self.subTest(path=path):
                source = (ROOT / path).read_text(errors="replace")
                count = Counter(
                    _repository(pin) for pin in PIN_LITERAL.finditer(source)
                )
                self.assertLessEqual(
                    sum(count[repo] for repo in repositories),
                    PIN_EXCEPTIONS.get(path, 0),
                )

    def test_template_policy_rejects_regressions(self):
        path = Path("fixture/Dockerfile")
        pin = "example.test/image:v1@sha256:" + "a" * 64
        syntax = f"{FRONTEND}1.18.0@sha256:" + "b" * 64
        good = (
            f"{syntax}\n# check=error=true\n"
            f"FROM {pin} AS fixture-base\nUSER 1000\n"
        )
        self.assertEqual(violations(path, good), set())
        for source, diagnostic in (
            (good + f"ARG BASE={pin}\n", "base outside literal FROM"),
            (
                good.replace(syntax, syntax.split("@")[0]),
                "pinned frontend and error=true required",
            ),
            (good + "USER 0:0\n", "final USER must be numeric and non-root"),
            (
                good + "RUN <<'END'\n" + "echo hi\n" * 6 + "END\n",
                "RUN heredoc exceeds five lines",
            ),
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertIn(diagnostic, violations(path, source))
