"""Exercise the embedded-program detectors and shrink-only baseline."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.ci import programs_in_strings as programs

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.integration, pytest.mark.dedicated]

PYTHON = "\n".join(f"value_{n} = {n}" for n in range(6))
SHELL = "\n".join(f"echo fixture-{n}" for n in range(6))


def python_source(*values):
    return "\n".join(
        f"snippet_{n} = {value!r}" for n, value in enumerate(values)
    )


def baseline(snippet):
    return json.dumps(
        {
            "kind": "debt baseline",
            "tracking_issue": 913,
            "entries": [
                {
                    "path": snippet.path,
                    "kind": snippet.kind,
                    "sha256": snippet.key.sha256,
                    "count": 1,
                    "reason": "Existing fixture program.",
                }
            ],
        }
    ).encode()


class ProgramsInStringsTests(TestCase):
    def test_python_ast_uses_runtime_strings_and_ignores_data(self):
        source = python_source(
            PYTHON,
            SHELL,
            "select * from events\nwhere item_id = ?",
            '.items[] | select(.name == "fixture")',
            'rate(requests_total{status="ok"}[5m])',
            "\n".join("    null," for _ in range(6)).join(("[\n", "\n]")),
            "\n".join(PYTHON.splitlines()[:5]),
        )
        source = f"{PYTHON!r}\n" + source
        snippets = list(programs.python_strings("script.py", source))
        self.assertEqual(
            [(2, "python-string"), (3, "shell-string")],
            [(snippet.line, snippet.kind) for snippet in snippets],
        )

    def test_implicit_concatenation_and_formatting(self):
        parts = [f"{line}\n" for line in PYTHON.splitlines()]
        source = (
            "script = (\n" + "\n".join(repr(part) for part in parts) + "\n)"
        )
        formatted = "f" + repr(PYTHON.replace("= 0", "= {value}"))
        source += f"\nformatted = {formatted}\n"
        implicit, template = programs.python_strings("script.py", source)
        self.assertEqual(implicit.code, PYTHON)
        self.assertIn(programs.PLACEHOLDER, template.code)
        self.assertIn("value", template.parameters)

    def test_heredoc_operators_and_tab_stripping(self):
        lines = [
            "# cat <<EOF",
            'echo "cat <<EOF"',
            "cat <<<EOF",
            "shifted=$((value << SHIFT))",
            "python3 - \\",
            "  <<'CODE'",
            *PYTHON.splitlines(),
            "CODE",
            "bash <<-EOF",
            *("\t" + line for line in SHELL.splitlines()),
            "\tEOF",
            "cat <<EOF",
            "short data",
            "EOF",
        ]
        snippets = list(programs.shell_heredocs("script.sh", "\n".join(lines)))
        self.assertEqual(
            [("python", PYTHON), ("bash", SHELL)],
            [(snippet.language, snippet.code) for snippet in snippets],
        )

    def test_workflow_step_threshold_and_yaml_folding(self):
        lines = ["jobs:", "  verify:", "    steps:", "      - run: |"]
        lines.extend("          echo fixture" for _ in range(15))
        lines.append("      - run: >-")
        lines.extend("          echo fixture" for _ in range(16))
        source = "\n".join(lines) + "\n"
        (snippet,) = programs.github_blocks(
            ".github/workflows/test.yml", source
        )
        self.assertEqual(snippet.line, 20)
        self.assertEqual(snippet.code.count("\n"), 0)

    def test_composite_baseline_adopts_only_the_existing_program(self):
        path = programs.CHECKOUT_PROGRAM.path
        source = "\n".join(
            [
                "runs:",
                "  using: composite",
                "  steps:",
                "    - shell: bash",
                "      run: |",
                *(f"        echo fixture-{n}" for n in range(13)),
                "",
            ]
        )
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            programs.git(repo, "init", "--quiet")
            action = repo / path
            action.parent.mkdir(parents=True)
            action.write_text(source, encoding="utf-8")
            book = repo / programs.BASELINE
            book.parent.mkdir(parents=True)
            book.write_text(
                '{"kind":"debt baseline","tracking_issue":913,"entries":[]}',
                encoding="utf-8",
            )
            programs.git(repo, "add", ".")
            programs.git(
                repo,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "--quiet",
                "-m",
                "Base",
            )

            [snippet] = programs.inventory(repo)
            self.assertIn(
                "extract to a real file",
                programs.ratchet([snippet], {}, {})[0],
            )
            with patch.object(programs, "CHECKOUT_PROGRAM", snippet.key):
                listed = programs.read_baseline(baseline(snippet))
                previous = programs.inherited(repo, "HEAD", listed)
                self.assertEqual(
                    programs.ratchet([snippet], listed, previous), []
                )

                action.write_text(
                    source.replace("fixture-0", "changed"), encoding="utf-8"
                )
                [changed] = programs.inventory(repo)
                grown = programs.read_baseline(baseline(changed))
                for book in (listed, grown):
                    previous = programs.inherited(repo, "HEAD", book)
                    self.assertIn(
                        "extract to a real file",
                        programs.ratchet([changed], book, previous)[0],
                    )

    def test_run_in_unrecognised_yaml_fails_even_when_short(self):
        path = ".github/config/extra.yaml"
        source = "---\nsetting: example\n---\nitems: [{run: echo fixture}]\n"
        with self.assertRaisesRegex(
            programs.GitHubRunError, "run key in unrecognised GitHub YAML"
        ):
            list(programs.github_blocks(path, source))

    def test_nested_workflow_run_inherits_the_job_shell(self):
        path = ".github/workflows/example.yaml"
        lines = [
            "jobs:",
            "  verify:",
            "    defaults:",
            "      run:",
            "        shell: python3",
            "    steps:",
            "      - fixture:",
            "          run: |",
            *("            print(1)" for _ in range(16)),
            "",
        ]
        [snippet] = programs.github_blocks(path, "\n".join(lines))
        self.assertEqual(snippet.language, "python3")

    def test_existing_entry_passes_new_duplicate_and_stale_entry_fail(self):
        path = "script.py"
        for source in (PYTHON, SHELL):
            with self.subTest(source=source.splitlines()[0]):
                [snippet] = programs.python_strings(
                    path, python_source(source)
                )
                listed = programs.read_baseline(baseline(snippet))
                self.assertEqual(
                    programs.ratchet([snippet], listed, listed), []
                )
                self.assertIn(
                    "extract to a real file",
                    programs.ratchet([snippet], {}, {})[0],
                )
                self.assertIn(
                    "extract to a real file",
                    programs.ratchet([snippet, snippet], listed, listed)[0],
                )
                self.assertIn(
                    "prune stale entry",
                    programs.ratchet([], listed, listed)[0],
                )

    def test_empty_baseline_rejects_a_new_heredoc(self):
        script = "\n".join(("bash <<'EOF'", SHELL, "EOF"))
        (snippet,) = programs.shell_heredocs("script.sh", script)
        for listed in ({}, programs.read_baseline(baseline(snippet))):
            messages = programs.ratchet([snippet], listed, {})
            self.assertTrue(
                any(
                    "extract to a real file" in message for message in messages
                )
            )

    def test_baseline_edit_cannot_admit_an_added_program(self):
        [snippet] = programs.python_strings("script.py", python_source(PYTHON))
        listed = programs.read_baseline(baseline(snippet))
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            programs.git(repo, "init", "--quiet")
            programs.git(
                repo,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "--quiet",
                "--allow-empty",
                "-m",
                "Base",
            )
            parent = programs.git(repo, "rev-parse", "HEAD").decode().strip()
            for data in (
                None,
                baseline(snippet).replace(b'"count": 1', b'"count": 0'),
            ):
                if data is None:
                    previous = programs.inherited(repo, parent, listed)
                    self.assertEqual(previous, {})
                    self.assertTrue(
                        programs.ratchet([snippet], listed, previous)
                    )
                else:
                    with self.assertRaises(ValueError):
                        programs.read_baseline(data)
            (repo / snippet.path).write_text(
                python_source(PYTHON), encoding="utf-8"
            )
            programs.git(repo, "add", snippet.path)
            programs.git(
                repo,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "--quiet",
                "-m",
                "Existing snippet",
            )
            previous = programs.inherited(repo, "HEAD", listed)
            self.assertEqual(programs.ratchet([snippet], listed, previous), [])
            file = repo / programs.BASELINE
            file.parent.mkdir(parents=True)
            file.write_bytes(baseline(snippet))
            programs.git(repo, "add", str(programs.BASELINE))
            programs.git(
                repo,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.test",
                "commit",
                "--quiet",
                "-m",
                "Baseline",
            )
            [changed] = programs.python_strings(
                snippet.path, python_source(PYTHON.replace("= 0", "= -1"))
            )
            grown = programs.read_baseline(baseline(changed))
            previous = programs.inherited(repo, "HEAD", grown)
            self.assertIn(
                "extract to a real file",
                programs.ratchet([changed], grown, previous)[0],
            )

    def test_lint_diagnostics_must_match_recorded_findings(self):
        [snippet] = programs.python_strings("script.py", python_source(PYTHON))
        listed = programs.read_baseline(baseline(snippet))
        finding = "F821@2:3"
        with patch.object(
            programs, "lint_snippets", return_value={snippet.key: {finding}}
        ):
            self.assertIn(
                f"fix {finding}", programs.lint_ratchet([snippet], listed)[0]
            )
        expanded = {snippet.key: programs.Entry(1, frozenset({finding}))}
        self.assertIn(
            "shrink-only", programs.ratchet([snippet], expanded, listed)[0]
        )
        with patch.object(programs, "lint_snippets", return_value={}):
            self.assertIn(
                f"prune stale finding {finding}",
                programs.lint_ratchet([snippet], expanded)[0],
            )
