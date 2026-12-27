"""See that the installed monitoring shows what its chart promises."""

import json
import sys
import time
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path

import yaml

from depositarai.operations.shared.kubernetes_yaml import objects
from tests.deployment.observability.mounts import (
    mounted_files,
    provisioned,
    workload,
)
from tests.integration.observability.probe import request

ALARM = "depositar-eligibility-stale"
# It has data only when the site runs a model on a graphics card of its own.
MAY_LACK_DATA = "depositar-model-off-gpu"
TARGETS = "/api/v1/targets"
RULES = "/api/v1/provisioning/alert-rules"
STATES = "/api/prometheus/grafana/api/v1/rules"


def promised(manifest):
    """Return the targets of Prometheus and the alarms by their ID."""
    items = list(objects(manifest))
    prometheus = mounted_files(items, *workload(items, "metrics"))
    (settings,) = (
        yaml.safe_load(text)
        for path, text in prometheus.items()
        if path.name == "prometheus.yaml"
    )
    targets = {
        (job["job_name"], address)
        for job in settings["scrape_configs"]
        for group in job["static_configs"]
        for address in group["targets"]
    }
    grafana = mounted_files(items, *workload(items, "grafana"))
    alarms = {
        rule["uid"]: rule["title"] for rule in provisioned(grafana)["rules"]
    }
    return targets, alarms


def missing(ask, targets, alarms, state, since):
    """Say what isn't as promised yet, or nothing."""
    rows = ask(9090, TARGETS)["data"]["activeTargets"]
    read = sorted(
        (row["labels"]["job"], row["labels"]["instance"], row["health"])
        for row in rows
    )
    if read != sorted((*target, "up") for target in targets):
        return f"Prometheus reads {read}, not {sorted(targets)}"
    if {row["uid"]: row["title"] for row in ask(3000, RULES)} != alarms:
        return f"Grafana doesn't have the alarms {sorted(alarms)}"
    groups = ask(3000, STATES)["data"]["groups"]
    rules = {row["name"]: row for group in groups for row in group["rules"]}
    if waiting := [
        f"{name} ({rules[name]['health']})"
        for uid, name in alarms.items()
        if rules[name]["health"] not in _healthy(uid)
        or datetime.fromisoformat(rules[name]["lastEvaluation"]) < since
    ]:
        return f"Grafana hasn't evaluated {waiting}"
    now = rules[alarms[ALARM]]["state"]
    return None if now == state else f"{ALARM} is {now}, not {state}"


def _healthy(uid):
    return ("ok", "nodata") if uid == MAY_LACK_DATA else ("ok",)


def main(manifest, state, since):
    targets, alarms = promised(Path(manifest).read_bytes())
    # The page's command prints the password in its last line.
    password = sys.stdin.read().split()[-1]
    start = datetime.fromtimestamp(int(since), UTC)
    deadline = time.monotonic() + 300

    def ask(port, path):
        login = password if port == 3000 else ""
        return json.loads(request(port, path, login))

    while True:
        try:
            problem = missing(ask, targets, alarms, state, start)
        except (OSError, HTTPException, RuntimeError, KeyError) as error:
            problem = f"The monitoring doesn't answer yet: {error!r}"
        if not problem:
            break
        if time.monotonic() > deadline:
            sys.exit(problem)
        time.sleep(3)
    print(f"{len(targets)} targets are up. {ALARM} is {state}.")


if __name__ == "__main__":
    main(*sys.argv[1:])
