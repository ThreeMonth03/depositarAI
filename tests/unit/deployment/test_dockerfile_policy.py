"""Check repository Dockerfile ownership and Dependabot coverage."""

import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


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
