"""Find the latest decisive result of a main workflow."""

import json
from pathlib import Path

WORKFLOWS = Path(__file__).with_name("main-workflows.json")
EVENTS = ("push", "schedule")
FAILED = {"failure", "timed_out"}
DECISIVE = FAILED | {"success"}


def workflows():
    return json.loads(WORKFLOWS.read_text(encoding="utf-8"))


def run_order(run):
    # Reruns share a creation date and run ID.
    return run["created_at"], run["id"], run["run_attempt"]


def _latest_event_result(api, workflow, event):
    path = f"actions/workflows/{workflow}/runs?branch=main&event={event}"
    recent = api(f"{path}&per_page=100")["workflow_runs"]
    for run in sorted(recent, key=run_order, reverse=True):
        if run["conclusion"] in DECISIVE:
            return run
        # The run list only exposes each run's latest attempt.
        attempts = f"actions/runs/{run['id']}/attempts"
        for number in range(run["run_attempt"] - 1, 0, -1):
            attempt = api(f"{attempts}/{number}")
            if attempt["conclusion"] in DECISIVE:
                return attempt
    if not recent:
        return None

    # Let GitHub find older runs with decisive latest attempts.
    runs = []
    for conclusion in sorted(DECISIVE):
        page = api(f"{path}&per_page=1&status={conclusion}")
        runs.extend(page["workflow_runs"])
    decisive = (run for run in runs if run["conclusion"] in DECISIVE)
    return max(decisive, key=run_order, default=None)


def latest_completed(api, workflow):
    """Return the latest decisive attempt across main workflow triggers."""
    results = (_latest_event_result(api, workflow, event) for event in EVENTS)
    return max((run for run in results if run), key=run_order, default=None)
