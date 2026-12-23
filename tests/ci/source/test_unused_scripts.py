"""Find CI scripts that no workflow, script or guide runs."""

import os
import re
import subprocess
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

CI_SCRIPTS = "scripts/ci/"
COMMENT = re.compile(r"(?m)^\s*(?:#|//).*$")
CI_IMPORT = re.compile(
    r"from scripts\.ci[\w.]* import (?:\([^)]*\)|.*)|scripts\.ci\.[\w.]+"
)
DOCUMENTED_COMMAND = re.compile(
    r"(?:bash|python3?) (?:-\S+ )*(scripts/[\w./-]+)"
)


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, timeout=10
    ).stdout


def _calls(path: str, source: str) -> set[str]:
    """Name the files and modules that a file runs, reads or imports."""
    if path.endswith(".md"):
        return {
            Path(command).name
            for command in DOCUMENTED_COMMAND.findall(source)
        }
    source = COMMENT.sub("", source)
    modules = re.findall(r"\w+", " ".join(CI_IMPORT.findall(source)))
    return {f"{module}.py" for module in modules} | set(
        re.findall(r"[\w.-]+\.\w+", source)
    )


def _uncalled(root: Path) -> list[str]:
    """List the CI files that no command outside the tests reaches."""
    scripts = _git(root, "ls-files", "-z", "--", CI_SCRIPTS)
    users = _git(root, "grep", "-lz", "scripts[./]ci", "--", ":!tests")
    calls = {
        path: _calls(path, (root / path).read_text(errors="replace"))
        for path in os.fsdecode(scripts + users).split("\0")[:-1]
        if (root / path).is_file()
    }
    pending = [
        path
        for path in calls
        if not path.startswith(CI_SCRIPTS) or path == CI_SCRIPTS + "jobs.toml"
    ]
    reached = set(pending)
    while pending:
        names = calls[pending.pop()]
        found = {path for path in calls if Path(path).name in names} - reached
        reached |= found
        pending.extend(found)
    return sorted(
        path
        for path in calls.keys() - reached
        if not path.endswith((".md", ".gitignore"))
    )


def test_every_ci_script_has_a_caller():
    uncalled = _uncalled(repository_root())
    assert not uncalled, f"Delete or call these files: {uncalled}"


def test_an_uncalled_script_is_found_through_other_uncalled_scripts(
    tmp_path,
):
    _git(tmp_path, "init", "--quiet")
    for name, source in {
        "scripts/ci/jobs.toml": "command = 'bash scripts/ci/run/lint.sh'",
        "scripts/ci/run/lint.sh": "python3 -m scripts.ci.source.size",
        "scripts/ci/source/size.py": (
            "from scripts.ci.source import (\n    names,\n)\n"
        ),
        "scripts/ci/source/names.py": "# See also comment.sh.\n",
        "scripts/ci/comment.sh": "",
        "scripts/ci/first.sh": "bash scripts/ci/second.sh",
        "scripts/ci/second.sh": "bash scripts/ci/first.sh",
        "scripts/ci/by_hand.py": "",
        "tests/ci/test_first.py": "run('scripts/ci/first.sh')",
        "docs/guide.md": "`python3 -B scripts/ci/by_hand.py`, not first.sh",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    _git(tmp_path, "add", "--all")
    assert _uncalled(tmp_path) == [
        "scripts/ci/comment.sh",
        "scripts/ci/first.sh",
        "scripts/ci/second.sh",
    ]
