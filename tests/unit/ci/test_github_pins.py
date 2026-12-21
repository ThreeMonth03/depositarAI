"""Check action SHA consistency and exact runtime versions in GitHub YAML."""

import re
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

import pytest
import yaml
from yaml.nodes import ScalarNode

from scripts.ci import tool_policy
from scripts.ci.programs_in_strings import is_github_yaml, yaml_fields
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.integration

ACTION_PIN = re.compile(r"([\w.-]+/[\w.-]+)(?:/[^@]+)?@([0-9a-fA-F]{40})")
REPO = repository_root()


def action_pin_errors(sources: Iterable[tuple[str, str]]) -> Iterable[str]:
    seen: dict[str, tuple[str, str]] = {}
    for path, source in sources:
        for root in yaml.compose_all(source, Loader=yaml.SafeLoader):
            for _, key, value, _ in yaml_fields(root):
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


def pin_errors(
    sources: list[tuple[str, str]], pins: dict[str, str]
) -> list[str]:
    errors = list(action_pin_errors(sources))
    errors.extend(tool_policy.manifest_runtime_errors(pins))
    for path, source in sources:
        for steps in tool_policy.workflow_steps(Path(path), source):
            errors.extend(
                f"{path!r}: {error}"
                for error in tool_policy.workflow_runtime_errors(
                    steps, allow_literal=True
                )
            )
    return errors


def test_repository_github_pins():
    sources = [
        (path.relative_to(REPO).as_posix(), path.read_text(encoding="utf-8"))
        for path in sorted((REPO / ".github").rglob("*"))
        if is_github_yaml(path.relative_to(REPO).as_posix())
        and path.is_file()
        and not path.is_symlink()
    ]
    pins = tool_policy.read_manifest(
        (REPO / tool_policy.MANIFEST).read_text(encoding="utf-8")
    )
    assert not (errors := pin_errors(sources, pins)), "\n".join(errors)


def test_action_sha_conflict_and_floating_runtime_versions():
    workflow = (
        ".github/workflows/fixture.yml",
        f"jobs: {{test: {{steps: [{{uses: fixture/tool/restore@{'a' * 40}, "
        "with: {node-version: '24.9.1'}}]}}\n",
    )
    composite = (
        ".github/actions/fixture/action.yaml",
        "runs: {using: composite, steps: ["
        f"{{uses: fixture/tool/save@{'a' * 40}, "
        "with: {python-version: '3.13.9'}}]}\n",
    )
    pins = {"node_version": "24.9.1", "python_version": "3.13.9"}
    assert not pin_errors([workflow, composite], pins)

    path, source = composite
    changed = source.replace("a" * 40, "b" * 40).replace("3.13.9", "3.13")
    _, workflow_source = workflow
    errors = pin_errors(
        [
            (workflow[0], workflow_source.replace("24.9.1", "24.x")),
            (path, changed),
        ],
        pins,
    )
    assert any("fixture/tool uses a different SHA" in item for item in errors)
    assert any("python-version must be X.Y.Z" in item for item in errors)
    assert any("node-version must be X.Y.Z" in item for item in errors)


@pytest.mark.parametrize(
    "tool,version", [("node", "24.9.1"), ("python", "3.13.9")]
)
def test_runtime_expression_requires_exact_manifest_pin(tool, version):
    manifest_step = {"id": "ci-tools", "run": tool_policy.VERSION_STEP}
    setup_step = {
        "uses": f"actions/setup-{tool}@{'a' * 40}",
        "with": {
            f"{tool}-version": f"${{{{ steps.ci-tools.outputs.{tool} }}}}"
        },
    }

    def check(jobs, manifest):
        path = ".github/workflows/fixture.yml"
        return pin_errors(
            [(path, yaml.safe_dump({"jobs": jobs}))],
            tool_policy.read_manifest(manifest),
        )

    pins = "node_version=24.9.1\npython_version=3.13.9\n"
    job = {"test": {"steps": [manifest_step, setup_step]}}
    assert not check(job, pins)
    assert check(job, pins.replace(version, "latest")) == [
        f"{tool_policy.MANIFEST}: {tool}_version must be X.Y.Z"
    ]

    unproven_jobs = [
        {"test": {"steps": [setup_step, manifest_step]}},
        {"pins": {"steps": [manifest_step]}, "test": {"steps": [setup_step]}},
        {
            "test": {
                "steps": [{**manifest_step, "run": "echo pins"}, setup_step]
            }
        },
        {"test": {"steps": [{**manifest_step, "if": "false"}, setup_step]}},
        {"test": {"steps": [manifest_step, {"uses": setup_step["uses"]}]}},
    ]
    for jobs in unproven_jobs:
        (error,) = check(jobs, pins)
        assert f"{tool}-version must be X.Y.Z" in error


def test_github_adapter_publishes_manifest_versions(tmp_path, monkeypatch):
    adapter = Path("scripts/ci/github-env.sh")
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
