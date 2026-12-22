"""Exercise Dockerfile discovery and the baseline against Git trees."""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.ci import dockerfile_style as style

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration

DOCKERFILE = Path("deploy/docker/fixture/Dockerfile")
VALID = (
    f"{style.FRONTEND}1.18.0@sha256:" + "a" * 64 + "\n# check=error=true\n"
    "FROM example.test/image:v1@sha256:" + "b" * 64 + " AS fixture-base\n"
    "USER 1000\n"
)
ROOT_USER = VALID.replace("USER 1000", "USER root")


class DockerfileStyleTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.repo / DOCKERFILE
        self.file.parent.mkdir(parents=True)
        self.file.write_text(VALID)
        style.git(self.repo, "init", "-q")
        self.commit()
        self.baseline = self.repo / style.BASELINE
        self.baseline.parent.mkdir(parents=True)
        self.baseline.write_text("[]\n")
        self.lint = self.enterContext(patch.object(style, "run"))
        self.lint.return_value.stdout = "[]"

    def commit(self):
        style.git(self.repo, "add", ".")
        style.git(
            self.repo,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-qm",
            "Fixture",
        )

    def record(self, source):
        ((key, _),) = style.scan(self.repo, [(DOCKERFILE, source)])
        self.baseline.write_text(json.dumps([[*key, 1]]) + "\n")

    def test_new_hadolint_finding_fails(self):
        self.lint.return_value.stdout = json.dumps(
            [{"code": "DL3002", "line": 4, "message": "Last USER is root"}]
        )
        self.assertIn("DL3002", "\n".join(style.check(self.repo, "HEAD")))

    def test_stale_finding_fails_after_fix(self):
        self.file.write_text(ROOT_USER)
        self.record(ROOT_USER)
        self.commit()
        self.file.write_text(VALID)
        self.assertIn(
            "remove stale final-user",
            "\n".join(style.check(self.repo, "HEAD")),
        )

    def test_baseline_cannot_grow(self):
        self.file.write_text(ROOT_USER)
        self.record(ROOT_USER)
        self.assertIn(
            "grew shrink-only", "\n".join(style.check(self.repo, "HEAD"))
        )

    def test_unchanged_baseline_passes(self):
        self.file.write_text(ROOT_USER)
        self.record(ROOT_USER)
        self.commit()
        self.assertEqual(style.check(self.repo, "HEAD"), [])

    def test_mount_source_is_checked_with_a_baselined_from_failure(self):
        source = VALID.replace(VALID.splitlines()[2], "FROM ${BASE}")
        self.file.write_text(source)
        self.record(source)
        self.commit()
        self.assertEqual(style.check(self.repo, "HEAD"), [])

        mount = "RUN --mount=from=example.test/input:v1,target=/input true\n"
        self.file.write_text(source + mount)
        (error,) = style.check(self.repo, "HEAD")
        self.assertIn("run-mount-source", error)

    def test_non_ascii_run_flag_text_is_rejected(self):
        for value in ("caf\u00e9", "a\u0085b", "a\u00a0b"):
            with self.subTest(value=value):
                source = VALID + f"RUN --mount=target=/input,id={value} true\n"
                ((rule, evidence, _),) = style.template_findings(source)
                self.assertEqual(rule, "run-mount-source")
                self.assertEqual(evidence[0], "dockerfile_run_flag_invalid")
        self.assertEqual(
            list(style.template_findings(VALID + "RUN echo caf\u00e9\n")), []
        )

    def test_uncovered_dockerfile_fails_even_if_valid(self):
        outside = self.repo / "fixture.Dockerfile"
        outside.write_text(VALID)
        style.git(self.repo, "add", outside.name)
        errors = style.check(self.repo, "HEAD")
        self.assertIn(outside.name, errors[0])
        self.assertIn("under deploy/docker", errors[0])
        self.lint.assert_not_called()

    def test_template_rules_report_regressions(self):
        source = VALID + "RUN <<'END'\n" + "echo hi\n" * 6 + "END\n"
        source = source.replace("# check=error=true", "FROM invalid")
        source += "ARG BASE=example.test/image:v2@sha256:" + "c" * 64 + "\n"
        self.assertEqual(
            {rule for rule, _, _ in style.template_findings(source)},
            {"frontend", "base-outside-from", "base-stage", "run-heredoc"},
        )
