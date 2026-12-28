"""Run the page of the monitoring with stand-ins for the machine."""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from depositarai.operations.shared.kubernetes_yaml import objects
from depositarai.operations.shared.paths import repository_root
from tests.deployment.observability.mounts import workload
from tests.support.handbook import PAGES, commands_under

from . import monitoring


def commands(heading, block=1):
    return commands_under("monitoring.md", heading, block=block)


# What an operator installed, with a setting that no file has any more.
INSTALLED = {
    "collectLogs": False,
    "scrapeWithdrawals": True,
    "productNamespace": "library",
}
HELM = """
case $1 in
  get) echo "$INSTALLED" ;;
  upgrade) echo "helm $*" ;;
  *) exec "$REAL_HELM" "$@" ;;
esac"""
# The hosted test has these two functions.
TRIAL = """
source tests/deployment/k3s/install/monitoring.sh
ours() { [[ $1 != monitoring ]] || echo 'Log in.'; }
follow() { eval "$("$PYTHON" -m tests.deployment.k3s.install.page "$@")"; }
alarm firing"""


@pytest.fixture
def machine(tmp_path):
    """Run commands of the page with Helm, but without Kubernetes and sudo."""
    kubectl = Path(__file__).parents[1] / "fixtures/monitoring_kubectl.sh"
    shutil.copy(kubectl, tmp_path / "kubectl")
    # sudo doesn't look where k3s is, so it needs the path.
    sudo = '[[ $1 == /*/k3s && ! -v NO_IMAGE ]] && echo "k3s ${*:2}"'
    programs = {"sudo": sudo, "k3s": "", "helm": HELM}
    for name, body in programs.items():
        (tmp_path / name).write_text(f"#!/bin/bash\n{body}\n")
        (tmp_path / name).chmod(0o755)
    (tmp_path / "my-site").mkdir()
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "SITE_NAMESPACE": "library",
        "REAL_HELM": shutil.which("helm") or "",
        "INSTALLED": json.dumps(INSTALLED),
    }

    def run(*blocks, check=True, **settings):
        script = "\n".join((commands("Monitor a small site"), *blocks))
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", script],
            cwd=repository_root(),
            env=env | settings,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=check,
            timeout=45,
        ).stdout

    run(commands("1. Let it read the numbers"))
    return run


@pytest.fixture
def manifest(machine):
    show = commands("4. Get the images").split("|\n  sed", 1)[0]
    return machine(show)


def test_both_languages_have_the_same_commands():
    fences = r"^ *```\w+\n[\s\S]*?```$"
    en, zh = (
        re.findall(fences, (PAGES / name).read_text(), re.M)
        for name in ("monitoring.md", "monitoring.zh-TW.md")
    )
    assert len(en) == 15
    assert en == zh


def test_the_page_gets_the_image_of_every_container(machine, manifest):
    pulls = machine(commands("4. Get the images")).splitlines()
    items = list(objects(manifest))
    pods = [workload(items, role)[0] for role in ("metrics", "grafana")]
    images = {
        container["image"]
        for pod in pods
        for container in pod["initContainers"] + pod["containers"]
    }
    assert set(pulls) == {f"k3s crictl pull {image}" for image in images}


def test_an_update_keeps_the_installed_settings(machine, manifest, tmp_path):
    first = machine(commands("4. Get the images")).splitlines()
    (tmp_path / "my-site/monitoring.yaml").unlink()
    *pulls, upgrade = machine(commands("Update it")).splitlines()
    assert pulls == first
    assert "--reset-then-reuse-values" in upgrade


@pytest.mark.parametrize(
    ("page", "heading"),
    [
        ("monitoring.md", "Update it"),
        (
            "../../../deploy/charts/observability/README.md",
            "Change a setting",
        ),
    ],
)
def test_no_update_starts_without_its_images(machine, page, heading):
    # The shell of an operator goes on after a failure.
    block = ("set +eo pipefail", commands_under(page, heading))
    assert "helm upgrade" in machine(*block)
    assert "helm upgrade" not in machine(*block, check=False, NO_IMAGE="yes")


def test_the_way_is_closed_without_other_programs(machine):
    left = machine(
        "sleep 30 & other=$!",
        commands("See that it works"),
        commands("See that it works", 4),
        'wait "$prometheus_way" "$grafana_way" || true',
        'jobs -rp | grep -x "$other" && kill "$other"',
    )
    assert left.splitlines()[-1].isdigit()


@pytest.mark.parametrize("taken", ["", "9090", "3000"])
def test_the_trial_logs_in_only_with_both_ports(machine, tmp_path, taken):
    shown = machine(
        TRIAL, check=False, TAKEN=taken or "none", PYTHON=sys.executable
    )
    assert ("Log in." in shown) == (not taken)
    assert ("already in use" in shown) == bool(taken)
    for process in (tmp_path / "open").read_text().split():
        assert not Path("/proc", process).exists()


def test_the_small_monitoring_has_three_targets_and_three_alarms(manifest):
    targets, alarms = monitoring.promised(manifest)
    assert targets == {
        (job, f"{host}:{port}")
        for job, host, port in (
            ("prometheus", "metrics-obs-metrics", 9090),
            ("grafana", "metrics-obs-grafana", 3000),
            ("conversation-eligibility", "conversation-api.library.svc", 8000),
        )
    }
    assert set(alarms) == {
        "depositar-eligibility-stale",
        "depositar-model-stalled",
        "depositar-model-off-gpu",
    }


def test_the_trial_names_what_the_monitoring_lacks(manifest):
    targets, alarms = monitoring.promised(manifest)
    now = datetime.now(UTC)
    up = [
        {"labels": {"job": job, "instance": address}, "health": "up"}
        for job, address in targets
    ]
    rules = [{"uid": uid, "title": title} for uid, title in alarms.items()]
    states = [
        {
            "name": title,
            "state": "firing" if uid == monitoring.ALARM else "inactive",
            "health": "ok",
            "lastEvaluation": now.isoformat(),
        }
        for uid, title in alarms.items()
    ]

    def missing(state="firing", since=now, up=up, rules=rules, states=states):
        replies = {
            monitoring.TARGETS: {"data": {"activeTargets": up}},
            monitoring.RULES: rules,
            monitoring.STATES: {"data": {"groups": [{"rules": states}]}},
        }
        return monitoring.missing(
            lambda _port, path: replies[path], targets, alarms, state, since
        )

    assert missing() is None
    empty = [
        {**row, "health": "nodata"}
        if row["name"] == alarms[monitoring.MAY_LACK_DATA]
        else row
        for row in states
    ]
    assert missing(states=empty) is None
    down = {**up[0], "health": "down"}
    failed = [{**row, "health": "error"} for row in states]
    empty = [{**row, "health": "nodata"} for row in states]
    late = (now + timedelta(seconds=1)).isoformat()
    waiting = [
        {**row, "lastEvaluation": late} if n else row
        for n, row in enumerate(states)
    ]
    for problem, text in (
        (missing(up=[down, *up[1:]]), "Prometheus reads"),
        (missing(up=[down, *up]), "Prometheus reads"),
        (missing(up=[up[0], *up]), "Prometheus reads"),
        (missing(rules=rules[1:]), "doesn't have the alarms"),
        (missing(states=failed), "hasn't evaluated"),
        (missing(states=empty), "hasn't evaluated"),
        (missing(states=waiting, since=now + timedelta(seconds=1)), "hasn't"),
        (missing("inactive"), "is firing"),
        (missing(since=now + timedelta(seconds=1)), "hasn't evaluated"),
    ):
        assert text in (problem or "")
