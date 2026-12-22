"""Run the release script with stand-ins for Git, Helm, kubectl and Python."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

SCRIPT = repository_root() / "scripts/operations/k3s-release.sh"
TOOLS = Path(__file__).with_name("fixtures") / "release_tools.sh"
REVISION = "a" * 40
SLOT = "cutover.refreshSlot=0123456789abcdef"
RELEASE = "python3 -B -m search.operations.deployment.k3s_release shadow"


@pytest.fixture
def run(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("git", "helm", "kubectl", "python3"):
        (tools / name).symlink_to(TOOLS)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    log = tmp_path / "commands.log"
    environment = {
        "PATH": f"{tools}:{Path(shutil.which('jq')).parent}:{os.defpath}",
        "TMPDIR": str(scratch),
        "HOME": str(tmp_path),
        "COMMAND_LOG": str(log),
        "REVISION": REVISION,
        "KUBECONFIG": "/kubeconfig",
        "K3S_IMAGE_STORE": "/images",
        "REFRESH_PYTHON": "/refresh/python",
        "REFRESH_CONFIG": "/refresh/config.json",
    }

    def release(*arguments, root="/refresh", **changes):
        log.write_text("")
        options = ("shadow", "site", root, "-f", "private.yaml")
        result = subprocess.run(
            ["bash", str(SCRIPT), *arguments, *options],
            env=environment | changes,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert list(scratch.iterdir()) == []
        return result, log.read_text().splitlines()

    return release


def test_a_release_pulls_the_images_before_it_changes_the_site(run):
    # A Pod that stays behind doesn't fail the release.
    result, commands = run(CLEANUP_FAILS="1")
    assert result.returncode == 0, result.stderr
    order = [
        "git status",
        "git merge-base",
        "git rev-parse",
        "image_registry",
        "--check-refresh-units /refresh/python /refresh/config.json",
        "--active-refresh-slot /refresh",
        "helm get values",
        "kubectl delete pod/image-pull --namespace site",
        "image-filesystem.py guard /images kubectl create",
        "kubectl create --namespace site",
        "kubectl wait pod/image-pull --namespace site",
        "helm template",
        "--kubeconfig /kubeconfig --namespace site --refresh-root /refresh",
        "image-filesystem.py guard /images python3",
        RELEASE,
        "kubectl delete pod/image-pull --namespace site",
    ]
    assert len(commands) == len(order)
    for command, text in zip(commands, order, strict=True):
        assert text in command
    # Helm uses the last file, and the last --set option.
    commit = f"--set-string sourceRevision={REVISION} -f private.yaml -f "
    assert commit in commands[-2]
    assert commands[-2].endswith(f"images.json --set-string {SLOT}")
    assert [line for line in result.stdout.splitlines() if "web" in line] == [
        '<   "web": "web@sha256:old"',
        '>   "web": "web@sha256:new"',
    ]
    assert result.stdout.endswith(f"\n{REVISION}\n")


def test_the_pod_only_downloads_the_published_images(run, tmp_path):
    result, commands = run("--pull-only")
    assert result.returncode == 0, result.stderr
    assert "kubectl wait" in commands[-2]
    assert "kubectl delete pod/image-pull" in commands[-1]
    assert not any("k3s_release" in line for line in commands)
    pod = json.loads((tmp_path / "commands.log.pod").read_text())
    assert [
        (item["name"], item["image"], item["command"])
        for item in pod["spec"]["containers"]
    ] == [
        ("web", "web@sha256:new", ["true"]),
        ("reranker", "reranker@sha256:same", ["true"]),
    ]


def test_a_site_without_refresh_needs_no_slot(run):
    result, commands = run(root="", REFRESH_CONFIG="", NOT_INSTALLED="1")
    assert result.returncode == 0, result.stderr
    assert not any("-refresh" in line for line in commands)
    assert '>   "reranker": "reranker@sha256:same",' in result.stdout


def test_a_host_with_a_refresh_timer_needs_the_refresh_root(run, tmp_path):
    units = tmp_path / ".config/systemd/user"
    units.mkdir(parents=True)
    (units / "depositarai-k3s-refresh.timer").touch()
    result, commands = run(root="")
    assert "Pass its refresh root" in result.stderr
    assert (result.returncode, commands) == (1, [])
    assert run()[0].returncode == 0


@pytest.mark.parametrize(
    ("failure", "last"),
    [
        ({"LOCAL_CHANGES": "?? deploy/k3s/new.yaml"}, "git status"),
        ({"NOT_ON_MAIN": "1"}, "git merge-base"),
        ({"NOT_PUBLISHED": "1"}, "image_registry"),
        ({"REFRESH_RUNS": "1"}, "--check-refresh-units"),
        ({"PENDING": "1"}, "--active-refresh-slot"),
        ({"FULL_AT": "1"}, "kubectl delete pod/image-pull"),
        ({"PULL_FAILS": "1"}, "kubectl delete pod/image-pull"),
        ({"EXPIRED": "1"}, "kubectl delete pod/image-pull"),
        ({"FULL_AT": "2"}, "kubectl delete pod/image-pull"),
    ],
)
def test_a_failed_check_stops_before_the_release(run, failure, last):
    result, commands = run(**failure)
    assert result.returncode != 0
    assert last in commands[-1]
    assert not any(line.startswith(RELEASE) for line in commands)
