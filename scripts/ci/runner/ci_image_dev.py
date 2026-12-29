"""Run the selected CI lanes and write a source-bound receipt."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from threading import Event
from time import monotonic, time

from depositarai.operations import image_registry
from scripts.ci.images.registry import PULL_TIMEOUT
from scripts.ci.runner import ci_dev_containers
from scripts.ci.runner.ci_image import (
    NETWORK_PROBE,
    ROOT,
    TOOLS,
    build,
    cache_dir,
    image_id,
    locked_packages,
    mount,
    require_image,
    run_command,
    tag,
)
from scripts.ci.runner.ci_image_graph import Lane, image_lane, run_graph
from scripts.ci.runner.ci_worker_budget import worker_slots
from scripts.ci.runner.failure import clean, failure

TEMP_ROOT = Path("/var/tmp")
COVERAGE_LANE = "python-coverage"
LANE_DURATIONS = Path("scripts/ci/runner/lane-durations.json")
CI_HOME = "/tmp/home"
CONTAINER_ENV = {"HOME": CI_HOME, "TMPDIR": "/tmp", "UV_OFFLINE": "1"}
EVENTS = ("pull_request", "push", "schedule", "workflow_dispatch")
NEEDS_DOCKER = "needs Docker; set CI_DEV_DOCKER=1 to run it on this machine"
RUN_LABEL = f"depositarai-ci-run={os.getpid()}"
KEEP_RUNS_SECONDS = 7 * 24 * 60 * 60
STOPPING = Event()


class LaneSelectionError(ValueError):
    """An explicit lane request cannot run locally."""


def git(checkout: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(checkout), *args], text=True
    ).strip()


def clean_revision(checkout: Path, requested_base: str) -> dict:
    if git(checkout, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError(
            "this checks your last commit. Commit your changes and new files "
            "first, or put them away with `git stash --include-untracked`"
        )
    head = git(checkout, "rev-parse", "HEAD")
    target = requested_base or "refs/remotes/origin/main"
    return {
        "commit": head,
        "tree": git(checkout, "rev-parse", head + "^{tree}"),
        "base": git(checkout, "merge-base", target, head),
    }


def remove_old_runs() -> None:
    """Remove the logs of last week. A run writes its receipt until it ends."""
    for path in TEMP_ROOT.glob("depositarai-ci-*/receipt.json"):
        with suppress(OSError):  # Another run or account may own it.
            if time() - path.stat().st_mtime > KEEP_RUNS_SECONDS:
                shutil.rmtree(path.parent)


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
    packages,
    scratch,
    identity,
    lane,
    command,
    *,
    account_mounts=(),
    **options,
):
    if STOPPING.is_set():
        raise InterruptedError("the run was interrupted")
    argv = run_command(
        checkout, packages, scratch, identity, lane, command, **options
    )
    image_index = argv.index(identity)
    argv[image_index:image_index] = [*account_mounts, "--label", RUN_LABEL]
    return argv


def stop_lanes(number, _frame):
    """Remove this run's containers before the program ends."""
    STOPPING.set()
    find = ["docker", "ps", "--quiet", "--filter", f"label={RUN_LABEL}"]
    found = subprocess.check_output(find, text=True).split()
    subprocess.run(["docker", "rm", "--force", *found], check=False)
    raise SystemExit(128 + number)


def stop_on_signals():
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        # nohup ignores the first one.
        if signal.getsignal(number) is not signal.SIG_IGN:
            signal.signal(number, stop_lanes)


def select(checkout, packages, scratch, identity, revision):
    command = [
        "env",
        f"PYTHONPATH={checkout}/src",
        f"CI_FULL_MAIN={os.environ.get('CI_FULL_MAIN', 'true')}",
        "/usr/bin/python3",
        "-B",
        "-m",
        "scripts.ci.runner.ci_image_scope",
        revision["base"],
        revision["commit"],
        revision["event"],
    ]
    argv = container_command(
        checkout, packages, scratch, identity, "inventory", command
    )
    return json.loads(subprocess.check_output(argv, text=True))


def skipped(reason: str, result: str = "skipped") -> dict:
    return {"result": result, "wall_seconds": None, "reason": reason}


def hosted_reason(check: dict) -> str | None:
    """Say why a check runs only in hosted CI."""
    if check["container"] and os.environ.get("CI_DEV_DOCKER") != "1":
        return check.get("hosted", NEEDS_DOCKER)
    return check.get("hosted")


def requested_lanes(checkout: Path, value: str) -> list[str]:
    names = list(dict.fromkeys(value.split()))
    if not names:
        return names
    # A full run supports Python 3.9, which cannot import the TOML reader.
    reader = ("-m", "scripts.ci.runner.ci_job", "--manifest")
    argv = [sys.executable, "-B", *reader]
    jobs = json.loads(subprocess.check_output(argv, cwd=checkout, text=True))
    local = {name for name, check in jobs.items() if not hosted_reason(check)}
    for name in names:
        if name not in local:
            error = f"unknown lane {name!r}"
            if name in jobs:
                reason = hosted_reason(jobs[name])
                error = f"hosted-only lane {name!r}: {reason}"
            break
    else:
        return names
    raise LaneSelectionError(
        f"{error}\nLocally runnable lanes: {' '.join(sorted(local))}"
    )


def with_needs(checks: dict, requested: list[str]) -> dict:
    """Find the named lanes and every lane that they need."""
    found = {}
    pending = list(requested)
    while pending:
        lane = pending.pop()
        # A matrix check has one lane for each selected image.
        names = [n for n in checks if lane in {n, checks[n].get("id")}]
        if not names:
            raise ValueError(f"no check in this commit for {lane!r}")
        for name in names:
            # Keep the edges for the scheduler to reject a cycle.
            if name in found:
                continue
            if reason := checks[name].get("reason"):
                raise ValueError(f"nothing to do for {name}: {reason}")
            found[name] = checks[name]
            pending += checks[name].get("needs", ())
    return found


def plan(
    selection: dict, requested: list[str] | None = None
) -> tuple[dict, dict]:
    checks = selection["checks"]
    local = {"network-probe": {}}
    results: dict[str, dict] = {}
    for action in selection.get("platform", {}).values():
        if action["role"] == "check":
            print(
                f"GitHub only — {action['name']}: {action['reason']}",
                flush=True,
            )
    if requested:
        return local | with_needs(checks, requested), results
    for name, check in checks.items():
        if not check["selected"]:
            reason = check.get("reason", "workflow, event or scope filter")
            results[name] = skipped(reason)
        elif reason := hosted_reason(check):
            results[name] = skipped(reason, "hosted")
        else:
            local[name] = check
    print_hosted(results)
    return local, results


def print_hosted(results: dict[str, dict]) -> None:
    reasons: dict[str, list[str]] = {}
    for name, row in results.items():
        if row["result"] == "hosted":
            reasons.setdefault(row["reason"], []).append(name)
    if reasons:
        print(
            "This run leaves these checks of scripts/ci/jobs.toml to GitHub. "
            "The workflows can skip some of them."
        )
    for reason, names in reasons.items():
        print(f"  {reason}: {' '.join(names)}", flush=True)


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
        name: image_lane(
            name, ("network-probe", *local[name].get("needs", ()))
        )
        if name != "network-probe"
        else Lane()
        for name in ordered
    }


def lane_command(lane: str, check: dict) -> list[str]:
    if lane == "network-probe":
        return NETWORK_PROBE
    return ["bash", "scripts/ci/ci.sh", "--local", check.get("id", lane)]


def check_environment(report: dict) -> dict[str, str]:
    return {
        "BASE_SHA": report["base"],
        "CI_BASE_SHA": report["base"],
        "CI_HEAD_SHA": report["commit"],
        "GITHUB_EVENT_NAME": report["event"],
        "CI_FULL_MAIN": os.environ.get("CI_FULL_MAIN", "true"),
        **CONTAINER_ENV,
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
        source.write_text(entry + "\n" + accounts.get(name, ""))
        mounts.extend(mount(source, target, readonly=True))
    return mounts


def coverage_environment(name, producers, revision):
    if name == COVERAGE_LANE:
        return {
            "CI_COVERAGE_SHARDS": "\n".join(map(str, producers.values())),
        }
    shard = producers.get(name)
    if shard is None:
        return {}
    shard.mkdir(parents=True)
    (shard / "source").write_text(
        f"{revision['commit']}\n{revision['tree']}\n"
    )
    return {"COVERAGE_FILE": str(shard / "coverage")}


def lane_directory(scratch, name, check, report):
    if check.get("container"):
        # Docker mounts this path, and a socket path has at most 107 bytes.
        return scratch_directory(report, "c")
    return nullcontext(scratch / name)


def print_outcome(name, outcome, directory):
    seconds = outcome["wall_seconds"]
    print(f"{name}: {outcome['result']} ({seconds} s)", flush=True)
    if outcome["result"] == "fail":
        print(f"  {directory / outcome['log']}", flush=True)


def print_failures(results, directory):
    """Print the last lines of each failed lane and how to repeat it."""
    for name, outcome in results.items():
        if outcome["result"] == "fail":
            log = directory / outcome["log"]
            with suppress(OSError), log.open(errors="replace") as stream:
                print(failure(name, map(clean, stream)), end="")


def run_lanes(checkout, packages, scratch, identity, report, directory):
    selection = select(checkout, packages, scratch, identity, report)
    report["cpu_affinity"] = selection["cpu_affinity"]
    local, results = plan(selection, report.get("selected_lanes"))
    env = check_environment(report)
    accounts = check_account_mounts(scratch, selection["accounts"])
    report["lanes"] = results
    graph = lane_graph(checkout, local)
    budget = scratch / "workers"
    budget.mkdir(parents=True)
    # The caller and the host's CI slice decide which CPUs a run may use.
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
        log = directory / f"{name}.log"
        pytest_managed = f"pytest/{name}" in check.get("suites", ())
        worker_env = {"CI_WORKER_BUDGET": str(budget)}
        reservation = (
            nullcontext()
            if pytest_managed
            else worker_slots(budget, check.get("workers", 1))
        )
        own_directory = lane_directory(scratch, name, check, report)
        with log.open("w") as output, reservation, own_directory as temporary:
            # Keep temporary test fixtures outside the home directory.
            (temporary / "home").mkdir(mode=0o700, parents=True)
            try:
                source, socket, docker_env = ci_dev_containers.prepare(
                    check, checkout, scratch, temporary, report
                )
                command = lane_command(name, check)
                status = subprocess.run(
                    container_command(
                        source,
                        packages,
                        scratch,
                        identity,
                        name,
                        command,
                        temporary=temporary,
                        socket=socket,
                        extra_env={
                            **env,
                            **(worker_env if pytest_managed else {}),
                            **coverage_environment(name, producers, report),
                            **docker_env,
                        },
                        account_mounts=accounts,
                    ),
                    stdout=output,
                    stderr=subprocess.STDOUT,
                ).returncode
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(error, file=output)
                status = 1
        return {
            "result": "pass" if status == 0 else "fail",
            "exit_code": status,
            "log": log.name,
        }

    def complete(name, outcome):
        results[name] = outcome
        print_outcome(name, outcome, directory)
        write_receipt(directory, report)

    run_graph(graph, run_lane, complete)
    print_failures(results, directory)
    return int(any(results[name]["result"] != "pass" for name in local))


def write_receipt(directory: Path, report: dict) -> None:
    pending = directory / "receipt.pending"
    with pending.open("w", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    pending.replace(directory / "receipt.json")


def receipt(revision: dict, event: str, identity: str) -> dict:
    """Record the source and the image of a run."""
    return {
        **revision,
        "partial": False,
        "event": event,
        "image_digest": identity,
        "image_tag": tag(ROOT),
        "lanes": {},
        "result": "fail",
    }


@contextmanager
def scratch_directory(report: dict, prefix: str = "ci-") -> Iterator[Path]:
    temporary = TemporaryDirectory(prefix=prefix, dir=TEMP_ROOT)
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


def pinned_gh(cache: Path) -> Path:
    """Return the folder of the pinned gh, and install it on first use."""
    pins = (ROOT / TOOLS).read_text()
    [version] = re.findall(r"(?m)^gh_version=(\S+)$", pins)
    folder = cache / f"gh-{version}"
    if not (folder / "gh").exists():
        folder.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=folder) as scratch:
            installer = str(ROOT / "scripts/ci/install/install-tool.sh")
            subprocess.run(
                ["bash", installer, "gh", scratch],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            # Another run may install it too, and never sees half a program.
            Path(scratch, "gh").replace(folder / "gh")
    return folder


def pull_signed(image_tag: str, cache: Path) -> bool:
    """Pull the image that main signed for a recipe, if there is one."""
    os.environ["PATH"] = f"{pinned_gh(cache)}:{os.environ['PATH']}"
    digest = image_registry.published("ci", image_tag.split(":", 1)[1])
    if digest is None:
        return False
    package = image_registry.package("ci")
    reference = f"{image_registry.HOST}/{package}@{digest}"
    platform = ("--platform", "linux/amd64")
    for command in (
        ["docker", "pull", *platform, reference],
        ["docker", "tag", reference, image_tag],
    ):
        subprocess.run(
            command,
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=PULL_TIMEOUT,
        )
    return True


def dev_image(image_tag: str) -> str:
    """Return the image of a recipe that main signed or this machine built.

    No other image gets this local name. So a machine that has the image
    needs neither a check nor the network.
    """
    if identity := image_id(image_tag):
        return identity
    # Outside the try: a build must not hide a refused cache.
    cache = cache_dir()
    reason = "main has signed none for this recipe"
    try:
        if pull_signed(image_tag, cache):
            return require_image(image_tag)
    except (
        OSError,
        ValueError,
        image_registry.RegistryError,
        subprocess.SubprocessError,
    ) as error:
        reason = f"the signed one can't be checked or pulled: {error}"
    print(f"Building the CI image here: {reason}", file=sys.stderr, flush=True)
    return build(image_tag)


def run_dev(
    source: Path,
    base: str,
    event: str,
    lanes: str = "",
    *,
    expected_commit: str = "",
) -> int:
    started = monotonic()
    names = requested_lanes(source, lanes)
    revision = clean_revision(source, base)
    if expected_commit and revision["commit"] != expected_commit:
        raise ValueError(
            "the commit changed while waiting. Run make ci-dev again."
        )
    identity = dev_image(tag(ROOT))
    remove_old_runs()
    directory = Path(mkdtemp(prefix="depositarai-ci-", dir=TEMP_ROOT))
    print(f"CI receipt: {directory / 'receipt.json'}", flush=True)
    report = receipt(revision, event, identity)
    if names:
        report.update(partial=True, selected_lanes=names)
    try:
        with scratch_directory(report) as scratch:
            checkout = scratch / "source"
            snapshot(source, checkout, revision)
            packages = locked_packages(checkout, identity)
            status = run_lanes(
                checkout, packages, scratch, identity, report, directory
            )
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
    parser.add_argument(
        "--preflight", action="store_true", help=argparse.SUPPRESS
    )
    parser.add_argument(
        "--expected-commit", default="", help=argparse.SUPPRESS
    )
    parser.add_argument("--base", default=os.environ.get("CI_DEV_BASE", ""))
    parser.add_argument(
        "--event", default=os.environ.get("CI_DEV_EVENT", "pull_request")
    )
    args = parser.parse_args()
    # argparse checks choices only for a given option, not for its default.
    if args.event not in EVENTS:
        parser.error(f"the event must be one of {', '.join(EVENTS)}")
    stop_on_signals()
    try:
        source = Path(git(Path.cwd(), "rev-parse", "--show-toplevel"))
        lanes = os.environ.get("LANES", "")
        if args.preflight:
            names = requested_lanes(source, lanes)
            revision = clean_revision(source, args.base)
            if names:
                print(f"Selected lanes: {' '.join(names)}", file=sys.stderr)
            print(revision["commit"])
            return 0
        return run_dev(
            source,
            args.base,
            args.event,
            lanes,
            expected_commit=args.expected_commit,
        )
    except LaneSelectionError as error:
        parser.error(str(error))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"ci-image.sh dev: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
