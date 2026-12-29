"""Check shell syntax and container shell selection."""

from __future__ import annotations

import re
import subprocess
import textwrap
import unittest

import yaml

from .fixtures import ROOT, WORKFLOWS


def literal_run_blocks(source: str) -> list[str]:
    """Extract literal shell blocks from this repository's workflow files."""
    lines = source.splitlines()
    blocks = []
    for index, line in enumerate(lines):
        if line.strip().removeprefix("- ") not in {
            "run: |",
            "run: |-",
            "run: |+",
        }:
            continue
        indentation = len(line) - len(line.lstrip())
        body = []
        for following in lines[index + 1 :]:
            if following.strip():
                current = len(following) - len(following.lstrip())
                if current <= indentation:
                    break
            body.append(following)
        blocks.append(textwrap.dedent("\n".join(body)) + "\n")
    return blocks


# A container step without a shell runs as `sh -e {0}`, and the image's sh
# rejects these Bash features.
BASH_ONLY_SYNTAX = {
    "pipefail": r"\bpipefail\b",
    "[[ test": r"\[\[",
    "array": (
        r"\b[A-Za-z_]\w*\+?=\(|\$\{[A-Za-z_]\w*\[|"
        r"\b(?:declare|local|readonly) -[aA]\b|\b(?:readarray|mapfile)\b"
    ),
    "ANSI-C quote": r"\$'",
    "process substitution": r"[<>]\(",
    "source": r"(?m)(?:^|[;&|({]|\bthen|\bdo|\belse)\s*source\s",
}
# run-as-ci-user.sh runs the step file with Bash.
BASH_WRAPPERS = ("bash scripts/ci/runner/run-as-ci-user.sh ",)
# Options such as `-o pipefail` take a lowercase argument.
BASH_COMMAND = re.compile(r"bash(?: -\S+(?: [a-z]+)?)* \{0\}")


def bash_only_syntax(script: str) -> list[str]:
    return [
        name
        for name, pattern in BASH_ONLY_SYNTAX.items()
        if re.search(pattern, script)
    ]


def runs_with_bash(shell: str | None) -> bool:
    if shell is None:
        return False
    return (
        shell == "bash"
        or shell.startswith(BASH_WRAPPERS)
        or BASH_COMMAND.fullmatch(shell) is not None
    )


def default_shell(definition: dict, inherited: str | None) -> str | None:
    defaults = definition.get("defaults", {}).get("run", {})
    return defaults.get("shell", inherited)


def container_run_steps():
    """Yield each run step of a container job with its effective shell."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        inherited = default_shell(workflow, None)
        for name, job in workflow["jobs"].items():
            if "container" not in job:
                continue
            shell = default_shell(job, inherited)
            for index, step in enumerate(job.get("steps", [])):
                if "run" in step:
                    label = step.get("name", step.get("id", str(index)))
                    yield (
                        f"{path.name}:{name}",
                        label,
                        step.get("shell", shell),
                        step["run"],
                    )


class WorkflowSyntaxTests(unittest.TestCase):
    def test_literal_run_blocks_are_valid_bash(self) -> None:
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            blocks = literal_run_blocks(path.read_text(encoding="utf-8"))
            for index, block in enumerate(blocks):
                with self.subTest(workflow=path.name, block=index):
                    result = subprocess.run(
                        ["bash", "-n"],
                        input=block,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)

    def test_container_steps_with_bash_syntax_select_bash(self) -> None:
        jobs = set()
        for job, step, shell, run in container_run_steps():
            jobs.add(job)
            if runs_with_bash(shell):
                continue
            with self.subTest(job=job, step=step):
                self.assertEqual(
                    [],
                    bash_only_syntax(run),
                    "Set `shell: bash` on this container step.",
                )
        for job in (
            "ci.yml:k3s-offline",
            "ci.yml:python-audit",
            "ci.yml:observability-offline",
        ):
            with self.subTest(inventory=job):
                self.assertIn(job, jobs)

    def test_bash_syntax_detector_and_shell_selection(self) -> None:
        for script in (
            "set -euo pipefail\n",
            "set -o pipefail\n",
            '[[ "$a" == b ]]\n',
            "names=(a b)\n",
            'echo "${names[0]}"\n',
            "declare -a names\n",
            "mapfile -t lines < file\n",
            "printf $'\\t'\n",
            "diff <(a) <(b)\n",
            "source env.sh\n",
            "test -f env.sh && source env.sh\n",
        ):
            with self.subTest(script=script):
                self.assertNotEqual([], bash_only_syntax(script))
        for script in (
            'test "$RESULT" = success\n',
            'echo "$(date)" >> "$GITHUB_OUTPUT"\n',
            "value=$((1 + 2))\n",
            "bash scripts/ci/ci.sh validate\n",
            "echo 'No source change.'\n",
            "python3 -B -m scripts.ci.runner.ci_image_dev\n",
        ):
            with self.subTest(script=script):
                self.assertEqual([], bash_only_syntax(script))
        for shell, expected in (
            ("bash", True),
            ("bash --noprofile --norc -eo pipefail {0}", True),
            (
                "bash scripts/ci/runner/run-as-ci-user.sh python-coverage {0}",
                True,
            ),
            (None, False),
            ("sh", False),
            ("sh -e {0}", False),
            ("python {0}", False),
            ("bash scripts/ci/other.sh {0}", False),
        ):
            with self.subTest(shell=shell):
                self.assertIs(expected, runs_with_bash(shell))

    def test_extractor_preserves_an_unclosed_loop(self) -> None:
        source = (
            "steps:\n"
            "  - run: |\n"
            "      for value in a b; do\n"
            "        echo value\n"
        )
        block = literal_run_blocks(source)[0]
        result = subprocess.run(
            ["bash", "-n"],
            input=block,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(0, result.returncode)
