"""Exercise the embedded-program detectors and the command."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.ci import programs_in_strings as programs
from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.integration, pytest.mark.dedicated]

ROOT = repository_root()
PYTHON = "\n".join(f"value_{n} = {n}" for n in range(6))
SHELL = "\n".join(f"echo fixture-{n}" for n in range(6))


def python_source(*values):
    return "\n".join(
        f"snippet_{n} = {value!r}" for n, value in enumerate(values)
    )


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

    def test_composite_step_threshold(self):
        for lines in (5, 6):
            source = "\n".join(
                [
                    "runs:",
                    "  using: composite",
                    "  steps:",
                    "    - shell: bash",
                    "      run: |",
                    *(f"        echo fixture-{n}" for n in range(lines)),
                    "",
                ]
            )
            snippets = programs.github_blocks(
                ".github/actions/fixture/action.yml", source
            )
            self.assertEqual(len(list(snippets)), int(lines > 5))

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

    def test_the_command_rejects_every_program_in_the_index(self):
        heredoc = "\n".join(("bash <<'EOF'", SHELL, "EOF", ""))
        workflow = "\n".join(
            [
                "jobs:",
                "  verify:",
                "    steps:",
                "      - run: |",
                *("          echo fixture" for _ in range(16)),
                "",
            ]
        )
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            programs.git(repo, "init", "--quiet")
            sources = {
                "strings.py": python_source(PYTHON, SHELL),
                "heredoc.sh": heredoc,
                ".github/workflows/fixture.yml": workflow,
            }
            for name, source in sources.items():
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")
            self.assertEqual(self.run_command(repo), (0, []))

            programs.git(repo, "add", ".")
            status, errors = self.run_command(repo)
            self.assertEqual(status, 1)
            self.assertEqual(
                errors,
                [
                    f"{location}: extract to a real file."
                    for location in (
                        "'.github/workflows/fixture.yml':4 (workflow-run)",
                        "'heredoc.sh':2 (heredoc)",
                        "'strings.py':1 (python-string)",
                        "'strings.py':2 (shell-string)",
                    )
                ],
            )

    def run_command(self, repo):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "scripts.ci.programs_in_strings"],
            cwd=repo,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode, result.stderr.splitlines()
