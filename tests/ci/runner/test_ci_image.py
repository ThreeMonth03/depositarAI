"""Test the CI image inputs and command line without a Docker daemon."""

import os
import shutil
import stat
import subprocess
from itertools import chain
from pathlib import Path

import pytest
import tomllib
import yaml

from scripts.ci.runner import ci_image


@pytest.fixture(autouse=True)
def all_cpus(monkeypatch):
    """Ignore the CPUs that the person who runs the tests chose."""
    cpus = set(range(os.cpu_count() or 1))
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: cpus)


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
        Path("scripts/ci/install/install-a.sh"),
        Path("scripts/ci/install/install-z.sh"),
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
    installer = Path(__file__).parents[1] / "fixtures" / "ci-lock-installer.sh"
    expected = installer.read_bytes()

    def provision(source, destination, identity, *, cache_hit):
        assert destination is None
        assert identity == "example:ci-image"
        assert not cache_hit
        assert (
            source / "scripts/ci/install/install-checkout-tests.sh"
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
    (first / inputs[-1]).rename((first / inputs[-1]).with_name("install-b.sh"))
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
    profiles = Path("scripts/ci/install/python-profiles.json")
    put(tmp_path, profiles, "new profiles")
    assert ci_image.environment_key(tmp_path) != before


def test_only_install_settings_of_pyproject_change_the_environment_key():
    source = (ci_image.ROOT / ci_image.PYPROJECT).read_bytes()
    settings = ci_image.install_settings(source)
    document = tomllib.loads(source.decode())
    assert tomllib.loads(settings.decode()) == {
        "build-system": document["build-system"],
        "project": document["project"],
        "tool": {"setuptools": document["tool"]["setuptools"]},
    }
    markers = source.replace(b"markers = [", b"markers = [ 'new',")
    assert source != markers
    assert ci_image.install_settings(markers) == settings
    scripts = b"[project.scripts]"
    script = source.replace(scripts, scripts + b"\nx = 'y'")
    assert ci_image.install_settings(script) != settings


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


def test_only_listed_jobs_can_write_packages_or_sign():
    writers, signers = set(), set()
    for path in (ci_image.ROOT / ".github/workflows").glob("*.y*ml"):
        workflow = yaml.safe_load(path.read_text())
        for name, job in workflow["jobs"].items():
            granted = job.get("permissions", workflow.get("permissions"))
            if path.name == "ci-image.yml":
                # This job inherits what its caller grants.
                assert granted is None
                continue
            assert isinstance(granted, dict), f"{path.name}: {name}"
            if granted.get("packages") == "write":
                writers.add((path.stem, name))
            if {"id-token", "attestations"} & granted.keys():
                signers.add((path.stem, name))
    assert writers == {
        ("ci", "prepare-ci-image"),
        ("container-images", "release-images"),
        ("main-push", "prepare-ci-image"),
        ("old-images", "old-images"),
    }
    assert signers == {
        ("container-images", "release-images"),
        # GitHub Pages asks for a token that names the workflow. No image is
        # accepted with this name, see built_by_main in image_registry.py.
        ("handbook", "publish"),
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
SETUP_ACTION = ci_image.ROOT / ".github/actions/ci-image-env/action.yml"


def ci_image_jobs():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    return {
        name: job
        for name, job in jobs.items()
        if job.get("container", {}).get("env", {}).get("CI_ENV")
        == str(ci_image.ENVIRONMENT)
    }


def test_container_jobs_prepare_the_environment_right_after_the_checkout():
    # The job container runs as root on a runner-owned workspace, so git
    # rejects the checkout until provisioning adds it to safe.directory.
    jobs = ci_image_jobs()
    assert {"lint", "web-static", "core-tests", "python-coverage"} <= set(jobs)
    for name, job in jobs.items():
        names = [step.get("name") for step in job["steps"]]
        early = names[: names.index("Prepare the lock environment")]
        assert set(early) <= {
            "Require the jobs before this check",
            "Check out the exact source",
        }, name


def test_only_one_job_on_main_saves_the_environment():
    saves = {
        name: step["with"]["save"]
        for name, job in ci_image_jobs().items()
        for step in job["steps"]
        if "save" in step.get("with", {})
    }
    assert saves == {"lint": "${{ github.ref == 'refs/heads/main' }}"}


def test_hosted_provisioning_matches_the_local_probe():
    steps = yaml.safe_load(SETUP_ACTION.read_text())["runs"]["steps"]
    restore, provision, save = steps
    prefix = str(ci_image.ENVIRONMENT)
    assert {restore["with"]["path"], save["with"]["path"]} == {prefix}
    command = (
        "bash scripts/ci/runner/ci-image-env.sh "
        '"$GITHUB_WORKSPACE" "$ENV_CACHE_HIT"'
    )
    assert command in ci_image.PROVISION_CHECK.read_text().splitlines()
    assert provision["run"] == command
    assert provision["env"]["ENV_CACHE_HIT"] == (
        f"${{{{ steps.{restore['id']}.outputs.cache-hit }}}}"
    )


def test_container_jobs_keep_tmp_on_local_disk():
    # Local lanes also keep the temporary files of tests on disk.
    for name, job in ci_image_jobs().items():
        assert job["container"]["volumes"] == ["/tmp"], name


def test_each_measured_job_uploads_its_coverage_shard():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    measured = {
        name: job["steps"]
        for name, job in jobs.items()
        if "CI_COVERAGE" in str(job)
    }
    assert measured.keys() == set(jobs["python-coverage"]["needs"]) - {
        "prepare-ci-image"
    }
    for name, steps in measured.items():
        run, upload = steps[-2:]
        event = "github.event_name == 'pull_request'"
        assert run["env"]["CI_COVERAGE"] == f"${{{{ {event} }}}}", name
        assert upload["if"] == event
        assert upload["with"]["path"] == ("${{ runner.temp }}/python-coverage")


def test_container_jobs_name_runner_temp_only_in_single_line_values():
    # The runner maps the host runner.temp prefix once per value, so a later
    # line of a multi-line input or variable keeps a path the container lacks.
    for step in chain(*(job["steps"] for job in ci_image_jobs().values())):
        inputs, variables = step.get("with", {}), step.get("env", {})
        for value in (*inputs.values(), *variables.values()):
            if isinstance(value, str) and "runner.temp" in value:
                assert "\n" not in value.strip(), step.get("name")


DIGEST = "sha256:" + "b" * 64
UNSIGNED = "sha256:" + "c" * 64
MAIN = "refs/heads/main"
PULL_REQUEST = "refs/pull/1/merge"


@pytest.fixture
def registry_step(tmp_path):
    """Run the step with a stand-in for Docker and for each download."""
    checkout, commands = tmp_path / "checkout", tmp_path / "bin"
    commands.mkdir()
    docker = commands / "docker"
    shutil.copyfile(
        Path(__file__).parents[1] / "fixtures/ci-registry.sh", docker
    )
    docker.chmod(0o755)
    for name in (
        "scripts/ci/runner/ci-image.sh",
        "scripts/ci/runner/ci-image-publish.sh",
        "scripts/ci/install/tools.env",
    ):
        put(checkout, name, (ci_image.ROOT / name).read_text())
    for name in (
        "scripts/ci/install/install-tool.sh",
        "scripts/ci/images/registry.py",
    ):
        put(checkout, name, "")
    # Without these files, the installed package would win.
    for name in (
        "src/depositarai/__init__.py",
        "src/depositarai/operations/__init__.py",
    ):
        put(checkout, name, "")
    put(
        checkout,
        "src/depositarai/operations/image_registry.py",
        "import os, sys\n"
        "assert sys.argv[1:] == ['ci', 'a' * 64]\n"
        "print(os.environ['SIGNED'] if os.path.exists('signed') else '')\n"
        "sys.exit(os.environ['LOOKUP_ERROR'] or 0)",
    )
    # The signature appears during the first pause.
    sleep = commands / "sleep"
    sleep.write_text("#!/bin/sh\ntouch signed\n")
    sleep.chmod(0o755)

    def step(ref, *, pull="", signed="", error="", may_push="false", **later):
        if signed:
            put(checkout, "signed", "")
        output = tmp_path / "outputs"
        result = subprocess.run(
            ["bash", "-ec", preparation_step("registry")],
            env={
                **os.environ,
                "PATH": f"{commands}:{os.environ['PATH']}",
                "HOME": str(tmp_path / "home"),
                "GITHUB_OUTPUT": str(output),
                "GITHUB_REF": ref,
                "GITHUB_REPOSITORY_OWNER": "Example",
                "GITHUB_ACTOR": "example",
                "GITHUB_TOKEN": "test-token",
                "IMAGE_KEY": "a" * 64,
                "ALLOW_CI_IMAGE_PUSH": may_push,
                "FIXTURE_PULL": pull,
                "FIXTURE_BUILT": DIGEST,
                "SIGNED": signed,
                "LOOKUP_ERROR": error,
                **later,
            },
            cwd=checkout,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert "unexpected Docker invocation" not in result.stderr
        return result, output

    return step


@pytest.mark.parametrize(
    ("ref", "options", "expected"),
    [
        (PULL_REQUEST, {"pull": "manifest unknown"}, "is missing"),
        (
            PULL_REQUEST,
            {"pull": "registry unavailable: 503", "may_push": "true"},
            "503",
        ),
        (
            PULL_REQUEST,
            {"pull": "Digest: sha256:invalid"},
            "valid CI image digest",
        ),
        # Main never falls back to an image that it didn't sign.
        (MAIN, {"pull": f"Digest: {UNSIGNED}"}, "is missing"),
        (MAIN, {"error": "timed out", "may_push": "true"}, "timed out"),
    ],
)
def test_workflow_registry_step_refuses(registry_step, ref, options, expected):
    result, output = registry_step(ref, **options)
    assert result.returncode == 1
    assert expected in result.stderr
    if expected == "is missing":
        assert f"ghcr.io/example/depositarai-ci:{'a' * 64}" in result.stderr
    assert not output.exists()


@pytest.mark.parametrize(
    ("ref", "options", "built"),
    [
        (PULL_REQUEST, {"pull": f"Digest: {DIGEST}"}, False),
        (PULL_REQUEST, {"pull": "manifest unknown"}, True),
        (MAIN, {"signed": DIGEST, "pull": f"Digest: {UNSIGNED}"}, False),
        (MAIN, {"pull": f"Digest: {UNSIGNED}"}, True),
    ],
)
def test_only_main_hands_on_a_new_image_to_be_signed(
    registry_step, tmp_path, ref, options, built
):
    result, output = registry_step(ref, may_push="true", **options)
    assert result.returncode == 0, result.stderr
    expected = f"image=ghcr.io/example/depositarai-ci@{DIGEST}\n"
    if signs := built and ref == MAIN:
        expected += f"new_digest={DIGEST}\n"
    assert output.read_text() == expected
    # The signing step finds the registry login here.
    assert (tmp_path / "home/.docker/config.json").exists() == signs


def test_other_runs_on_main_wait_for_the_signature(registry_step):
    result, output = registry_step(
        MAIN,
        pull=f"Digest: {UNSIGNED}",
        SIGNED=DIGEST,
        WAIT_FOR_CI_IMAGE="true",
    )
    assert result.returncode == 0, result.stderr
    image = f"ghcr.io/example/depositarai-ci@{DIGEST}"
    assert output.read_text() == f"image={image}\n"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["unknown"],
        ["tag", "extra"],
        ["run", "lint"],
    ],
)
def test_invalid_arguments(argv):
    with pytest.raises(SystemExit) as error:
        ci_image.arguments(argv)
    assert error.value.code == 2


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
    argv = ci_image.run_command(
        checkout,
        Path("/environment"),
        scratch,
        "image",
        "network-probe",
        ci_image.NETWORK_PROBE,
        temporary=temporary,
    )
    binds = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--mount"]
    source = runner / "scripts/ci/runner/ci_image_probe.py"
    probe = "/opt/ci-image-probe.py"
    assert f"type=bind,src={source},dst={probe},readonly" in binds
    assert argv[-4:] == ["python3", "-I", "-B", probe]
    assert f"type=bind,src={temporary},dst=/tmp" in binds
    targets = {Path(bind.split(",dst=")[1].split(",")[0]) for bind in binds}
    for target in targets:
        assert targets.isdisjoint(target.parents)


def test_mount_targets_inside_tmp_belong_to_the_caller(monkeypatch, tmp_path):
    # The Git folder of a linked worktree is a mount of its own.
    git = "/tmp/a/.git/worktrees/b\n/tmp/a/.git\n/tmp/a/b\n"
    monkeypatch.setattr(subprocess, "check_output", lambda *_, **__: git)
    paths = Path("/tmp/a/b"), Path("/environment"), tmp_path
    temporary = tmp_path / "tmp"
    ci_image.run_command(*paths, "image", "working-tree", ["true"], temporary)
    # Docker would create them as root, and the clean-up would fail.
    assert (temporary / "a/b").is_dir()
    assert (temporary / "a/.git").is_dir()


def test_provisioning_publishes_a_frozen_environment(tmp_path, monkeypatch):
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

    monkeypatch.setattr(ci_image, "git_mounts", lambda _checkout: [])
    monkeypatch.setattr(ci_image.subprocess, "run", install)
    cache = tmp_path / "cache"
    identity = "sha256:" + "1" * 64
    provisioned = ci_image.provisioned_environment
    with provisioned(tmp_path, cache, identity) as destination:
        pass
    assert (destination / "inventory.json").read_text() == "{}"
    assert destination.stat().st_mode & 0o222 == 0
    assert not list(cache.glob(".build-*"))

    monkeypatch.setattr(ci_image.subprocess, "run", None)
    with provisioned(tmp_path, cache, identity) as reused:
        assert reused == destination
    # Let pytest unlink the inventory when it cleans up the temporary path.
    destination.chmod(0o755)


def test_disk_tmp_replaces_the_tmpfs(tmp_path):
    args = ci_image.docker_run("none", temporary_at_tmp=tmp_path)
    assert f"type=bind,src={tmp_path},dst=/tmp" in args
    assert not any(value.startswith("/tmp:") for value in args)
    assert "--read-only" in args


@pytest.mark.parametrize(
    ("chosen", "shown", "expected"),
    [
        pytest.param(range(8), "4-7\n4-7\n", [], id="no choice"),
        pytest.param([4, 5], "4-7\n4-7\n", ["4,5"], id="inside the slice"),
        pytest.param([3, 4], "4-7\n4-7\n", ["4"], id="partly inside"),
        pytest.param([1, 6], "\n0-1 6\n", ["1,6"], id="idle slice"),
        pytest.param([4, 5], "4-5\n0-5\n", ["4,5"], id="parent slice"),
        pytest.param([0, 1], "\n\n", ["0,1"], id="no slice"),
        pytest.param([0, 1], None, ["0,1"], id="no systemd"),
    ],
)
def test_containers_stay_on_the_cpus_of_the_caller(
    monkeypatch, chosen, shown, expected
):
    def systemctl(command, **_):
        assert command[-1] == ci_image.CI_SLICE
        if shown is None:
            raise FileNotFoundError(command[0])
        return subprocess.CompletedProcess(command, 0, shown)

    monkeypatch.setattr(os, "sched_getaffinity", lambda _: set(chosen))
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.setattr(ci_image.subprocess, "run", systemctl)
    args = ci_image.docker_run("none")
    found = [
        after
        for name, after in zip(args, args[1:], strict=False)
        if name == "--cpuset-cpus"
    ]
    assert found == expected


def test_a_run_stops_when_the_caller_chose_no_ci_cpu(monkeypatch):
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: {0, 1})
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.setattr(ci_image, "slice_cpus", lambda: {4, 5, 6})
    with pytest.raises(ValueError, match=r"CI on CPUs 4,5,6.* chose 0,1;"):
        ci_image.docker_run("none")


@pytest.fixture(params=["default", "configured"])
def cache(request, tmp_path, monkeypatch):
    monkeypatch.setattr(ci_image, "LOCAL_CACHE_ROOT", tmp_path)
    if request.param == "default":
        monkeypatch.delenv("CI_IMAGE_CACHE", raising=False)
        return tmp_path / f"depositarai-ci-cache-{os.getuid()}"
    monkeypatch.setenv("CI_IMAGE_CACHE", str(tmp_path / "parent/chosen"))
    (tmp_path / "parent").mkdir()
    return tmp_path / "parent/chosen"


def test_a_missing_cache_is_created_for_the_caller_only(cache):
    assert ci_image.cache_dir() == cache
    assert stat.S_IMODE(cache.stat().st_mode) == 0o700


def test_a_cache_that_only_the_caller_can_write_to_is_used(cache):
    cache.mkdir()
    cache.chmod(0o755)
    assert ci_image.cache_dir() == cache


@pytest.mark.parametrize(
    "kind", ["group", "world", "symlink", "dangling", "file", "owner"]
)
def test_a_cache_that_somebody_else_could_change_is_refused(
    cache, tmp_path, monkeypatch, kind
):
    target = tmp_path / "elsewhere"
    if kind in {"symlink", "dangling"}:
        cache.symlink_to(target)
    if kind == "symlink":
        target.mkdir(mode=0o700)
    elif kind == "file":
        cache.touch(mode=0o600)
    elif kind != "dangling":
        cache.mkdir()
        cache.chmod({"group": 0o770, "world": 0o707}.get(kind, 0o700))
    if kind == "owner":
        account = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: account + 1)
    with pytest.raises(ValueError, match="CI cache .* rename it") as refused:
        ci_image.cache_dir()
    assert str(tmp_path) in str(refused.value)
    assert not list(target.glob("*"))
