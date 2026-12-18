"""Check action SHA consistency and exact runtime versions in GitHub YAML."""

import re
from collections.abc import Iterable
from pathlib import Path

import yaml
from yaml.nodes import ScalarNode

from scripts.ci.programs_in_strings import is_github_yaml, yaml_fields

ACTION_PIN = re.compile(r"([\w.-]+/[\w.-]+)(?:/[^@]+)?@([0-9a-fA-F]{40})")
RUNTIME_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def pin_errors(sources: Iterable[tuple[str, str]]) -> list[str]:
    errors = []
    seen: dict[str, tuple[str, str]] = {}
    for path, source in sources:
        for root in yaml.compose_all(source, Loader=yaml.SafeLoader):
            for _, key, value, _ in yaml_fields(root):
                location = f"{path!r}:{key.start_mark.line + 1}"
                if key.value in {"python-version", "node-version"} and (
                    not isinstance(value, ScalarNode)
                    or RUNTIME_VERSION.fullmatch(value.value) is None
                ):
                    errors.append(f"{location}: {key.value} must be X.Y.Z.")
                if key.value != "uses" or not isinstance(value, ScalarNode):
                    continue
                match = ACTION_PIN.fullmatch(value.value)
                if match is None:
                    continue
                action, sha = match[1].lower(), match[2].lower()
                previous_sha, previous_location = seen.setdefault(
                    action, (sha, location)
                )
                if sha != previous_sha:
                    errors.append(
                        f"{location}: {action} uses a different SHA "
                        f"than {previous_location}."
                    )
    return errors


def test_repository_github_pins():
    repo = Path(__file__).resolve().parents[3]
    sources = (
        (path.relative_to(repo).as_posix(), path.read_text(encoding="utf-8"))
        for path in sorted((repo / ".github").rglob("*"))
        if is_github_yaml(path.relative_to(repo).as_posix())
        and path.is_file()
        and not path.is_symlink()
    )
    assert not (errors := pin_errors(sources)), "\n".join(errors)


def test_action_sha_conflict_and_floating_runtime_versions():
    workflow = (
        ".github/workflows/fixture.yml",
        f"- uses: fixture/tool/restore@{'a' * 40}\n"
        "  with: {node-version: '24.24.0'}\n",
    )
    composite = (
        ".github/actions/fixture/action.yaml",
        f"runs: {{steps: [{{uses: fixture/tool/save@{'a' * 40}, "
        "with: {python-version: '3.13.18'}}]}\n",
    )
    assert not pin_errors([workflow, composite])

    path, source = composite
    changed = source.replace("a" * 40, "b" * 40).replace("3.13.18", "3.13")
    _, workflow_source = workflow
    errors = pin_errors(
        [
            (workflow[0], workflow_source.replace("24.24.0", "24.x")),
            (path, changed),
        ]
    )
    assert any("fixture/tool uses a different SHA" in item for item in errors)
    assert any("python-version must be X.Y.Z" in item for item in errors)
    assert any("node-version must be X.Y.Z" in item for item in errors)
