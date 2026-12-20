"""Check repository Dockerfile ownership and Dependabot coverage."""

import subprocess
import unittest
from collections import Counter
from pathlib import Path

import yaml

from scripts.ci import dockerfile_style

ROOT = Path(__file__).resolve().parents[3]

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
    Path("deploy/edge-tls/native.compose.json"): 1,
    Path("deploy/edge-tls/vm.compose.json"): 1,
    Path("search/operations/deployment/edge_tls.py"): 1,
    Path("search/operations/deployment/redis_session_assets.py"): 1,
    Path("search/operations/documents/extractor.py"): 1,
    Path("search/operations/image_recipes.py"): 1,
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
