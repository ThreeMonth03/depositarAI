"""Exercise rollback with the deployment code and fixtures of a baseline."""

from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import sys

from search.operations.config import _native_public_entry
from search.operations.deployment.gateway import bindings, switch
from search.operations.deployment.gpu import snapshot
from search.operations.deployment.public_entry.profile import (
    load_public_entry_config,
    render_public_entry,
)
from search.operations.state import locked_state
from tests.unit.deployment.release.test_controller import PrivateReleaseTests
from tests.unit.deployment.test_teardown import (
    OTHER_RELEASE,
    RELEASE,
    TeardownTests,
)


def state_snapshot(root):
    return {
        path.relative_to(root): (
            path.stat().st_ino,
            path.stat().st_mode,
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in (root, *root.rglob("*"))
    }


def stop_current_release(shutdown):
    routed, _, _ = shutdown.release(OTHER_RELEASE)
    shutdown.gateway(routed)
    previous, _, _ = shutdown.release(RELEASE)
    shutdown.standby(previous, previous=True)
    shutdown.stop("stop_gateway")
    shutdown.stop("stop_release", slot=OTHER_RELEASE)
    shutdown.stop("stop_release", slot=RELEASE)
    assert not shutdown.docker.containers
    root = shutdown.config.state_root
    assert not (root / "active.json").exists()
    assert not (root / bindings.STANDBY).exists()
    return root


def verify_stopped_rollback(entry):
    release = PrivateReleaseTests()
    shutdown = TeardownTests()
    with ExitStack() as stack:
        stack.callback(shutdown.doCleanups)
        shutdown.setUp()
        root = stop_current_release(shutdown)

        stack.callback(release.doCleanups)
        release.setUp()
        release.config = replace(shutdown.config, native_public_entry=entry)
        work = root / "catalogs" / "fixture"
        release.plan.update(work_root=str(work), data_root=str(work / "data"))
        before = state_snapshot(root)
        with locked_state(release.config) as store:
            with release.assertRaises(switch.SwitchError) as refused:
                switch.switch_gateway(
                    release.config,
                    store,
                    release.revision,
                    release.plan,
                    repo_root=release.root,
                )
        assert refused.exception.args == ("gateway_switch_route_required",)
        assert state_snapshot(root) == before
        assert not release.docker.calls

        started = release.invoke()
        assert started["status"] == "private_release_running"
        assert not started["runtime_reused"]
        assert release.docker.started
        assert not (root / "active.json").exists()
        assert not (root / bindings.STANDBY).exists()


def main(config_path):
    config = load_public_entry_config(config_path)
    assert "edge-tls" not in render_public_entry(config)["compose"]["networks"]
    for row in json.load(sys.stdin):
        snapshot._container(row)
    entry, _ = _native_public_entry(
        {"native_public_entry": config_path}, repo_root=Path.cwd(), uid=None
    )
    verify_stopped_rollback(entry)


if __name__ == "__main__":
    main(sys.argv[1])
