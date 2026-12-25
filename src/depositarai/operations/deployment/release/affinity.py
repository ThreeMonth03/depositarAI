"""Check k3s workload and sandbox threads against the Pod CPU boundary."""

import json
import os
import subprocess
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

POD_CPUS = frozenset(range(16, 32))


def cri_json(endpoint: str, *args: str):
    result = subprocess.run(
        ["k3s", "crictl", "--runtime-endpoint", endpoint, *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return json.loads(result.stdout)


def running_ids(
    endpoint: str,
    command: Sequence[str],
    key: str,
    running: str,
    inactive: set[str],
):
    items = cri_json(endpoint, *command, "-o", "json")[key]
    states = {}
    for item in items:
        ident, state = item["id"], item["state"]
        if (
            not ident.isalnum()
            or ident in states
            or state not in inactive | {running}
        ):
            raise ValueError("invalid CRI inventory")
        states[ident] = state
    ids = {ident for ident, state in states.items() if state == running}
    if not ids:
        raise ValueError("empty running CRI inventory")
    return ids


def cri_pids(endpoint: str):
    sandboxes = running_ids(
        endpoint, ("pods",), "items", "SANDBOX_READY", {"SANDBOX_NOTREADY"}
    )
    containers = running_ids(
        endpoint,
        ("ps", "-a"),
        "containers",
        "CONTAINER_RUNNING",
        {"CONTAINER_CREATED", "CONTAINER_EXITED"},
    )
    pids = {}
    for command, ids, state in (
        ("inspectp", sandboxes, "SANDBOX_READY"),
        ("inspect", containers, "CONTAINER_RUNNING"),
    ):
        for ident in sorted(ids):
            item = cri_json(endpoint, command, "-o", "json", ident)
            pid = item["info"]["pid"]
            if (
                item["status"]["id"] != ident
                or item["status"]["state"] != state
            ):
                raise ValueError("CRI status changed")
            if type(pid) is not int or pid <= 0:
                raise ValueError("running CRI object has no PID")
            pids[command, ident] = pid
    if len(set(pids.values())) != len(pids):
        raise ValueError("ambiguous CRI PIDs")
    return pids


def cpu_list(value: str):
    cpus = set()
    for span in value.strip().split(","):
        first, _, last = span.partition("-")
        start, end = int(first), int(last or first)
        if not 0 <= start <= end <= 1048575:
            raise ValueError("invalid CPU range")
        cpus.update(range(start, end + 1))
    return cpus


def cgroup_threads(root: Path):
    """Capture all threads in a cgroup v2 subtree."""
    # Path.rglob can suppress traversal errors, which would hide live threads.
    files = [root]
    threads = set()
    while files:
        group = files.pop()
        files.extend(path for path in group.iterdir() if path.is_dir())
        threads.update(
            int(tid) for tid in (group / "cgroup.threads").read_text().split()
        )
    return threads


def proc_stat(process: Path):
    comm, _, tail = (
        (process / "stat").read_text(errors="replace").rpartition(")")
    )
    fields = tail.split()
    return comm.partition("(")[2], fields[0], int(fields[1]), fields[19]


def runtime_shim(process: Path, socket: str, namespace: str):
    argv = os.fsdecode((process / "cmdline").read_bytes()).split("\0")
    value = argv[argv.index("-namespace") + 1]
    if value != namespace:
        return False
    address = argv[argv.index("-address") + 1].removeprefix("unix://")
    return os.path.realpath(address) == socket


def shim_descendants(proc: Path, socket: str, namespace: str):
    children = defaultdict(list)
    shims = []
    for process in proc.iterdir():
        if not process.name.isdecimal():
            continue
        try:
            name, state, parent, _ = proc_stat(process)
        except FileNotFoundError:
            continue  # A process disappeared before it could be inventoried.
        children[parent].append(int(process.name))
        if (
            name.startswith("containerd-shim")
            and state not in {"Z", "X"}
            and runtime_shim(process, socket, namespace)
        ):
            shims.append(int(process.name))

    if not shims:
        raise ValueError("no shim matches the active runtime")
    pending = [child for shim in shims for child in children[shim]]
    descendants = set()
    while pending:
        pid = pending.pop()
        if pid not in descendants:
            descendants.add(pid)
            pending.extend(children[pid])
    return descendants


def thread_snapshot(
    proc: Path, roots: Sequence[Path], socket: str, namespace: str
):
    active = cgroup_threads(roots[0])
    threads = active.union(*(cgroup_threads(root) for root in roots[1:]))
    for pid in shim_descendants(proc, socket, namespace):
        threads.add(pid)
        threads.update(
            int(p.name) for p in (proc / str(pid) / "task").iterdir()
        )

    starts = {}
    for tid in threads:
        _, state, _, start = proc_stat(proc / str(tid))
        if tid <= 0 or state in {"Z", "X"}:
            raise ValueError("unresolved live thread")
        starts[tid] = start
    return active, starts


def check_affinity(
    endpoint: str,
    namespace: str,
    roots: Sequence[Path],
    proc: Path = Path("/proc"),
):
    """Reconcile live CRI PIDs against the process tree and Pod cgroups."""
    try:
        if not endpoint.startswith("unix:///") or not namespace or not roots:
            raise ValueError(
                "runtime endpoint, namespace and Pod roots required"
            )
        socket = os.path.realpath(endpoint.removeprefix("unix://"))
        pids = cri_pids(endpoint)
        active, starts = thread_snapshot(proc, roots, socket, namespace)
        if not set(pids.values()) <= starts.keys():
            return "pod_affinity_unavailable"
        for tid in sorted(starts):
            mask = os.sched_getaffinity(tid)
            if not mask or not mask <= POD_CPUS:
                return "pod_thread_affinity_mismatch"
        if starts.keys() != active:
            return "pod_task_outside_cgroup"
        # The ancestor cpuset is a hard ceiling even for newly spawned threads.
        for group in (roots[0].parent, roots[0]):
            if (
                cpu_list((group / "cpuset.cpus.effective").read_text())
                != POD_CPUS
            ):
                return "pod_cpuset_mismatch"
        if pids != cri_pids(endpoint) or (active, starts) != thread_snapshot(
            proc, roots, socket, namespace
        ):
            return "pod_affinity_unavailable"
    except (
        OSError,
        subprocess.SubprocessError,
        IndexError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
    ):
        return "pod_affinity_unavailable"
    return "ok"
