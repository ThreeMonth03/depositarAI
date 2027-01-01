"""Run the release script with stand-ins for Git, Helm, kubectl and Python."""

import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from depositarai.operations.deployment import storage
from depositarai.operations.deployment.release import start
from depositarai.operations.shared.paths import repository_root

SCRIPT = repository_root() / "scripts/operations/k3s-release.sh"
TOOLS = Path(__file__).parents[1] / "fixtures/release_tools.sh"
COMMANDS = (
    "git",
    "helm",
    "k3s",
    "nvidia-smi",
    "id",
    "kubectl",
    "python3",
    "sudo",
    "systemctl",
    "systemd-run",
)
REVISION = "a" * 40
INSTALLED = "b" * 40
SLOT = "refresh.slot=0123456789abcdef"
REPOSITORY = "https://github.com/ThreeMonth03/depositarAI.git"
RELEASE = "python3 -B -m depositarai.operations.deployment.release.run shadow"
HELP = "See docs/guide/operations/release.md#how-it-ended."
AS_BEFORE = f"Result: the site is as it was before this release. {HELP}"
NOT_SURE = (
    "Result: it isn't sure which version runs. Leave the maintenance page on. "
    + HELP
)


@pytest.fixture
def run(tmp_path):
    tools = tmp_path / "state/tools/bin"
    tools.mkdir(parents=True)
    refresh = tmp_path / "refresh"
    refresh.mkdir()
    for name in COMMANDS:
        (tools / name).symlink_to(TOOLS)
    (tools / "jq").symlink_to(shutil.which("jq"))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    log = tmp_path / "commands.log"
    environment = {
        "PATH": f"{tools}:{os.defpath}",
        "TMPDIR": str(scratch),
        "HOME": str(tmp_path),
        "COMMAND_LOG": str(log),
        "REVISION": REVISION,
        "INSTALLED": INSTALLED,
        "REAL_PYTHON": sys.executable,
        "REAL_HELM": shutil.which("helm"),
        "KUBECONFIG": "/kubeconfig",
        "STATE_DIRECTORY": str(tmp_path / "state"),
        "LAUNCHED_IN": str(tmp_path / "state"),
        "REPOSITORY_ROOT": str(repository_root()),
        "K3S_IMAGE_STORE": "/images",
    }
    # Measure the launcher too, which runs in its own process.
    for name, value in os.environ.items():
        if name.startswith("COVERAGE_"):
            environment[name] = value

    def release(
        *arguments,
        root=refresh,
        labels=("shadow", "site"),
        last=(),
        locks=(),
        file="private.yaml",
        options=None,
        **changes,
    ):
        log.write_text("")
        if options is None:
            options = (root, "-f", file, *last)
        options = (*labels, *options)
        result = subprocess.run(
            ["bash", str(SCRIPT), *arguments, *options],
            env=environment | changes,
            capture_output=True,
            text=True,
            timeout=30,
            pass_fds=locks,
            start_new_session=True,  # A test can stop the whole group.
        )
        assert list(scratch.iterdir()) == []
        return result, log.read_text().splitlines()

    return release


def test_a_release_pulls_the_images_before_it_changes_the_site(run, tmp_path):
    # A Pod that stays behind doesn't fail the release.
    result, commands = run(
        CLEANUP_FAILS="1", last=("--set-file", "cutover.nodeName=name")
    )
    assert result.returncode == 0, result.stderr
    order = [
        "git status",
        "git merge-base",
        "git rev-parse",
        "release.settings --check-site site -f private.yaml",
        "image_registry",
        "helm get values",
        f"release.run --check-refresh-units {tmp_path}/refresh",
        f"git archive {INSTALLED} deploy/k3s/chart",
        f"--active-refresh-slot {tmp_path}/refresh",
        "release.settings site ",
        "helm template",
        "kubectl get nodes",
        "image-filesystem.py reserve /images",
        "kubectl delete pod/image-pull --namespace site",
        "image-filesystem.py guard /images kubectl create",
        "kubectl create --namespace site",
        "kubectl wait pod/image-pull --namespace site",
        "--kubeconfig /kubeconfig --namespace site --refresh-root "
        f"{tmp_path}/refresh",
        "image-filesystem.py guard /images python3",
        RELEASE,
        "kubectl delete pod/image-pull --namespace site",
    ]
    assert len(commands) == len(order)
    for command, text in zip(commands, order, strict=True):
        assert text in command
    # Only the merger reads the options. Preview and upgrade use its files.
    merged, preview = commands[9:11]
    assert "--kube-version " in preview
    assert f"--set-string sourceRevision={REVISION} -f " in merged
    assert "values.json -f private.yaml --set-file cutover.nodeName=" in merged
    assert merged.endswith(f"images.json --set-string {SLOT}")
    work = merged.split()[5]
    for command in (preview, commands[-2]):
        assert command.endswith(
            f"-f {work}/normalized.json -f {work}/settings.json"
        )
        assert "--set" not in command
    pull = json.loads((tmp_path / "commands.log.pod").read_text())
    assert pull["spec"]["securityContext"]["supplementalGroupsPolicy"] == (
        "Strict"
    )
    values = json.loads((tmp_path / "commands.log.values").read_text())
    assert values["images"] == {"frontMachineListener": "own@sha256:pin"}
    assert values["nameOverride"] == "depositarai-shadow"
    assert values["inputs"] == {"notice": "own"}
    assert values["monitoringAccess"] == {"release": "own"}
    assert values["refresh"] == {"firstSlot": "seed"}
    assert "notice" not in values
    assert f"{REVISION} after {INSTALLED}\n/kubeconfig\n" in result.stdout


@pytest.fixture
def launch(run):
    def launch(*arguments, **changes):
        return run(*arguments, STATE_DIRECTORY="", **changes)

    return launch


def test_root_releases_from_a_checkout_that_only_root_can_change(
    launch, tmp_path
):
    state = tmp_path / "state"
    result, commands = launch(last=("--set", "note=$HOME"))
    assert result.returncode == 0, result.stderr
    as_root = {line.split()[1] for line in commands if line[:5] == "sudo "}
    assert as_root == {"systemd-run", "systemctl"}
    [unit] = [line for line in commands if "sudo" in line and "uid" in line]
    assert "--uid=root " in unit
    assert "--property=StateDirectory=depositarai-release " in unit
    assert "RuntimeMaxSec=80min" in unit
    assert "--setenv=K3S_IMAGE_STORE=/images " in unit
    assert "note=$$HOME" in "\n".join(commands)
    [release] = [line for line in commands if line.startswith(RELEASE)]
    assert "note=$HOME" not in release
    assert "\n/etc/rancher/k3s/k3s.yaml\n" in result.stdout
    [clone] = [line for line in commands if line.startswith("git clone")]
    assert f" {REPOSITORY} " in clone
    assert f"install tools in {state}" in commands
    # The command ends with the status of the unit.
    result, commands = launch(PENDING="1")
    assert result.returncode == 1
    assert result.stderr.splitlines()[-2].startswith(
        "depositarAI step=release.refresh outcome=failed"
    )
    assert "step=release.launch" not in result.stderr


def test_the_release_measures_the_same_image_disk_as_site(monkeypatch):
    monkeypatch.delenv("K3S_IMAGE_STORE", raising=False)
    command = start.unit_command(["shadow", "site", "/refresh"])
    images = storage._paths(None, {})["images"]
    assert f"--setenv=K3S_IMAGE_STORE={images}" in command


@pytest.mark.parametrize("given", [(), ("-f", "private.yaml")])
def test_a_missing_refresh_root_leads_to_the_way_without_one(run, given):
    # make drops the empty argument, so the next option takes its place.
    result, commands = run(options=given)
    assert (result.returncode, commands) == (1, ["git rev-parse HEAD"])
    assert "release.md#without-a-refresh" in result.stderr
    assert "Result: the site is as it was" in result.stderr


def test_launcher_keeps_the_line_from_the_journal(launch):
    line = "depositarAI step=release.refresh outcome=failed commit=?"
    result, _ = launch(NOT_ON_MAIN="1", JOURNAL_LINE=line)
    assert result.returncode == 1
    assert line in result.stderr
    assert "step=release.launch" not in result.stderr


def test_only_a_release_needs_the_lock_of_the_refresh(launch, tmp_path):
    flock = tmp_path / "state/tools/bin/flock"
    flock.write_text('#!/bin/sh\nshift\nexec /usr/bin/flock --nonblock "$@"\n')
    flock.chmod(0o755)
    descriptor = os.open(tmp_path / "refresh", os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        result, commands = launch(last=("--description", "--pull-only"))
        assert f"probably runs: {tmp_path}/refresh stays" in result.stderr
        assert result.returncode == 1
        assert not any(line.startswith("git clone") for line in commands)
        assert launch("--pull-only")[0].returncode == 0
    finally:
        os.close(descriptor)
    result, commands = launch()
    assert result.returncode == 0, result.stderr
    assert any(line.startswith(RELEASE) for line in commands)
    # From this check to the end, no program of the night can start.
    assert [line for line in commands if line.startswith("locked")] == [
        "locked: units",
        "locked: release",
    ]


def test_the_command_install_releases_as_its_user(launch, tmp_path):
    """Its user has the kubeconfig and holds the lock of the refresh."""
    folder = tmp_path / "refresh"
    lock, other = (os.open(folder, os.O_RDONLY) for _ in range(2))
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Without the lock, nobody gets around the check of the units.
        for wrong in ("", str(other)):
            result, commands = launch(
                "--only-given", SITE_FOLDER_LOCK_FD=wrong, locks=(other,)
            )
            assert result.returncode == 1
            assert "SITE_FOLDER_LOCK_FD" in result.stderr
            assert "site folder" in result.stderr
            assert "install" in result.stderr
            assert not any("--active-refresh-slot" in row for row in commands)
        result, commands = launch(
            "--only-given", SITE_FOLDER_LOCK_FD=str(lock), locks=(lock,)
        )
    finally:
        os.close(lock)
        os.close(other)
    assert result.returncode == 0, result.stderr
    assert not any(line.startswith(("sudo", "git clone")) for line in commands)
    # So no refresh can start, and its timers may stay on.
    assert not any("--check-refresh-units" in line for line in commands)
    assert any("--active-refresh-slot" in line for line in commands)
    assert any(line.startswith(RELEASE) for line in commands)


def test_the_lock_of_the_refresh_is_a_folder(launch, tmp_path):
    root = tmp_path / "file"
    root.touch()
    result, commands = launch(root=root)
    assert result.returncode == 1
    assert "Not a directory" in result.stderr
    support, end = result.stderr.splitlines()[-2:]
    assert support.startswith("depositarAI step=release.launch ")
    assert end == NOT_SURE
    assert not any(line.startswith("git clone") for line in commands)


def test_a_failed_identity_check_stops_before_launch(launch, tmp_path):
    own = tmp_path / "own"
    own.mkdir()
    result, commands = launch(ID_FAILS="1", work=str(own), pod="other")
    assert own.is_dir()
    assert result.returncode == 1
    assert commands == ["id -u", "git rev-parse HEAD"]


def test_root_does_not_start_a_release(launch):
    result, commands = launch(CALLER_UID="0")
    assert "not as root" in result.stderr
    assert (result.returncode, commands) == (
        1,
        ["id -u", "git rev-parse HEAD"],
    )


def test_release_reports_the_failed_step_after_cleanup(run):
    private = "private input with spaces"
    result, _ = run(
        PULL_FAILS="7",
        KUBECONFIG=private,
        K3S_VERSION="k3s version v1.36.7+k3s1 (01234567)",
        HELM_VERSION="v3.21.4+gabc1234",
        CARDS="24576\n8192",
    )
    assert result.returncode == 1
    assert result.stderr.splitlines()[-2] == (
        f"depositarAI step=release.pull outcome=failed commit={REVISION} "
        "k3s=v1.36.7+k3s1 helm=v3.21.4 cards=2 MiB=24576,8192"
    )
    result, _ = run(
        NO_VALUES=private,
        REVISION=private,
        K3S_VERSION="k3s version v1.36.7+k3s1 " + private,
        HELM_VERSION="v3.21.4+" + private,
        CARDS="8192\n" + private,
    )
    assert result.returncode == 1
    assert result.stderr.splitlines()[-2] == (
        "depositarAI step=release.settings outcome=failed commit=? "
        "k3s=? helm=? cards=? MiB=?"
    )


@pytest.mark.parametrize(
    ("failure", "status", "end"),
    [
        ({"PULL_FAILS": "1"}, 1, AS_BEFORE),
        ({"PULL_FAILS": "TERM"}, 143, AS_BEFORE),
        # The release has gone back by itself, and has seen it.
        ({"RELEASE_FAILS": "1"}, 1, AS_BEFORE),
        ({"RELEASE_FAILS": "3"}, 3, NOT_SURE),
        ({"RELEASE_FAILS": "137"}, 137, NOT_SURE),
        ({"RELEASE_FAILS": "INT"}, 130, NOT_SURE),
        ({"RELEASE_FAILS": "TERM"}, 143, NOT_SURE),
        ({"RELEASE_FAILS": "HUP"}, 143, NOT_SURE),
        ({"RELEASE_FAILS": "QUIT"}, None, NOT_SURE),
    ],
)
def test_a_failed_release_names_no_version(run, failure, status, end):
    result, _ = run(**failure)
    assert status in (result.returncode, None)
    results = (result.stdout + result.stderr).split("Result: ")[1:]
    assert ["Result: " + line.rstrip() for line in results] == [end]


def test_a_release_ends_with_the_version_that_runs(run):
    result, _ = run()
    assert result.stdout.splitlines()[-1] == (
        f"Result: the new version runs, {REVISION[:12]}."
    )


def test_only_a_release_of_its_own_says_how_it_ended(run):
    """install can need two of them, and a look at the changes is none."""
    for option in ("--pull-only", "--only-given"):
        for failure in ({}, {"PULL_FAILS": "1"}, {"PULL_FAILS": "TERM"}):
            result, _ = run(option, root="", **failure)
            assert bool(result.returncode) == bool(failure)
            assert "Result: " not in result.stdout + result.stderr


def test_a_checkout_that_stops_does_not_name_a_version(launch):
    result, _ = launch(NOT_ON_MAIN="1")
    assert result.returncode == 1
    assert result.stderr.splitlines()[-1] == NOT_SURE


def test_the_release_goes_on_without_the_shell_that_started_it(
    monkeypatch, capsys
):
    def interrupted(_arguments):
        raise KeyboardInterrupt

    monkeypatch.setattr(start, "_launch", interrupted)
    assert start.main("shadow", "site", "/refresh") == 130
    support, end = capsys.readouterr().err.splitlines()
    assert "step=release.launch outcome=interrupted" in support
    assert "the release goes on without this shell" in end


def test_a_failed_read_of_the_values_is_not_a_first_installation(run):
    result, commands = run(root="", NO_VALUES="cluster unreachable")
    assert (
        "can't read the installed values. Check the cluster" in result.stderr
    )
    assert "Error: cluster" not in result.stderr
    assert result.returncode == 1
    assert "helm get values" in commands[-1]


def test_reading_values_reports_the_cause_without_the_address(run):
    result, _ = run(root="", NO_VALUES="connection refused MARKER_MARKER")
    assert "connection refused" in result.stderr
    assert "MARKER_MARKER" not in result.stderr


def test_cached_images_need_no_reserve(run):
    result, commands = run(NO_SPACE="1", CACHED="1")
    assert result.returncode == 0, result.stderr
    assert not any("reserve" in line for line in commands)


def test_the_pod_only_downloads_the_published_images(run, tmp_path):
    result, commands = run("--pull-only")
    assert result.returncode == 0, result.stderr
    assert "can take up to 30 minutes." in result.stdout
    assert commands[-2] == (
        "kubectl wait pod/image-pull --namespace site --timeout=30m "
        "--for=jsonpath={.status.phase}=Succeeded"
    )
    for deletion in (commands[-1], commands[-5]):
        assert "--ignore-not-found --request-timeout=60s" in deletion
    assert "kubectl delete pod/image-pull" in commands[-1]
    assert not any("release.run" in line for line in commands)
    assert any(
        "release.settings --pull-only site " in line for line in commands
    )
    pod = json.loads((tmp_path / "commands.log.pod").read_text())
    assert [
        (item["name"], item["image"], item["command"])
        for item in pod["spec"]["containers"]
    ] == [
        ("web", "web@sha256:new", ["true"]),
        ("reranker", "reranker@sha256:same", ["true"]),
    ]


def test_the_preview_stops_at_a_value_that_the_chart_refuses(run):
    result, commands = run("--pull-only", VALUE_REFUSED="1")
    assert result.returncode == 1
    assert commands[-1].startswith("helm template")


def test_a_site_without_refresh_needs_no_slot(run):
    result, commands = run(root="", NO_VALUES="release: not found")
    assert result.returncode == 0, result.stderr
    for line in commands:
        assert "--check-refresh-units" not in line
        assert "--active-refresh-slot" not in line
        assert "refresh.slot=" not in line


def test_an_incomplete_request_cannot_start_a_release(run):
    for labels in (("", "site"), ("shadow", "")):
        result, commands = run(labels=labels)
        assert result.returncode != 0
        assert "git status" not in "\n".join(commands)


@pytest.mark.parametrize(
    "error", ["configuration not found", "cannot read release: not found"]
)
def test_only_the_missing_release_error_allows_a_first_install(run, error):
    result, commands = run(root="", NO_VALUES=error)
    assert result.returncode != 0
    assert not any("kubectl create" in line for line in commands)


def test_the_release_handles_spaces_in_its_work_folder(run, tmp_path):
    scratch = tmp_path / "working files"
    scratch.mkdir()
    refresh = tmp_path / "refresh folder"
    refresh.mkdir()
    file = tmp_path / "more values.yaml"
    result, commands = run(
        TMPDIR=str(scratch),
        root=refresh,
        file=file,
        EXPECTED_FILE=str(file),
        EXPECTED_ROOT=str(refresh),
        KUBECONFIG="private settings",
        K3S_IMAGE_STORE="image store",
    )
    assert result.returncode == 0, result.stderr
    assert any(line.startswith(RELEASE) for line in commands)
    assert not list(scratch.iterdir())


def test_a_site_pulls_only_the_images_of_its_parts(run, tmp_path):
    result, _ = run(RERANKER_OFF="")
    assert result.returncode == 0, result.stderr
    pod = json.loads((tmp_path / "commands.log.pod").read_text())
    assert [row["name"] for row in pod["spec"]["containers"]] == ["web"]


def test_only_the_given_values_can_replace_the_installed_ones(run, tmp_path):
    result, _ = run("--only-given", root="")
    assert result.returncode == 0, result.stderr
    values = json.loads((tmp_path / "commands.log.values").read_text())
    assert values == {"images": {}}


def test_a_file_on_its_own_is_still_checked(run):
    result, commands = run("--only-given", root="", SITE_REFUSED="1")
    assert result.returncode == 1
    assert "release.settings --check-site" in commands[-1]
    assert not any("image_registry" in line for line in commands)


def test_a_host_with_a_refresh_timer_needs_the_refresh_root(run, tmp_path):
    units = tmp_path / ".config/systemd/user"
    units.mkdir(parents=True)
    (units / "depositarai-k3s-refresh.timer").touch()
    result, commands = run(root="")
    assert "Pass its refresh root" in result.stderr
    assert (result.returncode, commands) == (1, ["git rev-parse HEAD"])
    assert run()[0].returncode == 0
    # The command install knows itself whether the site has a refresh.
    assert run("--only-given", root="")[0].returncode == 0


@pytest.mark.parametrize(
    ("failure", "last"),
    [
        ({"LOCAL_CHANGES": "?? deploy/k3s/new.yaml"}, "git status"),
        ({"NOT_ON_MAIN": "1"}, "git merge-base"),
        ({"NOT_PUBLISHED": "1"}, "image_registry"),
        ({"SITE_REFUSED": "1"}, "release.settings --check-site"),
        ({"REFRESH_RUNS": "1"}, "--check-refresh-units"),
        ({"PENDING": "1"}, "--active-refresh-slot"),
        ({"NO_POLICY": "1"}, "release.settings site"),
        ({"BAD_REVISION": "1"}, "git rev-parse HEAD"),
        ({"BAD_ARCHIVE": "1"}, "git archive"),
        ({"NO_SLOT": "1"}, "--active-refresh-slot"),
        ({"NO_NODES": "1"}, "kubectl delete pod/image-pull"),
        ({"VALUE_REFUSED": "1"}, "helm template"),
        ({"NO_SPACE": "1"}, "kubectl delete pod/image-pull"),
        ({"FULL_AT": "1"}, "kubectl delete pod/image-pull"),
        ({"PULL_FAILS": "1"}, "kubectl delete pod/image-pull"),
        ({"EXPIRED": "1"}, "kubectl delete pod/image-pull"),
        ({"FULL_AT": "2"}, "kubectl delete pod/image-pull"),
    ],
)
def test_a_failed_check_stops_before_the_release(run, failure, last):
    result, commands = run(**failure)
    assert "MARKER_MARKER" not in result.stdout + result.stderr
    assert result.returncode != 0
    support, end = result.stderr.splitlines()[-2:]
    assert support.startswith("depositarAI step=release.")
    assert end == AS_BEFORE
    if "VALUE_REFUSED" in failure:
        assert "entry.origin must be" in result.stderr
    if "PULL_FAILS" in failure:
        assert any(
            "kubectl describe pod/image-pull" in row for row in commands
        )
    for key, step in (
        ("LOCAL_CHANGES", "checkout"),
        ("NOT_PUBLISHED", "images"),
        ("NO_NODES", "pull"),
        ("EXPIRED", "certificates"),
        ("FULL_AT", "upgrade" if failure.get("FULL_AT") == "2" else "pull"),
    ):
        if key in failure:
            assert f"step=release.{step} " in support
    if commands[-1] == "git rev-parse HEAD":
        commands.pop()  # The last read supplies the support line.
    assert last in commands[-1]
    assert not any(line.startswith(RELEASE) for line in commands)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("keySecret", "MARKER_MARKER"),
        ("address", "https://example.org/?token=MARKER_MARKER"),
    ],
)
def test_release_keeps_secrets_out_of_both_streams(
    run, tmp_path, field, value
):
    file = tmp_path / "site.yaml"
    file.write_text(f"models: {{answer: {{api: openai, {field}: '{value}'}}}}")
    result, commands = run(file=file, REAL_CHECK="1")
    assert result.returncode == 1
    assert "MARKER_MARKER" not in result.stdout + result.stderr
    assert f"models.answer.{field}" in result.stderr
    assert "template options" in commands[-1]
