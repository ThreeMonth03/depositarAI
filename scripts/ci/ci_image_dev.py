"""Run the selected non-container CI lanes and write a source-bound receipt."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic

from scripts.ci.ci_image import (
    LOCKS,
    ROOT,
    bootstrap,
    cache_dir,
    default_command,
    mount,
    require_image,
    run_command,
    tag,
)
from scripts.ci.ci_image_graph import image_lane, run_graph

ENV = "/opt/ci-env"
RUNNER = Path("/opt/ci-runner")
TEMP_ROOT = Path("/var/tmp")
OFFLINE = {
    "chart-config": "make static-chart-config",
    "core-source": "make static-source",
    "core-unit": None,
    "docs": "make static-docs",
    "duplication": "make static-duplication",
    "image-policy": "make static-image-policy static-chart-config",
    "inventory": "make static-image-policy",
    "k3s-offline": (
        f"K3S_STAGING_SCHEMAS={ENV}/fixtures/k3s-staging-schemas "
        "make static-k3s-lint static-k3s-fixtures"
    ),
    "lint": (
        "make static-lint && "
        f'PATH="{ENV}/typecheck/bin:$PATH" '
        "make check-embedded-programs static-types"
    ),
    "observability-offline": (
        "make static-observability-lint static-observability-fixtures"
    ),
    "web-static": (
        f"cp -R {ENV}/npm/web/node_modules web/ && "
        "chmod u+w web/node_modules && make static-web"
    ),
}
HOSTED = {
    "core-api": "Docker image and API integration tests",
    "core-host": "Docker-backed host integration tests",
    "core-host-contracts": "Docker-backed host contract tests",
    "python-audit": "live PyPI advisory service",
    "publish": "GitHub SARIF publication",
    "validate": "aggregates hosted core job evidence",
}
PR_ONLY = {
    "contribution": "GitHub pull request metadata",
    "dependency-review": "GitHub Dependency Review",
    "python-coverage": "hosted core shards and GitHub artifact publication",
}


def git(checkout: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(checkout), *args], text=True
    ).strip()


def clean_revision(checkout: Path, requested_base: str) -> dict:
    if git(checkout, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("ci-dev requires a clean worktree")
    head = git(checkout, "rev-parse", "HEAD")
    base = (
        git(
            checkout,
            "rev-parse",
            "--verify",
            "--end-of-options",
            requested_base + "^{commit}",
        )
        if requested_base
        else git(checkout, "merge-base", "origin/main", head)
    )
    return {
        "commit": head,
        "tree": git(checkout, "rev-parse", head + "^{tree}"),
        "base": base,
    }


def snapshot(source: Path, checkout: Path, revision: dict) -> None:
    """Materialize the verified commit with private Git metadata."""
    git(source, "init", "--quiet", "--template=", str(checkout))
    git(
        checkout,
        "fetch",
        "--quiet",
        "--no-tags",
        str(source),
        revision["commit"],
        revision["base"],
    )
    git(checkout, "checkout", "--quiet", "--detach", revision["commit"])


def container_command(
    checkout, environment, scratch, identity, lane, command, base
):
    argv = run_command(checkout, environment, scratch, identity, lane, command)
    # Add the controller and base before the immutable image ID.
    image_index = argv.index(identity)
    argv[image_index:image_index] = [
        *mount(ROOT / "scripts/ci", RUNNER, readonly=True),
        "--env",
        f"BASE_SHA={base}",
        "--env",
        "UV_OFFLINE=1",
    ]
    return argv


def select(checkout, environment, scratch, identity, revision, event):
    base, head = revision["base"], revision["commit"]
    command = [
        "env",
        f"PYTHONPATH={checkout}",
        "/usr/bin/python3",
        "-B",
        str(RUNNER / "ci_image_scope.py"),
        base,
        head,
        event,
    ]
    # The planner runs from the controller directory with the source modules
    # first on the import path. Publish its result through stdout.
    return json.loads(
        subprocess.check_output(
            container_command(
                checkout,
                environment,
                scratch,
                identity,
                "inventory",
                command,
                base,
            ),
            text=True,
        )
    )


def skipped(reason: str, result: str = "skipped") -> dict:
    return {"result": result, "wall_seconds": None, "reason": reason}


def plan(scope: dict, event: str) -> tuple[list[str], dict]:
    hosted = HOSTED | dict.fromkeys(scope["scans"], "container image scan")
    hosted |= dict.fromkeys(scope["website"], "hosted website suite")
    if scope["image_gate"]:
        hosted["container-image-security"] = "aggregates hosted image scans"
    results = {
        name: skipped(reason, "hosted") for name, reason in hosted.items()
    }
    results.update(
        {
            name: skipped(reason, "hosted")
            if event == "pull_request"
            else skipped("job requires a pull request")
            for name, reason in PR_ONLY.items()
        }
    )
    results.update(
        {
            name: skipped(f"workflow path or event filter ({event})")
            for name, selected in scope["filtered"].items()
            if not selected
        }
    )
    return ["network-probe", *sorted(OFFLINE.keys() - results.keys())], results


def lane_command(checkout: Path, lane: str, event: str) -> list[str]:
    if lane == "network-probe":
        return default_command(checkout, lane)
    script = OFFLINE[lane]
    if script is None:
        return default_command(checkout, lane)
    if lane == "core-source" and event == "pull_request":
        script = "make static-public-diff && " + script
    if lane == "observability-offline":
        script += (
            " && bash scripts/ci/observability-fixtures.sh "
            f"{ENV}/fixtures/observability"
        )
    return ["bash", "-ec", script]


def run_lanes(checkout, environment, scratch, identity, report, directory):
    event, base = report["event"], report["base"]
    selection = select(checkout, environment, scratch, identity, report, event)
    local, results = plan(selection, event)
    report["lanes"] = results
    graph = {
        name: image_lane(
            name, () if name == "network-probe" else ("network-probe",)
        )
        for name in local
    }

    def run_lane(name):
        if (
            name != "network-probe"
            and results["network-probe"]["result"] != "pass"
        ):
            return skipped("offline probe failed")
        log = directory / f"{name}.log"
        with log.open("w") as output:
            try:
                command = lane_command(checkout, name, event)
                status = subprocess.run(
                    container_command(
                        checkout,
                        environment,
                        scratch,
                        identity,
                        name,
                        command,
                        base,
                    ),
                    stdout=output,
                    stderr=subprocess.STDOUT,
                ).returncode
            except (OSError, ValueError) as error:
                print(error, file=output)
                status = 1
        return {
            "result": "pass" if status == 0 else "fail",
            "exit_code": status,
            "log": log.name,
        }

    def complete(name, outcome):
        results[name] = outcome
        print(
            f"{name}: {outcome['result']} ({outcome['wall_seconds']} s)",
            flush=True,
        )
        write_receipt(directory, report)

    run_graph(graph, run_lane, complete)
    return int(any(results[name]["result"] != "pass" for name in local))


def write_receipt(directory: Path, report: dict) -> None:
    pending = directory / "receipt.pending"
    pending.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    pending.replace(directory / "receipt.json")


def run_dev(source: Path, base: str, event: str) -> int:
    started = monotonic()
    revision = clean_revision(source, base)
    image_tag = tag(ROOT)
    identity = require_image(image_tag)
    directory = Path(mkdtemp(prefix="depositarai-ci-", dir=TEMP_ROOT))
    print(f"CI receipt: {directory / 'receipt.json'}", flush=True)
    report = {
        **revision,
        "event": event,
        "image_id": identity,
        "image_tag": image_tag,
        "lanes": {},
    }
    try:
        with TemporaryDirectory(prefix="ci-", dir=TEMP_ROOT) as temporary:
            scratch = Path(temporary)
            checkout = scratch / "source"
            snapshot(source, checkout, revision)
            report["lock_digests"] = {
                path.as_posix(): hashlib.sha256(
                    (checkout / path).read_bytes()
                ).hexdigest()
                for path in LOCKS
            }
            provision = monotonic()
            environment = bootstrap(checkout, cache_dir(), identity)
            report["environment_key"] = environment.name
            report["environment_seconds"] = round(monotonic() - provision, 3)
            return run_lanes(
                checkout, environment, scratch, identity, report, directory
            )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        report["error"] = str(error)
        raise
    finally:
        report["wall_seconds"] = round(monotonic() - started, 3)
        write_receipt(directory, report)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=os.environ.get("CI_DEV_BASE", ""))
    parser.add_argument(
        "--event",
        choices=("pull_request", "push"),
        default=os.environ.get("CI_DEV_EVENT", "pull_request"),
    )
    args = parser.parse_args()
    try:
        source = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        return run_dev(source, args.base, args.event)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"ci-image.sh dev: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
