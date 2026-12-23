"""Check action SHA consistency and exact runtime versions in GitHub YAML."""

import re
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

import yaml
from yaml.nodes import ScalarNode

from depositarai.operations.shared.paths import repository_root
from scripts.ci.source import tool_policy
from scripts.ci.source.programs_in_strings import is_github_yaml, yaml_fields

ACTION_PIN = re.compile(r"([\w.-]+/[\w.-]+)(?:/[^@]+)?@([0-9a-fA-F]{40})")
REPO = repository_root()


def action_pin_errors(sources: Iterable[tuple[str, str]]) -> Iterable[str]:
    seen: dict[str, tuple[str, str]] = {}
    for path, source in sources:
        for root in yaml.compose_all(source, Loader=yaml.SafeLoader):
            for key, value in yaml_fields(root):
                if key.value != "uses" or not isinstance(value, ScalarNode):
                    continue
                match = ACTION_PIN.fullmatch(value.value)
                if match is None:
                    continue
                location = f"{path!r}:{key.start_mark.line + 1}"
                action, sha = match[1].lower(), match[2].lower()
                previous_sha, previous_location = seen.setdefault(
                    action, (sha, location)
                )
                if sha != previous_sha:
                    yield (
                        f"{location}: {action} uses a different SHA "
                        f"than {previous_location}."
                    )


def test_repository_github_pins():
    sources = [
        (path.relative_to(REPO).as_posix(), path.read_text(encoding="utf-8"))
        for path in sorted((REPO / ".github").rglob("*"))
        if is_github_yaml(path.relative_to(REPO).as_posix())
        and path.is_file()
        and not path.is_symlink()
    ]
    assert not (errors := list(action_pin_errors(sources))), "\n".join(errors)


def test_action_sha_conflict():
    workflow = (
        ".github/workflows/fixture.yml",
        f"jobs: {{test: {{steps: [{{uses: fixture/tool/restore@{'a' * 40}}}"
        "]}}\n",
    )
    path = ".github/actions/fixture/action.yaml"
    source = (
        "runs: {using: composite, steps: ["
        f"{{uses: fixture/tool/save@{'a' * 40}}}]}}\n"
    )
    assert not list(action_pin_errors([workflow, (path, source)]))
    changed = source.replace("a" * 40, "b" * 40)
    (error,) = action_pin_errors([workflow, (path, changed)])
    assert "fixture/tool uses a different SHA" in error


def test_github_adapter_publishes_manifest_versions(tmp_path, monkeypatch):
    adapter = Path("scripts/ci/install/github-env.sh")
    script = tmp_path / adapter
    script.parent.mkdir(parents=True)
    shutil.copyfile(REPO / adapter, script)
    manifest = tmp_path / tool_policy.MANIFEST
    manifest.write_text("node_version=98.7.6\npython_version=97.6.5\n")
    output = tmp_path / "github-output"
    output.touch()
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    subprocess.run(tool_policy.VERSION_STEP.split(), cwd=tmp_path, check=True)
    assert output.read_text() == "node=98.7.6\npython=97.6.5\n"
