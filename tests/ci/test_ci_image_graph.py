"""Exercise the scheduler without Docker or timing-sensitive workloads."""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from threading import Barrier, Event

import pytest

from scripts.ci import ci_worker_budget
from scripts.ci.ci_image_graph import Lane, image_lane, run_graph

pytestmark = pytest.mark.unit


def test_graph_fills_slots_and_waits_for_dependencies():
    lanes = {name: Lane() for name in ("one", "two", "three", "fixture")}
    lanes["suite"] = Lane(("fixture",))
    lanes["after"] = Lane(tuple(lanes))
    initial = Barrier(4, timeout=10)
    results = {}

    def run(name):
        if name in {"one", "two", "three", "fixture"}:
            initial.wait()
        assert all(dependency in results for dependency in lanes[name].needs)
        return {"exit_code": 1 if name == "suite" else 0}

    run_graph(lanes, run, results.__setitem__)

    assert results.keys() == lanes.keys()
    assert results["suite"]["exit_code"] == 1
    assert datetime.fromisoformat(results["suite"]["start"]) >= (
        datetime.fromisoformat(results["fixture"]["end"])
    )


def test_matrix_build_waits_for_the_heavy_slot():
    lanes = {
        "core-host": image_lane("core-host"),
        "inventory": Lane(),
        "aggregate": Lane(("inventory",)),
    }
    results = {}

    def complete(name, result):
        results[name] = result
        if name == "inventory":
            lanes["scan-api"] = image_lane(
                "scan-api", ("inventory",), builds_image=True
            )
            lanes["aggregate"] = Lane(("scan-api",))

    def run(name):
        if name == "scan-api":
            assert "core-host" in results
        if name == "aggregate":
            assert "scan-api" in results
        return {"exit_code": 0}

    run_graph(lanes, run, complete)

    assert results.keys() == lanes.keys()


def test_unknown_dependency_fails_before_starting():
    with pytest.raises(ValueError, match="unknown lane dependencies"):
        run_graph({"suite": Lane(("absent",))}, pytest.fail, pytest.fail)


def test_website_fixture_consumers_overlap_without_a_tag_writer():
    native = "private-website-oss-policy-native"
    runtime = "private-website-oss-policy-runtime"
    fixture = "private-website-fixture"
    lanes = {
        fixture: image_lane(fixture),
        native: image_lane(native, (fixture,)),
        runtime: image_lane(runtime, (fixture,)),
        "core-api": image_lane("core-api", ("ready",)),
        "core-host-contracts": image_lane("core-host-contracts", ("ready",)),
        "core-host": image_lane("core-host", (fixture,)),
        "ready": Lane((fixture,)),
    }
    consumers = Barrier(3, timeout=10)
    results = {}

    def run(name):
        if name in {native, runtime, "core-host"}:
            assert fixture in results
            consumers.wait()
        elif name in {"core-api", "core-host-contracts"}:
            assert {native, runtime, "core-host"} <= results.keys()
        return {"exit_code": 0}

    run_graph(lanes, run, results.__setitem__)
    assert results.keys() == lanes.keys()


def test_worker_budget_reuses_released_slot(tmp_path, monkeypatch):
    for name in ("0", "1"):
        (tmp_path / name).touch()
    exhausted = Event()
    released = Event()

    def wait_for_release(_seconds):
        exhausted.set()
        assert released.wait(10)

    def run():
        with ci_worker_budget.worker_slot(tmp_path):
            return "completed"

    monkeypatch.setattr(ci_worker_budget, "sleep", wait_for_release)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with ExitStack() as holders:
            for _ in range(2):
                holders.enter_context(ci_worker_budget.worker_slot(tmp_path))
            pending = pool.submit(run)
            assert exhausted.wait(10)
            assert not pending.done()
        released.set()
        assert pending.result(timeout=10) == "completed"

    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.ci.ci_worker_budget",
            str(tmp_path),
            sys.executable,
            "-c",
            "raise SystemExit(23)",
        ],
        check=False,
    )
    assert run.returncode == 23
