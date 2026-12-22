"""Schedule CI image lanes with dependency and resource constraints."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from pathlib import Path
from time import monotonic

MAX_LANES = 4
CORE_TEST_LANES = {
    "core-api",
    "core-host",
    "core-host-api",
    "core-host-contracts",
}
HEAVY_LANES = CORE_TEST_LANES | {
    "private-website-browser",
    "private-website-fixture",
    "private-website-oss-gateway-b",
}


@dataclass(frozen=True)
class Lane:
    needs: tuple[str, ...] = ()
    resources: frozenset[str] = frozenset()
    shared_resources: frozenset[str] = frozenset()


def image_lane(
    name: str, needs: tuple[str, ...] = (), *, builds_image: bool = False
) -> Lane:
    """Describe the CPU and shared fixture image requirements of a lane."""
    resources = set()
    shared = set()
    if name in HEAVY_LANES or builds_image:
        resources.add("heavy")
    if name in {"core-api", "core-host-contracts", "private-website-fixture"}:
        # Host runtime tests also compare daemon-wide network inventories.
        resources.add("website-daemon-state")
    elif name.startswith("private-website-"):
        # Consumers load identical images from the same fixture archive.
        shared.add("website-daemon-state")
    return Lane(needs, frozenset(resources), frozenset(shared))


def timed(run_lane, name):
    started = datetime.now(timezone.utc).isoformat()
    clock = monotonic()
    result = run_lane(name)
    return {
        **result,
        "start": started,
        "end": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": round(monotonic() - clock, 3),
    }


def ready_lanes(lanes, finished, running):
    exclusive = set().union(*(lane.resources for lane in running.values()))
    shared = set().union(*(lane.shared_resources for lane in running.values()))
    for name, lane in lanes.items():
        if name in finished or name in running:
            continue
        if not finished.issuperset(lane.needs):
            continue
        if (
            lane.resources & (exclusive | shared)
            or lane.shared_resources & exclusive
        ):
            continue
        yield name, lane
        exclusive.update(lane.resources)
        shared.update(lane.shared_resources)


def run_graph(lanes, run_lane, complete):
    """Run up to four lanes and deliver each completion before its consumers.

    The caller decides whether to run or skip a ready lane based on its needs'
    results. Its completion callback may add lanes, for example matrix jobs
    discovered by an inventory lane, before their consumers become ready.
    """
    dependencies = {name: lane.needs for name, lane in lanes.items()}
    unknown = set().union(*dependencies.values()) - lanes.keys()
    if unknown:
        raise ValueError(f"unknown lane dependencies: {sorted(unknown)}")
    TopologicalSorter(dependencies).prepare()
    finished = set()
    running = {}
    futures = {}
    with ThreadPoolExecutor(max_workers=MAX_LANES) as pool:
        while len(finished) < len(lanes):
            slots = MAX_LANES - len(running)
            if slots:
                for name, lane in ready_lanes(lanes, finished, running):
                    running[name] = lane
                    futures[pool.submit(timed, run_lane, name)] = name
                    slots -= 1
                    if not slots:
                        break
            if not futures:
                unresolved = sorted(lanes.keys() - finished)
                raise ValueError(f"unresolved lane dependencies: {unresolved}")
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                name = futures.pop(future)
                del running[name]
                complete(name, future.result())
                finished.add(name)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(
            "usage: ci-image.sh graph PLAN.json RECEIPT.json", file=sys.stderr
        )
        return 2
    try:
        return run_plan(Path(argv[0]), Path(argv[1]))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"ci-image.sh graph: {error}", file=sys.stderr)
        return 1


def run_plan(plan: Path, receipt: Path) -> int:
    """Run a JSON lane plan through the image and save each completion."""
    jobs = json.loads(plan.read_text())
    if not isinstance(jobs, dict) or not jobs:
        raise ValueError("expected a nonempty object keyed by lane name")
    lanes = {
        name: image_lane(
            name,
            tuple(job.get("needs", [])),
            builds_image=job.get("builds_image", name.startswith("scan-")),
        )
        for name, job in jobs.items()
    }
    outcomes = {}
    cli = Path(__file__).with_name("ci-image.sh")

    def run_lane(name):
        if any(outcomes[dep]["exit_code"] != 0 for dep in lanes[name].needs):
            return {"result": "SKIPPED", "exit_code": None}
        command = jobs[name].get("command", [])
        argv = [str(cli), "run", name]
        if command:
            argv.extend(["--", *command])
        status = subprocess.run(argv, check=False).returncode
        return {
            "result": "PASS" if status == 0 else "FAIL",
            "exit_code": status,
        }

    def complete(name, outcome):
        outcomes[name] = outcome
        pending = receipt.with_suffix(receipt.suffix + ".pending")
        pending.write_text(json.dumps(outcomes, indent=2) + "\n")
        pending.replace(receipt)

    run_graph(lanes, run_lane, complete)
    return int(any(row["result"] == "FAIL" for row in outcomes.values()))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
