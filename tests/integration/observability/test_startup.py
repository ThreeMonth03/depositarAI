"""Start each program of the monitoring with the files that its Pod mounts."""

import json
from pathlib import Path
from secrets import token_hex

import pytest
import yaml

from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.observability.mounts import (
    ALERTS,
    Files,
    mounted_files,
    provisioned,
)
from tests.deployment.observability.test_chart import render, workload
from tests.deployment.observability.test_notifications import (
    EVERY_RULE,
    WITH_SECRET,
)

from . import containers
from .probe import check, listed


@pytest.fixture(scope="module")
def items() -> list[dict]:
    result = render(*EVERY_RULE, *WITH_SECRET, "--set", "collectCountry=true")
    assert not result.returncode, result.stderr
    return list(kubernetes_yaml.objects(result.stdout))


@pytest.fixture
def files(items: list[dict]) -> Files:
    return mounted_files(items, *workload(items, "grafana"))


def next_version(files: Files) -> Files:
    """Remove the first rule, rename the second one and add another."""
    changed = files.copy()
    model = yaml.safe_load(files[ALERTS / "model-alerts.yaml"])
    retired = yaml.safe_load(files[ALERTS / "retired-rules.yaml"])
    rules = model["groups"][0]["rules"]
    removed = rules.pop(0)
    rules[0]["title"] += " (renamed)"
    rules.append({**removed, "uid": "fixture-added", "title": "Added"})
    retired["deleteRules"].append({"orgId": 1, "uid": removed["uid"]})
    changed[ALERTS / "model-alerts.yaml"] = yaml.safe_dump(model)
    changed[ALERTS / "retired-rules.yaml"] = yaml.safe_dump(retired)
    return changed


@pytest.mark.docker(job="observability-startup")
def test_grafana_starts_and_upgrades(
    items: list[dict], files: Files, tmp_path: Path
) -> None:
    login = token_hex(32)
    with containers.storage(items, "grafana") as volume:
        # Only an empty database takes the first password. The login of the
        # first start therefore shows that the second one has its database.
        for name, version, password in (
            ("first", files, login),
            ("second", next_version(files), token_hex(32)),
        ):
            containers.run(
                items,
                "grafana",
                tmp_path / name,
                volume,
                files=version,
                login=login,
                first_password=password,
            )


@pytest.mark.docker(job="observability-startup")
@pytest.mark.parametrize(
    "role", ["metrics", "qa", "access", "alloy", "product-health"]
)
def test_monitoring_starts(
    items: list[dict], tmp_path: Path, role: str
) -> None:
    with containers.storage(items, role) as volume:
        containers.run(items, role, tmp_path, volume)


def test_grafana_must_list_everything_that_the_chart_provides(
    files: Files,
) -> None:
    given = provisioned(files)
    prefix = "/api/v1/provisioning/"
    rules, contacts = prefix + "alert-rules", prefix + "contact-points"
    policies = prefix + "policies"
    dashboards = "/api/search?type=dash-db&limit=5000"
    replies = {
        "/api/health": {"database": "ok"},
        rules: given["rules"],
        contacts: given["contacts"],
        policies: given["policies"][0],
        dashboards: given["dashboards"],
    }

    def ask(expected: Files, changed: dict) -> None:
        answers = replies | changed
        check(
            lambda path: json.dumps(answers[path]).encode(),
            "/api/health",
            listed(provisioned(expected)),
        )

    ask(files, {})
    for path, reply, message in (
        (rules, given["rules"][1:], "rules expected"),
        (contacts, given["contacts"][1:], "contacts expected"),
        (
            policies,
            {**given["policies"][0], "routes": []},
            "policies expected",
        ),
        (dashboards, given["dashboards"][1:], "dashboards expected"),
        ("/api/health", {"database": "failed"}, "database"),
    ):
        with pytest.raises(RuntimeError, match=message):
            ask(files, {path: reply})
    with pytest.raises(RuntimeError, match="rules expected"):
        ask(next_version(files), {})
