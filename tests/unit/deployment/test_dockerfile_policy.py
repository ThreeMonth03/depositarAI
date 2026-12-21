"""Check repository Dockerfile ownership and Dependabot coverage."""

import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

import yaml

from scripts.ci import dockerfile_style
from search.operations.dockerfile import Instruction, instructions
from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration

ROOT = repository_root()

FROZEN_DOCKERFILE = Path("deploy/docker/opensearch/Dockerfile")  # #910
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
    Path("deploy/edge-tls/vm.compose.json"): 1,
    Path("search/operations/documents/extractor.py"): 1,
    Path("tests/unit/operations/documents/test_batches.py"): 1,
}


def _repository(pin):
    return (
        pin.group("repository")
        .removeprefix("docker.io/")
        .removeprefix("mirror.gcr.io/")
        .removeprefix("library/")
    )


class DockerfilePolicyTests(unittest.TestCase):
    def test_continuations_accept_trailing_spaces_and_tabs_on_every_row(self):
        source = "RUN \\ \t\n    echo \\\t \n    hello\nUSER 1000\n"
        self.assertEqual(
            list(instructions(source)),
            [
                Instruction(1, "RUN", "echo     hello", ()),
                Instruction(4, "USER", "1000", ()),
            ],
        )

    def test_heredoc_marker_must_start_a_quote_aware_word(self):
        command = "printf \"a <<'END' b\" label' <<INSIDE '"
        source = (
            f"RUN {command}\nRUN echo hello\nRUN <<-'END'\n\thello\n\tEND\n"
        )
        self.assertEqual(
            list(instructions(source)),
            [
                Instruction(1, "RUN", command, ()),
                Instruction(2, "RUN", "echo hello", ()),
                Instruction(3, "RUN", "<<-'END'", (1,)),
            ],
        )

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
            for file in dockerfile_style.dockerfiles(ROOT)
        }
        self.assertCountEqual(docker["directories"], expected)

    def test_pin_literals_outside_dockerfiles_are_registered(self):
        files = set(dockerfile_style.dockerfiles(ROOT)) - {FROZEN_DOCKERFILE}
        repositories = {
            _repository(match)
            for path in files
            for line in (ROOT / path).read_text().splitlines()
            if (match := dockerfile_style.BASE_LINE.fullmatch(line))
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
                    _repository(pin)
                    for pin in dockerfile_style.PIN_LITERAL.finditer(source)
                )
                self.assertLessEqual(
                    sum(count[repo] for repo in repositories),
                    PIN_EXCEPTIONS.get(path, 0),
                )
