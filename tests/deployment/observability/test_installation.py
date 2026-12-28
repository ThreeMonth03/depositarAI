"""Follow the pages of the monitoring, and count its alarms."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from depositarai.operations.shared.kubernetes_yaml import objects
from depositarai.operations.shared.paths import repository_root
from tests.deployment.k3s.install.monitoring import promised
from tests.support.handbook import commands_under

from .mounts import workload

ROOT = repository_root()
README = "../../../deploy/charts/observability/README.md"
SMALL = "monitoring.md"
FIXTURES = Path(__file__).with_name("fixtures")
ALARMS = "Alarms about certificates and searches"
SECRETS = {
    "inputs": {
        "catalogTLS": "catalogtls-1",
        "gatewayTLS": "gatewaytls-1",
        "entryTLS": "",
    },
    "entry": {"proxy": {"tls": "listener-tls"}},
}
HELM = shutil.which("helm")
pytestmark = pytest.mark.skipif(not HELM, reason="offline Helm required")


@pytest.fixture
def follow(tmp_path):
    """Run blocks of the pages where nothing is installed."""
    tools = tmp_path / "tools"
    tools.mkdir()
    (tmp_path / "my-site").mkdir()
    for name in ("k3s", "kubectl", "sudo", "curl"):
        (tools / name).symlink_to(FIXTURES / "node.sh")
    (tools / "helm").symlink_to(FIXTURES / "helm.py")

    def run(*blocks, site=SECRETS):
        names = commands_under(SMALL, "Monitor a small site")
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", "\n".join((names, *blocks))],
            cwd=ROOT,
            env={
                **os.environ,
                "HOME": str(tmp_path),
                "PATH": f"{tools}:{os.environ['PATH']}",
                "REAL_HELM": HELM,
                "SITE_NAMESPACE": "library",
                "HELM_RELEASE": "site",
                "SITE_VALUES": json.dumps(site),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    return run


@pytest.fixture
def settings(tmp_path):
    return tmp_path / "my-site/monitoring.yaml"


@pytest.fixture
def installed(follow, tmp_path):
    """Install the full monitoring, and return what Kubernetes gets."""
    follow(
        commands_under(SMALL, "1. Let it read the numbers"),
        commands_under(README, "Install it"),
        commands_under(README, "Install it", block=2),
    )
    return tmp_path / "installed.yaml"


def alarms(manifest):
    return promised(manifest.read_text())[1]


def images(manifest):
    return {
        container["image"]
        for item in objects(manifest.read_text())
        if item["kind"] in ("Deployment", "StatefulSet")
        for pod in [item["spec"]["template"]["spec"]]
        for container in pod.get("initContainers", []) + pod["containers"]
    }


def with_secrets(follow, settings, site=SECRETS):
    line = follow(commands_under(README, ALARMS), site=site)
    settings.write_text(settings.read_text() + line)


def test_the_pages_lead_to_every_alarm(follow, installed, settings):
    assert len(alarms(installed)) == 8
    with_secrets(follow, settings)
    names = yaml.safe_load(settings.read_text())["productHealth"]
    assert names == {
        "secretNames": ["catalogtls-1", "gatewaytls-1", "listener-tls"]
    }
    follow(commands_under(README, "Change a setting"))
    files = ROOT / "deploy/charts/observability/files"
    shipped = {
        rule["uid"]
        for file in files.glob("*alert*")
        for group in yaml.safe_load(file.read_text())["groups"]
        for rule in group["rules"]
    }
    assert alarms(installed).keys() == shipped
    assert len(shipped) == 14


def test_an_update_turns_on_what_the_new_version_brings(
    follow, installed, settings, tmp_path
):
    """Helm keeps the settings of the version that somebody installed."""
    earlier = tmp_path / "values-observability.yaml"
    earlier.write_text(
        "collectLogs: true\n"
        "grafana: {credentialsSecret: old, provisionAbuseAlerts: true}\n"
    )
    own = settings.read_text().replace("scrapeWithdrawals: true\n", "")
    settings.write_text(own)
    block = commands_under(README, "Install it", block=2)
    follow(block.replace("deploy/k3s/values-observability.yaml", str(earlier)))
    assert len(alarms(installed)) == 3
    with_secrets(follow, settings)
    follow(commands_under(README, "Change a setting"))
    assert len(alarms(installed)) == 14


def test_an_update_gets_the_images_of_the_new_settings(
    follow, settings, tmp_path
):
    installed = tmp_path / "installed.yaml"
    follow(
        commands_under(SMALL, "1. Let it read the numbers"),
        commands_under(SMALL, "5. Install it"),
    )
    small = images(installed)
    follow(commands_under(README, "Install it"))
    pulled = follow(commands_under(README, "Change a setting"))
    # The logs need programs that the small monitoring doesn't have.
    assert images(installed) > small
    assert {line.split()[-1] for line in pulled.splitlines()} == images(
        installed
    )


@pytest.mark.parametrize(
    "page", ["alarms-by-e-mail", "alarms-by-e-mail.zh-TW"]
)
def test_each_alarm_that_is_on_gets_a_check(follow, installed, settings, page):
    def checks():
        block = commands_under(f"{page}.md", heading, "bash", 2)
        return follow("export api_key=key", block).splitlines()

    heading = "Set it up" if page == "alarms-by-e-mail" else "設定步驟"
    assert len(checks()) == 10
    with_secrets(follow, settings)
    values = yaml.safe_load(settings.read_text())
    values |= yaml.safe_load(commands_under(f"{page}.md", heading, "yaml"))
    settings.write_text(yaml.safe_dump(values))
    before = installed.read_text()
    follow(commands_under(f"{page}.md", heading, "sh", 2))
    assert "library" in before
    assert workload(list(objects(installed.read_text())), "alloy")[1][
        "env"
    ] == [{"name": "PRODUCT_NAMESPACE", "value": "library"}]
    # The sign of life is a rule now, but no alarm.
    written = checks()
    assert len(written) == 16
    assert [line for line in written if "depositar-grafana" in line] == [
        "depositar-grafana 300 Grafana"
    ]
    assert {
        f"{uid} 31536000 {title}"
        for uid, title in alarms(installed).items()
        if uid != "depositar-grafana"
    } < set(written)


def test_a_site_without_certificates_gets_an_empty_list(follow, settings):
    settings.touch()
    with_secrets(follow, settings, site={"inputs": {"catalogTLS": None}})
    assert yaml.safe_load(settings.read_text()) == {
        "productHealth": {"secretNames": []}
    }


def test_the_full_monitoring_keeps_the_settings_of_the_small_one(
    follow, tmp_path, settings
):
    page = "alarms-by-e-mail.md"
    follow(
        commands_under(SMALL, "1. Let it read the numbers"),
        commands_under(SMALL, "5. Install it"),
    )
    email = commands_under(page, "Set it up", "yaml")
    values = yaml.safe_load(settings.read_text()) | yaml.safe_load(email)
    settings.write_text(yaml.safe_dump(values))
    follow(
        commands_under(README, "Install it"),
        commands_under(README, "Install it", block=2),
    )
    grafana = str(
        workload(
            list(objects((tmp_path / "installed.yaml").read_text())), "grafana"
        )[0]
    )
    for secret in ("depositarai-healthchecks", "depositarai-metrics-grafana"):
        assert secret in grafana


def test_the_small_monitoring_can_become_the_full_one(
    follow, installed, settings, tmp_path
):
    """Kubernetes refuses to change these fields of a StatefulSet."""

    fields = ("selector", "serviceName", "volumeClaimTemplates")

    def fixed():
        return {
            item["metadata"]["name"]: [item["spec"][field] for field in fields]
            for item in objects(installed.read_text())
            if item["kind"] == "StatefulSet"
        }

    (line,) = [
        words
        for words in (ROOT / "deploy/charts/observability/README.md")
        .read_text()
        .split("`")
        if words.startswith("metrics: {quotaGiB")
    ]
    settings.write_text(f"{settings.read_text()}{line}\n")
    follow(commands_under(README, "Install it", block=2))
    full = fixed()
    follow(commands_under(SMALL, "5. Install it"))
    small = fixed()
    assert set(small) < set(full)
    assert small == {name: full[name] for name in small}
