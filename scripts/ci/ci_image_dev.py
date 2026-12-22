"""Run the selected non-container CI lanes and write a source-bound receipt."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic

from scripts.ci import ci_cache
from scripts.ci.ci_image import (
    IMAGE_ID,
    LOCKS,
    ROOT,
    cache_dir,
    default_command,
    environment_key,
    mount,
    provisioned_environment,
    require_image,
    run_command,
    tag,
)
from scripts.ci.ci_image_graph import Lane, run_graph
from scripts.ci.ci_invocation import read_invocation
from scripts.ci.ci_test_counts import COUNTS_PREFIX
from scripts.ci.ci_worker_budget import worker_slot
from scripts.ci.registry import PULL_TIMEOUT

RUNNER = Path("/opt/ci-runner")
TEMP_ROOT = Path("/var/tmp")
COVERAGE_LANE = "python-coverage"
PARALLEL_PYTEST = {
    "core-unit",
    "python-coverage-tests",
    "core-host-tests",
    "core-host-contracts",
}
LANE_DURATIONS = Path("scripts/ci/lane-durations.json")
CI_HOME = "/tmp/home"
CI_REGISTRY = "ghcr.io/threemonth03/depositarai-ci"


class LaneSelectionError(ValueError):
    """An explicit lane request cannot run locally."""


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
    checkout,
    environment,
    scratch,
    identity,
    lane,
    command,
    *,
    account_mounts=(),
    **options,
):
    argv = run_command(
        checkout,
        environment,
        scratch,
        identity,
        lane,
        command,
        offline=True,
        **options,
    )
    image_index = argv.index(identity)
    argv[image_index:image_index] = account_mounts
    return argv


def select(checkout, environment, scratch, identity, revision):
    command = [
        "env",
        f"PYTHONPATH={checkout}",
        f"CI_FULL_MAIN={os.environ.get('CI_FULL_MAIN', 'true')}",
        "/usr/bin/python3",
        "-B",
        str(RUNNER / "ci_image_scope.py"),
        revision["base"],
        revision["commit"],
        revision["event"],
    ]
    argv = container_command(
        checkout, environment, scratch, identity, "inventory", command
    )
    image_index = argv.index(identity)
    argv[image_index:image_index] = mount(
        ROOT / "scripts/ci", RUNNER, readonly=True
    )
    return json.loads(subprocess.check_output(argv, text=True))


def skipped(reason: str, result: str = "skipped") -> dict:
    return {"result": result, "wall_seconds": None, "reason": reason}


def hosted_only(check: dict) -> bool:
    return check["container"] or "hosted" in check


def requested_lanes(checkout: Path, value: str) -> list[str]:
    names = list(dict.fromkeys(value.split()))
    if not names:
        return names
    # A full run supports Python 3.9, which cannot import the TOML reader.
    reader = ROOT / "scripts/ci/ci_job.py"
    argv = [sys.executable, "-B", str(reader), "--manifest"]
    jobs = json.loads(subprocess.check_output(argv, cwd=checkout, text=True))
    local = {name for name, check in jobs.items() if not hosted_only(check)}
    for name in names:
        if name not in local:
            kind = "hosted-only" if name in jobs else "unknown"
            error = f"{kind} lane {name!r}"
            break
        missing = set(jobs[name].get("needs", ())).difference(names)
        if missing:
            error = f"lane {name!r} requires: {' '.join(sorted(missing))}"
            break
    else:
        return names
    raise LaneSelectionError(
        f"{error}\nLocally runnable lanes: {' '.join(sorted(local))}"
    )


def plan(
    selection: dict, requested: list[str] | None = None
) -> tuple[dict, dict]:
    checks = selection["checks"]
    local = {"network-probe": {}}
    results: dict[str, dict] = {}
    if requested:
        # A requested name without a check fails here instead of being skipped.
        local.update((name, checks[name]) for name in requested)
        return local, results
    for name, check in checks.items():
        if not check["selected"]:
            results[name] = skipped("workflow, event or scope filter")
        elif hosted_only(check):
            reason = check.get("hosted", "requires Docker")
            results[name] = skipped(reason, "hosted")
        else:
            local[name] = check
    return local, results


def lane_graph(checkout: Path, local: dict) -> dict[str, Lane]:
    """Prefer the ready gate and its producers, then use longest-first order.

    The table uses Dec 22 local runs. To refresh it, take the median
    passing wall_seconds per lane from comparable runs, divide by 60, and
    round to three decimals. Unmeasured lanes share the default of zero.
    """
    minutes: dict[str, float] = json.loads(
        (checkout / LANE_DURATIONS).read_text(encoding="utf-8")
    )
    producers = set(local.get(COVERAGE_LANE, {}).get("needs", ()))
    ordered = sorted(
        local,
        key=lambda name: (
            name != COVERAGE_LANE,
            name not in producers,
            -minutes.get(name, 0.0),
        ),
    )
    return {
        name: Lane(
            ("network-probe", *local[name].get("needs", ()))
            if name != "network-probe"
            else (),
        )
        for name in ordered
    }


def lane_command(checkout: Path, lane: str, check: dict) -> list[str]:
    if lane == "network-probe":
        return default_command(checkout, lane)
    return ["bash", "scripts/ci/ci.sh", "--local", check.get("id", lane)]


def check_environment(report: dict) -> dict[str, str]:
    return {
        "BASE_SHA": report["base"],
        "CI_BASE_SHA": report["base"],
        "CI_HEAD_SHA": report["commit"],
        "CI_DEV_EVENT": report["event"],
        "CI_FULL_MAIN": os.environ.get("CI_FULL_MAIN", "true"),
        "HOME": CI_HOME,
        "UV_OFFLINE": "1",
        "TMPDIR": "/tmp",
    }


def check_account_mounts(scratch: Path, accounts: dict[str, str]) -> list[str]:
    uid, gid = os.getuid(), os.getgid()
    entries = {
        "passwd": f"ci-check:x:{uid}:{gid}:CI check:{CI_HOME}:/bin/bash",
        "group": f"ci-check:x:{gid}:",
    }
    mounts = []
    for name, entry in entries.items():
        target = Path("/etc", name)
        source = scratch / name
        # env -i subprocesses still need a passwd lookup for the numeric ID.
        source.write_text(entry + "\n" + accounts[name])
        mounts.extend(mount(source, target, readonly=True))
    return mounts


def lane_counts(log: Path) -> dict:
    with log.open(errors="replace") as output:
        for line in output:
            if line.startswith(COUNTS_PREFIX):
                return {"test_counts": json.loads(line[len(COUNTS_PREFIX) :])}
    return {}


def coverage_environment(name, producers, revision):
    if name == COVERAGE_LANE:
        return {
            "CI_COVERAGE_SHARDS": "\n".join(map(str, producers.values())),
            "COVERAGE_PR": os.environ.get("COVERAGE_PR", ""),
        }
    shard = producers.get(name)
    if shard is None:
        return {}
    shard.mkdir(parents=True)
    (shard / "source").write_text(
        f"{revision['commit']}\n{revision['tree']}\n"
    )
    return {"COVERAGE_FILE": str(shard / "coverage")}


def run_lanes(checkout, environment, scratch, identity, report, directory):
    selection = select(checkout, environment, scratch, identity, report)
    report["cpu_affinity"] = selection["cpu_affinity"]
    local, results = plan(selection, report.get("selected_lanes"))
    env = check_environment(report)
    if "inventory-sarif" in local:
        local["inventory-sarif"]["inputs"] = {
            "CI_SKIPPED_IMAGES": json.dumps(selection["skipped_images"])
        }
    accounts = check_account_mounts(scratch, selection["accounts"])
    report["lanes"] = results
    graph = lane_graph(checkout, local)
    budget = scratch / "workers"
    budget.mkdir(parents=True)
    # The host's CI slice decides which CPUs the containers may use.
    for index in range(max(1, len(selection["cpu_affinity"]))):
        (budget / str(index)).touch()

    producers = {
        name: scratch / "python-coverage-local" / name
        for name in local.get(COVERAGE_LANE, {}).get("needs", ())
    }

    def run_lane(name):
        for dependency in graph[name].needs:
            if results[dependency]["result"] != "pass":
                return skipped(f"{dependency} did not pass")
        check = local[name]
        temporary = scratch / name
        # Keep temporary test fixtures outside the container's home directory.
        (temporary / "home").mkdir(mode=0o700, parents=True)
        log = directory / f"{name}.log"
        pytest_managed = name in PARALLEL_PYTEST
        worker_env = {"CI_WORKER_BUDGET": str(budget), "PYTEST_WORKERS": "2"}
        reservation = nullcontext() if pytest_managed else worker_slot(budget)
        with log.open("w") as output, reservation:
            try:
                command = lane_command(checkout, name, check)
                status = subprocess.run(
                    container_command(
                        checkout,
                        environment,
                        scratch,
                        identity,
                        name,
                        command,
                        temporary=temporary,
                        disk_tmp=True,
                        profile=check.get("profile"),
                        extra_env={
                            **env,
                            "CI_INVOCATION_DIR": str(temporary),
                            "CI_ENVIRONMENT_KEY": environment.name,
                            **check.get("inputs", {}),
                            **(worker_env if pytest_managed else {}),
                            **coverage_environment(name, producers, report),
                        },
                        account_mounts=accounts,
                    ),
                    stdout=output,
                    stderr=subprocess.STDOUT,
                ).returncode
            except (OSError, ValueError) as error:
                print(error, file=output)
                status = 1
        return {
            "result": "pass" if status == 0 else "fail",
            **read_invocation(temporary, check.get("id", name)),
            "exit_code": status,
            "log": log.name,
            **lane_counts(log),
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
    with pending.open("w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    pending.replace(directory / "receipt.json")


def receipt(
    checkout: Path, revision: dict, event: str, digest: str | None
) -> dict:
    """Record the source and environment shared by local and hosted checks."""
    return {
        **revision,
        "dirty": False,
        "partial": False,
        "event": event,
        "image_digest": digest,
        "image_digest_source": "registry" if digest else "unpublished",
        "image_tag": tag(ROOT),
        "environment_key": environment_key(checkout),
        "lock_digests": {
            path.as_posix(): hashlib.sha256(
                (checkout / path).read_bytes()
            ).hexdigest()
            for path in LOCKS
        },
        "lanes": {},
        "result": "fail",
    }


@contextmanager
def scratch_directory(report: dict) -> Iterator[Path]:
    temporary = TemporaryDirectory(prefix="ci-", dir=TEMP_ROOT)
    try:
        yield Path(temporary.name)
    finally:
        try:
            temporary.cleanup()
        except OSError as error:
            message = f"{temporary.name}: {error}"
            report["cleanup_error"] = message
            print(
                f"Could not remove CI scratch directory {message}",
                file=sys.stderr,
            )


def dev_image(image_tag: str) -> tuple[str, str | None]:
    """Use the published recipe when available and pin it before running CI."""
    reference = f"{CI_REGISTRY}:{image_tag.split(':', 1)[1]}"
    pull = subprocess.run(
        ["docker", "pull", "--platform", "linux/amd64", reference],
        capture_output=True,
        text=True,
        check=False,
        timeout=PULL_TIMEOUT,
    )
    if pull.returncode:
        error = pull.stderr.strip()
        if (
            "manifest unknown" in error.lower()
            or f"{reference}: not found" in error
        ):
            return require_image(image_tag), None
        raise ValueError(f"could not pull CI image {reference}: {error}")

    digests = [
        line.removeprefix("Digest: ")
        for line in pull.stdout.splitlines()
        if line.startswith("Digest: ")
    ]
    if len(digests) != 1 or not IMAGE_ID.fullmatch(digests[0]):
        raise ValueError(
            "Docker did not return a valid CI image registry digest"
        )
    digest = digests[0]
    return require_image(f"{CI_REGISTRY}@{digest}"), digest


def run_dev(source: Path, base: str, event: str, lanes: str = "") -> int:
    started = monotonic()
    names = requested_lanes(source, lanes)
    revision = clean_revision(source, base)
    identity, digest = dev_image(tag(ROOT))
    directory = Path(mkdtemp(prefix="depositarai-ci-", dir=TEMP_ROOT))
    print(f"CI receipt: {directory / 'receipt.json'}", flush=True)
    report = receipt(source, revision, event, digest)
    if names:
        report.update(partial=True, selected_lanes=names)
    try:
        with scratch_directory(report) as scratch:
            checkout = scratch / "source"
            snapshot(source, checkout, revision)
            provision = monotonic()
            with provisioned_environment(
                checkout, cache_dir(), identity, verify_hosted=True
            ) as environment:
                report["environment_seconds"] = round(
                    monotonic() - provision, 3
                )
                status = run_lanes(
                    checkout, environment, scratch, identity, report, directory
                )
                if status == 0:
                    ci_cache.evict(environment)
            report["result"] = "fail" if status else "pass"
            return status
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
        choices=("pull_request", "push", "workflow_dispatch"),
        default=os.environ.get("CI_DEV_EVENT", "pull_request"),
    )
    args = parser.parse_args()
    try:
        source = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        return run_dev(
            source, args.base, args.event, os.environ.get("LANES", "")
        )
    except LaneSelectionError as error:
        parser.error(str(error))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"ci-image.sh dev: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
