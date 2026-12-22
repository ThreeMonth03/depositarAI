"""Schedule CI image lanes with dependency and resource constraints."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from time import monotonic

MAX_LANES = 4
# These lanes build, test or save images that share names such as
# depositar-search-api:ci.
EXCLUSIVE_LANES = {
    "core-api",
    "private-website-fixture",
    "website-fixture-export",
}


@dataclass(frozen=True)
class Lane:
    needs: tuple[str, ...] = ()
    resources: frozenset[str] = frozenset()
    shared_resources: frozenset[str] = frozenset()


def image_lane(name: str, needs: tuple[str, ...] = ()) -> Lane:
    """Keep a lane that changes shared images apart from their users."""
    images = frozenset({"ci-images"})
    if name in EXCLUSIVE_LANES:
        return Lane(needs, resources=images)
    if name.startswith("private-website-"):
        # Consumers load identical images from the same fixture archive.
        return Lane(needs, shared_resources=images)
    return Lane(needs)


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
    results.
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
