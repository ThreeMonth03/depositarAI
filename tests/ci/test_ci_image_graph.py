"""Exercise the scheduler without Docker or timing-sensitive workloads."""

from datetime import datetime
from threading import Barrier

import pytest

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
