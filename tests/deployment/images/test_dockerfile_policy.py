"""Check the base images of the Dockerfiles, and how we read these files."""

import re
import subprocess
import unittest
from pathlib import Path

import yaml

from depositarai.operations import dockerfile
from depositarai.operations.dockerfile import Instruction, instructions
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
# These files name an image of a Dockerfile again, each for its own use.
PIN_COPIES = {
    "deploy/charts/observability/values.yaml",
    "deploy/edge-tls/vm.compose.json",
    "src/depositarai/operations/documents/extractor.py",
    "tests/operations/documents/test_batches.py",
}


def git(*command):
    return subprocess.check_output(["git", *command], cwd=ROOT, text=True)


def repositories(source):
    """List the image names of all pins, without their registry mirror."""
    joined = re.sub(r"""@sha256:["']\s+["']""", "@sha256:", source)
    return [
        re.sub(r"^((docker|mirror\.gcr)\.io/)?(library/)?", "", pin[1])
        for pin in dockerfile.PIN.finditer(joined)
    ]


class DockerfilePolicyTests(unittest.TestCase):
    def test_a_base_image_is_pinned_in_one_from_line(self):
        shipped = set()
        paths = git("ls-files", "deploy/docker/*Dockerfile").split()
        for path in paths:
            with self.subTest(path=path):
                source = (ROOT / path).read_text()
                stages = dockerfile.external_stages(source)
                dockerfile.check_run_mount_sources(source)
                names = repositories("\n".join(row.image for row in stages))
                syntax = "docker/dockerfile"
                self.assertCountEqual([syntax, *names], repositories(source))
                shipped.update(names)
        others = git("grep", "-Il", "@sha256:", "--", ".", ":!*Dockerfile")
        copies = [
            path
            for path in others.splitlines()
            for name in repositories((ROOT / path).read_text())
            if name in shipped
        ]
        self.assertCountEqual(PIN_COPIES, copies)

    def test_dependabot_covers_every_dockerfile(self):
        settings = (ROOT / ".github/dependabot.yml").read_text()
        (docker,) = (
            update
            for update in yaml.safe_load(settings)["updates"]
            if update["package-ecosystem"] == "docker"
        )
        paths = git("ls-files", "*Dockerfile").split()
        folders = [f"/{Path(path).parent}" for path in paths]
        self.assertCountEqual(docker["directories"], folders)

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
