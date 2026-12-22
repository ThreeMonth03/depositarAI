"""Test the CI image inputs and command line without a Docker daemon."""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.ci import ci_image

pytestmark = pytest.mark.unit


def put(root: Path, relative: Path, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def image_inputs(root: Path) -> tuple[Path, ...]:
    inputs = (
        ci_image.DOCKERFILE,
        ci_image.DOCKERIGNORE,
        ci_image.TOOLS,
        ci_image.OS_PACKAGES,
        Path("scripts/ci/install-a.sh"),
        Path("scripts/ci/install-z.sh"),
    )
    for path in inputs:
        put(root, path, path.as_posix())
    return inputs


def environment_inputs(root: Path) -> None:
    for path in (
        *ci_image.ENVIRONMENT_INPUTS,
        ci_image.BOOTSTRAP,
        ci_image.BOOTSTRAP_INVENTORY,
    ):
        put(root, path, "recipe")


def test_cache_miss_probe_uses_moved_installer_fixture(tmp_path, monkeypatch):
    installer = Path(__file__).with_name("fixtures") / "ci-lock-installer.sh"
    expected = installer.read_bytes()

    def provision(source, destination, identity, *, cache_hit):
        assert destination is None
        assert identity == "example:ci-image"
        assert not cache_hit
        assert (
            source / "scripts/ci/install-checkout-tests.sh"
        ).read_bytes() == expected

    monkeypatch.setattr(ci_image, "provision", provision)
    ci_image.probe_cache_miss(ci_image.ROOT, tmp_path, "example:ci-image")


def test_tag_includes_paths_and_tool_inputs(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    inputs = image_inputs(first)
    for path in reversed(inputs):
        put(second, path, path.as_posix())
    original = ci_image.tag(first)
    assert original == ci_image.tag(second)
    assert original.removeprefix("depositarai-ci:").isalnum()
    assert len(original.removeprefix("depositarai-ci:")) == 64
    for path in inputs:
        put(first, path, "changed")
        assert ci_image.tag(first) != original
        put(first, path, path.as_posix())
    (first / inputs[-1]).rename(first / "scripts/ci/install-b.sh")
    assert ci_image.tag(first) != original


def test_lock_changes_environment_key_only(tmp_path):
    image_inputs(tmp_path)
    environment_inputs(tmp_path)
    original = ci_image.tag(tmp_path)
    first = ci_image.environment_key(tmp_path)
    put(tmp_path, ci_image.LOCKS[0], "new lock")
    assert ci_image.tag(tmp_path) == original
    assert ci_image.environment_key(tmp_path) != first
    before = ci_image.environment_key(tmp_path)
    fetcher = Path("scripts/ci/fetch-observability-fixtures.sh")
    put(tmp_path, fetcher, "new fetcher")
    assert ci_image.environment_key(tmp_path) != before


def test_environment_key_binds_the_image_recipe(tmp_path, monkeypatch):
    image_inputs(tmp_path)
    environment_inputs(tmp_path)
    monkeypatch.setattr(ci_image, "ROOT", tmp_path)
    original = ci_image.environment_key(tmp_path)
    put(tmp_path, ci_image.DOCKERFILE, "changed")
    assert ci_image.environment_key(tmp_path) != original


@pytest.mark.parametrize(
    "recipe", (ci_image.BOOTSTRAP, ci_image.BOOTSTRAP_INVENTORY)
)
def test_checkout_recipe_changes_environment_key(tmp_path, recipe):
    environment_inputs(tmp_path)
    first = ci_image.environment_key(tmp_path)
    put(tmp_path, recipe, "new recipe")
    assert ci_image.environment_key(tmp_path) != first


def preparation_step(step_id):
    workflow = ci_image.ROOT / ".github/workflows/ci-image.yml"
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
    return next(
        step["run"]
        for step in jobs["prepare-ci-image"]["steps"]
        if step.get("id") == step_id
    )


def test_only_listed_jobs_can_write_packages():
    writers = set()
    for path in (ci_image.ROOT / ".github/workflows").glob("*.y*ml"):
        workflow = yaml.safe_load(path.read_text())
        for name, job in workflow["jobs"].items():
            granted = job.get("permissions", workflow.get("permissions"))
            if path.name == "ci-image.yml":
                # This job inherits what its caller grants.
                assert granted is None
                continue
            assert isinstance(granted, dict), f"{path.name}: {name}"
            if job.get("uses") == "./.github/workflows/ci-image.yml":
                assert granted.keys() == {"contents", "packages"}, path.name
            if granted.get("packages") == "write":
                writers.add((path.stem, name))
    assert writers == {
        ("ci", "prepare-ci-image"),
        ("container-images", "release-images"),
        ("main-push", "prepare-ci-image"),
    }


def test_workflow_key_step_matches_local_image_and_environment(tmp_path):
    output = tmp_path / "outputs"
    subprocess.run(
        ["bash", "-ec", preparation_step("keys")],
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        cwd=ci_image.ROOT,
        check=True,
        timeout=10,
    )
    tag = ci_image.tag(ci_image.ROOT)
    assert dict(
        line.split("=", 1) for line in output.read_text().splitlines()
    ) == {
        "image_key": tag.removeprefix("depositarai-ci:"),
        "environment_key": ci_image.environment_key(ci_image.ROOT),
    }


WORKFLOW = ci_image.ROOT / ".github/workflows/ci.yml"
PROVISION_STEP = "Provision or link the lock environment"


def ci_image_jobs():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    return sorted(
        name
        for name, job in jobs.items()
        if job.get("container", {}).get("env", {}).get("CI_ENV")
        == str(ci_image.ENVIRONMENT)
    )


def test_ci_image_jobs_include_the_migrated_checks():
    assert {
        "lint",
        "web-static",
        "image-policy",
        "core-source",
        "core-host",
        "core-host-contracts",
        "python-coverage",
    } <= set(ci_image_jobs())


@pytest.mark.parametrize("job", ci_image_jobs())
def test_container_jobs_run_git_only_after_marking_the_workspace_safe(job):
    # The job container runs as root on a runner-owned workspace, so git
    # rejects the checkout until provisioning adds it to safe.directory.
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["steps"]
    names = [step.get("name") for step in steps]
    early = [
        step.get("name")
        for step in steps[: names.index(PROVISION_STEP)]
        if re.search(r"(?:^|[\s;&|($])git\s", step.get("run", ""))
    ]
    assert early == []


@pytest.mark.parametrize("job", ci_image_jobs())
def test_workflow_provisioning_matches_local_probe(job):
    definition = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]
    prefix = str(ci_image.ENVIRONMENT)
    assert definition["container"]["env"]["CI_ENV"] == prefix
    steps = {step.get("name"): step for step in definition["steps"]}
    assert steps["Restore the lock environment"]["with"]["path"] == prefix
    provision = steps[PROVISION_STEP]
    command = (
        'bash scripts/ci/ci-image-env.sh "$GITHUB_WORKSPACE" "$ENV_CACHE_HIT"'
    )
    assert command in ci_image.PROVISION_CHECK.read_text().splitlines()
    assert provision["run"] == command
    assert provision["env"]["ENV_CACHE_HIT"] == (
        "${{ steps.ci-env-cache.outputs.cache-hit }}"
    )


@pytest.mark.parametrize("job", ci_image_jobs())
def test_container_jobs_keep_tmp_on_local_disk(job):
    # Like the disk-backed /tmp of local lanes: the model-volume tests admit
    # /tmp through the product's local-storage check, which rejects overlay.
    container = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["container"]
    assert container["volumes"] == ["/tmp"]


RUNTIME_TEMP = "${{ steps.source.outputs.runner_temp }}"


@pytest.mark.parametrize(
    "job", ["core-host", "core-host-contracts", "core-host-docker"]
)
def test_coverage_shards_use_the_runtime_runner_temp(job):
    # runner.temp names the host path even in a container job. A shard upload
    # that named it on two lines lost `source` and nested the coverage files.
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["steps"]
    ids = [step.get("id") for step in steps]
    source = steps[ids.index("source")]
    record = 'printf \'runner_temp=%s\\n\' "$RUNNER_TEMP" >> "$GITHUB_OUTPUT"'
    assert record in source["run"].splitlines()
    measured = [
        index
        for index, step in enumerate(steps)
        if "COVERAGE_FILE" in step.get("env", {})
    ]
    assert measured
    assert ids.index("source") < measured[0]
    for index in measured:
        assert steps[index]["env"]["COVERAGE_FILE"] == (
            "${{ github.event_name == 'pull_request' && "
            "format('{0}/python-coverage/coverage', "
            "steps.source.outputs.runner_temp) || '' }}"
        )
    upload = next(
        step
        for step in steps
        if step.get("name") == "Upload Python coverage data"
    )
    assert upload["with"]["path"].splitlines() == [
        f"{RUNTIME_TEMP}/python-coverage/coverage.*",
        f"{RUNTIME_TEMP}/python-coverage/source",
    ]


@pytest.mark.parametrize("job", ci_image_jobs())
def test_container_jobs_name_runner_temp_only_in_single_line_values(job):
    # The runner maps the host runner.temp prefix once per value, so a later
    # line of a multi-line input or variable keeps a path the container lacks.
    for step in yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["steps"]:
        inputs, variables = step.get("with", {}), step.get("env", {})
        for value in (*inputs.values(), *variables.values()):
            if isinstance(value, str) and "runner.temp" in value:
                assert "\n" not in value.strip(), step.get("name")


@pytest.mark.parametrize(
    ("pull", "may_push", "expected"),
    [
        ("manifest unknown", "false", "is missing"),
        ("registry unavailable: 503 Service Unavailable", "true", "503"),
        ("Digest: sha256:invalid", "false", "valid CI image digest"),
        ("Digest: sha256:" + "b" * 64, "false", None),
    ],
)
def test_workflow_registry_step(tmp_path, pull, may_push, expected):
    docker = tmp_path / "docker"
    shutil.copyfile(Path(__file__).parent / "fixtures/ci-registry.sh", docker)
    docker.chmod(0o755)
    output = tmp_path / "outputs"
    result = subprocess.run(
        ["bash", "-ec", preparation_step("registry")],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REPOSITORY_OWNER": "Example",
            "GITHUB_ACTOR": "example",
            "GITHUB_TOKEN": "test-token",
            "IMAGE_KEY": "a" * 64,
            "ALLOW_CI_IMAGE_PUSH": may_push,
            "FIXTURE_PULL": pull,
        },
        cwd=ci_image.ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert "unexpected Docker invocation" not in result.stderr
    image = "ghcr.io/example/depositarai-ci"
    if expected:
        assert result.returncode == 1
        assert expected in result.stderr
        if expected == "is missing":
            assert f"{image}:{'a' * 64}" in result.stderr
        assert not output.exists()
    else:
        assert result.returncode == 0, result.stderr
        digest = "sha256:" + "b" * 64
        assert output.read_text() == f"image={image}@{digest}\n"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["unknown"],
        ["tag", "extra"],
        ["env", "--", "extra"],
        ["run"],
        ["run", "private-website-typo"],
        ["run", "scan-../redis"],
        ["run", "lint", "make"],
        ["run", "lint", "--"],
        ["run", "network-probe", "--", "true"],
    ],
)
def test_invalid_arguments(argv):
    with pytest.raises(SystemExit) as error:
        ci_image.arguments(argv)
    assert error.value.code == 2


def test_run_keeps_argument_boundaries():
    args = ci_image.arguments(["run", "lint", "--", "echo", "a b", "--"])
    assert args.lane == "lint"
    assert args.command == ["echo", "a b", "--"]


def test_container_lane_classification():
    assert ci_image.container_lane("core-host-runtime-docker")
    assert not ci_image.container_lane("core-host-contracts")
    assert ci_image.container_lane("private-website-browser")
    assert ci_image.container_lane("scan-web")
    assert not ci_image.container_lane("private-website")
    assert not ci_image.container_lane("network-probe")


@pytest.mark.parametrize("snapshot", [True, False])
def test_network_probe_mounts_have_no_nested_targets(monkeypatch, snapshot):
    scratch = Path("/ci-scratch")
    checkout = scratch / "source" if snapshot else Path("/checkout")
    temporary = scratch / "network-probe" if snapshot else Path("/ci-temp")
    runner = Path("/tmp/worktree/tree") if snapshot else checkout
    git_dir = checkout / ".git"
    monkeypatch.setattr(ci_image, "ROOT", runner)
    monkeypatch.setattr(
        ci_image.subprocess,
        "check_output",
        lambda *_args, **_options: f"{git_dir}\n{git_dir}\n{checkout}\n",
    )
    lane = "network-probe"
    command = ci_image.default_command(checkout, lane)
    argv = ci_image.run_command(
        checkout,
        Path("/environment"),
        scratch,
        "image",
        lane,
        command,
        temporary=temporary,
        disk_tmp=True,
        offline=True,
    )
    binds = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--mount"]
    source = runner / "scripts/ci/ci_image_probe.py"
    probe = "/opt/ci-image-probe.py"
    assert f"type=bind,src={source},dst={probe},readonly" in binds
    assert argv[-4:] == ["python3", "-I", "-B", probe]
    assert f"type=bind,src={temporary},dst=/tmp" in binds
    targets = {Path(bind.split(",dst=")[1].split(",")[0]) for bind in binds}
    for target in targets:
        assert targets.isdisjoint(target.parents)


@pytest.mark.skipif(
    os.environ.get("CI_IMAGE_PROBE") != "1",
    reason="requires the locally built CI image and lock environment",
)
def test_non_container_lane_has_no_network():
    subprocess.run(
        [ci_image.ROOT / "scripts/ci/ci-image.sh", "run", "network-probe"],
        check=True,
        timeout=60,
    )


def test_bootstrap_publishes_a_frozen_environment(tmp_path, monkeypatch):
    environment_inputs(tmp_path)
    monkeypatch.setattr(
        ci_image, "docker_run", lambda _network, **_options: ["docker"]
    )

    def install(command, *, check, stdout):
        assert check
        assert stdout is not None
        bind = next(arg for arg in command if arg.endswith(",dst=/opt/ci-env"))
        path = Path(bind.removeprefix("type=bind,src=").split(",dst=")[0])
        put(path, Path("inventory.json"), "{}")

    monkeypatch.setattr(ci_image.subprocess, "run", install)
    cache = tmp_path / "cache"
    identity = "sha256:" + "1" * 64
    destination = ci_image.bootstrap(tmp_path, cache, identity)
    assert (destination / "inventory.json").read_text() == "{}"
    assert destination.stat().st_mode & 0o222 == 0
    assert not list(cache.glob(".build-*"))

    monkeypatch.setattr(ci_image.subprocess, "run", None)
    assert ci_image.bootstrap(tmp_path, cache, identity) == destination
    # Let pytest unlink the inventory when it cleans up the temporary path.
    destination.chmod(0o755)


def test_short_temp_path_is_bound_at_same_location(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ci_image, "docker_run", lambda _network, **_options: []
    )
    monkeypatch.setattr(
        ci_image, "checkout_mount", lambda _checkout, **_options: []
    )
    scratch, temporary = tmp_path / "receipts", tmp_path / "t"
    argv = ci_image.run_command(
        tmp_path,
        tmp_path / "env",
        scratch,
        "image",
        "lint",
        ["true"],
        temporary,
    )
    assert f"type=bind,src={temporary},dst={temporary}" in argv
    assert f"RUNNER_TEMP={scratch}" in argv
    assert f"TMPDIR={temporary}" in argv


def test_disk_tmp_replaces_the_tmpfs(tmp_path):
    args = ci_image.docker_run("none", temporary_at_tmp=tmp_path)
    assert f"type=bind,src={tmp_path},dst=/tmp" in args
    assert not any(value.startswith("/tmp:") for value in args)
    assert "--read-only" in args


def test_default_cache_is_a_private_local_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("CI_IMAGE_CACHE", raising=False)
    monkeypatch.setattr(ci_image, "LOCAL_CACHE_ROOT", tmp_path)
    cache = ci_image.cache_dir()
    assert cache == tmp_path / f"depositarai-ci-cache-{os.getuid()}"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o700


@pytest.mark.parametrize("kind", ["symlink", "shared"])
def test_default_cache_refuses_a_planted_directory(
    tmp_path, monkeypatch, kind
):
    monkeypatch.delenv("CI_IMAGE_CACHE", raising=False)
    monkeypatch.setattr(ci_image, "LOCAL_CACHE_ROOT", tmp_path)
    path = tmp_path / f"depositarai-ci-cache-{os.getuid()}"
    if kind == "symlink":
        (tmp_path / "elsewhere").mkdir()
        path.symlink_to(tmp_path / "elsewhere")
    else:
        path.mkdir()
        path.chmod(0o777)
    with pytest.raises(ValueError, match="private directory"):
        ci_image.cache_dir()
