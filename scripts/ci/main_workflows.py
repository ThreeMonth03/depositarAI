"""Find the latest completed push or schedule run of a main workflow."""

import json
from pathlib import Path

WORKFLOWS = Path(__file__).with_name("main-workflows.json")
EVENTS = ("push", "schedule")
FAILED = {"failure", "timed_out"}


def workflows():
    return json.loads(WORKFLOWS.read_text(encoding="utf-8"))


def run_order(run):
    # Reruns share a creation date and run ID.
    return run["created_at"], run["id"], run["run_attempt"]


def latest_completed(api, workflow):
    runs = []
    for event in EVENTS:
        page = api(
            f"actions/workflows/{workflow}/runs?per_page=1&branch=main"
            f"&status=completed&event={event}"
        )
        runs.extend(page["workflow_runs"])
    return max(runs, key=run_order, default=None)
