"""Exercise Dockerfile discovery and the style rules."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.ci.source import dockerfile_style as style

DOCKERFILE = Path("deploy/docker/fixture/Dockerfile")
VALID = (
    f"{style.FRONTEND}1.18.0@sha256:" + "a" * 64 + "\n# check=error=true\n"
    "FROM example.test/image:v1@sha256:" + "b" * 64 + " AS fixture-base\n"
    "USER 1000\n"
)


class DockerfileStyleTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.repo / DOCKERFILE
        self.file.parent.mkdir(parents=True)
        self.file.write_text(VALID)
        style.git(self.repo, "init", "-q")
        style.git(self.repo, "add", ".")
        self.lint = self.enterContext(patch.object(style, "run"))
        self.lint.return_value.stdout = "[]"

    def test_hadolint_finding_fails(self):
        self.lint.return_value.stdout = json.dumps(
            [{"code": "DL3002", "line": 4, "message": "Last USER is root"}]
        )
        self.assertEqual(
            style.check(self.repo),
            [f"{DOCKERFILE}: DL3002: line 4: Last USER is root"],
        )

    def test_template_finding_fails(self):
        self.assertEqual(style.check(self.repo), [])
        self.file.write_text(VALID.replace("USER 1000", "USER root"))
        (error,) = style.check(self.repo)
        self.assertIn("final-user", error)

    def test_non_ascii_run_flag_text_is_rejected(self):
        for value in ("caf\u00e9", "a\u0085b", "a\u00a0b"):
            with self.subTest(value=value):
                source = VALID + f"RUN --mount=target=/input,id={value} true\n"
                ((rule, message),) = style.template_findings(source)
                self.assertEqual(rule, "run-mount-source")
                self.assertIn("dockerfile_run_flag_invalid", message)
        self.assertEqual(
            list(style.template_findings(VALID + "RUN echo caf\u00e9\n")), []
        )

    def test_an_invalid_base_does_not_hide_a_mount_finding(self):
        source = VALID.replace(VALID.splitlines()[2], "FROM ${BASE}")
        source += "RUN --mount=from=example.test/input:v1,target=/in true\n"
        rules = [rule for rule, _ in style.template_findings(source)]
        self.assertEqual(rules, ["base-stage", "run-mount-source"])

    def test_uncovered_dockerfile_fails_even_if_valid(self):
        outside = self.repo / "fixture.Dockerfile"
        outside.write_text(VALID)
        style.git(self.repo, "add", outside.name)
        errors = style.check(self.repo)
        self.assertIn(outside.name, errors[0])
        self.assertIn("under deploy/docker", errors[0])
        self.lint.assert_not_called()

    def test_template_rules_report_regressions(self):
        source = VALID + "RUN <<'END'\n" + "echo hi\n" * 6 + "END\n"
        source = source.replace("# check=error=true", "FROM invalid")
        source += "ARG BASE=example.test/image:v2@sha256:" + "c" * 64 + "\n"
        self.assertEqual(
            {rule for rule, _ in style.template_findings(source)},
            {"frontend", "base-outside-from", "base-stage", "run-heredoc"},
        )
