"""Exercise the Python gate and npm lockfile report with fixture locks."""

import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from unittest.mock import Mock, patch

from scripts.ci import dependency_versions, exception_lifecycle

TODAY = date(2026, 12, 18)


def python_lock(*versions):
    return "\n".join(
        f'[[package]]\nname = "example"\nversion = "{version}"\n'
        for version in versions
    )


class DependencyVersionTests(unittest.TestCase):
    def test_python_fork_requires_exact_unexpired_registration(self):
        repo = Mock(spec=exception_lifecycle.Repository)
        repo.text.return_value = python_lock("1.0", "2.0")
        reviews = {}
        source = exception_lifecycle.Source(
            "python-version-forks",
            dependency_versions.PYTHON_LOCK,
            exception_lifecycle.TEMPORARY,
            913,
            reviews=reviews,
        )

        def entries(day=TODAY):
            return list(
                exception_lifecycle.python_fork_entries(
                    repo, source, day, None, True
                )
            )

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
                exception_lifecycle.Entry(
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
        repo = Mock(spec=exception_lifecycle.Repository)
        repo.text.return_value = python_lock("1.0")
        sources = [
            exception_lifecycle.Source(
                "python-version-forks",
                dependency_versions.PYTHON_LOCK,
                exception_lifecycle.TEMPORARY,
                913,
            ),
            exception_lifecycle.Source(
                "npm-version-forks", ".", exception_lifecycle.POLICY, 913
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
