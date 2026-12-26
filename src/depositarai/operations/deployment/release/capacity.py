"""Read-only scheduler headroom check for a single-node k3s release."""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from fractions import Fraction
from subprocess import SubprocessError
from typing import TYPE_CHECKING, Any

from depositarai.operations.deployment.refresh.record import SLOT

if TYPE_CHECKING:
    from depositarai.operations.deployment.refresh.cluster import Cluster

GPU = "nvidia.com/gpu"
RESOURCES = ("cpu", "memory", GPU)
MIB = 1024**2
CPU_RESERVE_M = 100
SCALES = {
    "": 1,
    "n": Fraction(1, 10**9),
    "u": Fraction(1, 10**6),
    "m": Fraction(1, 1000),
    **{unit: 1000**i for i, unit in enumerate("kMGTPE", 1)},
    **{f"{unit}i": 1024**i for i, unit in enumerate("KMGTPE", 1)},
}


def _quantity(value: str | int | float):
    match = re.fullmatch(
        r"(\+?(?:\d+(?:\.\d*)?|\.\d+))([a-zA-Z]*|[eE][+-]?\d+)",
        str(value),
    )
    if match is None:
        raise ValueError("invalid resource quantity")
    number, unit = match.groups()
    scale = SCALES.get(unit)
    if scale is None:
        scale = Fraction(10) ** int(unit[1:])
    return Fraction(number) * scale


def _container_request(
    container: Mapping[str, Any],
    statuses: Mapping[str, Mapping[str, Any]],
    resource: str,
):
    resources = container.get("resources", {})
    status = statuses.get(container["name"], {})
    return max(
        _quantity(
            resources.get("requests", {}).get(
                resource, resources.get("limits", {}).get(resource, 0)
            )
        ),
        _quantity(status.get("allocatedResources", {}).get(resource, 0)),
        _quantity(
            status.get("resources", {}).get("requests", {}).get(resource, 0)
        ),
    )


def _pod_request(
    spec: Mapping[str, Any], status: Mapping[str, Any], resource: str
):
    statuses = {
        row["name"]: row
        for key in ("containerStatuses", "initContainerStatuses")
        for row in status.get(key, ())
    }
    application = sum(
        _container_request(container, statuses, resource)
        for container in spec["containers"]
    )
    sidecars = init_peak = 0
    for container in spec.get("initContainers", ()):
        request = _container_request(container, statuses, resource)
        if container.get("restartPolicy") == "Always":
            sidecars += request
            request = 0
        init_peak = max(init_peak, sidecars + request)
    total = max(application + sidecars, init_peak)
    requests = spec.get("resources", {}).get("requests", {})
    if resource in requests:
        total = max(
            _quantity(requests[resource]),
            _quantity(status.get("allocatedResources", {}).get(resource, 0)),
        )
    return total + _quantity(spec.get("overhead", {}).get(resource, 0))


def pod_requests(spec: Mapping[str, Any]):
    """Return the scheduler's CPU in millicores and memory in bytes."""
    return (
        math.ceil(1000 * _pod_request(spec, {}, "cpu")),
        _pod_request(spec, {}, "memory"),
    )


def _live_replicas(deployment: Mapping[str, Any] | None):
    return deployment["spec"].get("replicas", 1) if deployment else 0


def _replacement_deltas(
    requests: Sequence[Fraction],
    incumbent: Mapping[str, Any],
    replacements: int,
):
    pod = incumbent["spec"]["template"]["spec"]
    return (
        replacements * max(0, request - _pod_request(pod, {}, resource))
        for resource, request in zip(RESOURCES, requests, strict=True)
    )


def _surge_pods(strategy: Mapping[str, Any], replicas: int, incumbents: int):
    if strategy.get("type") == "Recreate" or not incumbents:
        return 0
    rolling = strategy.get("rollingUpdate") or {}
    surge = str(rolling.get("maxSurge", "25%"))
    if surge.endswith("%"):
        return math.ceil(Fraction(replicas * int(surge[:-1]), 100))
    return int(surge)


def _request_plan(
    request: Fraction | int,
    delta: Fraction | int,
    added_pods: int,
    surge_pods: int,
):
    added = added_pods * request
    return {
        "rollout_growth": added + (0 if surge_pods else delta),
        "surge": surge_pods * request,
        "final_growth": added + delta,
    }


def _planned_capacity(
    deployments: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Mapping[str, Any]],
    scale_down_only: Collection[str],
):
    for name, spec in deployments.items():
        replicas = spec.get("replicas", 1)
        if not replicas or name in scale_down_only:
            continue
        strategy = spec.get("strategy") or {}
        incumbent = live.get(name)
        incumbents = _live_replicas(incumbent)
        added_pods = max(0, replicas - incumbents)
        surge = min(
            replicas - added_pods, _surge_pods(strategy, replicas, incumbents)
        )
        extra_pods = surge + added_pods
        pod = spec["template"]["spec"]
        requests = tuple(
            _pod_request(pod, {}, resource) for resource in RESOURCES
        )
        cpu, memory, gpu = requests
        cpu_delta, memory_delta, gpu_delta = (
            _replacement_deltas(requests, incumbent, min(incumbents, replicas))
            if incumbent and incumbents
            else (0, 0, 0)
        )
        if not any((extra_pods, cpu_delta, memory_delta, gpu_delta)):
            continue
        gpus = math.ceil(gpu)
        yield {
            "deployment": name,
            "extra_pods": extra_pods,
            "cpu": _request_plan(
                math.ceil(1000 * cpu),
                math.ceil(1000 * cpu_delta),
                added_pods,
                surge,
            ),
            "memory": _request_plan(memory, memory_delta, added_pods, surge),
            "surge_gpu": gpus * surge,
            "additional_gpu": gpus * added_pods
            + (0 if surge else math.ceil(gpu_delta)),
        }


def _scheduled_pods(
    node: Mapping[str, Any], pods: Iterable[Mapping[str, Any]]
):
    return [
        pod
        for pod in pods
        if pod["spec"].get("nodeName") == node["metadata"]["name"]
        and pod["status"].get("phase") not in {"Succeeded", "Failed"}
    ]


def _available(node: Mapping[str, Any], pods: Sequence[Mapping[str, Any]]):
    return (
        _quantity(node["status"]["allocatable"].get(resource, 0))
        - sum(
            _pod_request(pod["spec"], pod["status"], resource) for pod in pods
        )
        for resource in RESOURCES
    )


def scale_down_targets(
    deployments: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Mapping[str, Any]],
):
    """Return the target counts of Deployments whose plans remove replicas."""
    return {
        name: replicas
        for name, spec in deployments.items()
        if (replicas := spec.get("replicas", 1))
        < _live_replicas(live.get(name))
    }


def _controller_uid(metadata: Mapping[str, Any], kind: str):
    return next(
        (
            ref["uid"]
            for ref in metadata.get("ownerReferences", ())
            if ref.get("kind") == kind and ref.get("controller") is True
        ),
        None,
    )


def replica_set_owners(
    replica_sets: Iterable[Mapping[str, Any]],
    deployments_by_uid: Mapping[str, str],
):
    """Map ReplicaSet UIDs to the tracked Deployment controller names."""
    owners = {}
    for row in replica_sets:
        metadata = row["metadata"]
        uid = _controller_uid(metadata, "Deployment")
        owner = deployments_by_uid.get(uid) if uid is not None else None
        if owner is not None:
            owners[metadata["uid"]] = owner
    return owners


def _scale_down_credit(
    pods: Sequence[Mapping[str, Any]],
    namespace: str,
    targets: Mapping[str, int],
    owners: Mapping[str, str] | None,
):
    if not owners:
        return 0, 0
    by_deployment = {name: [] for name in targets}
    for pod in pods:
        metadata = pod["metadata"]
        if metadata["namespace"] != namespace or metadata.get(
            "deletionTimestamp"
        ):
            continue
        uid = _controller_uid(metadata, "ReplicaSet")
        name = owners.get(uid) if uid is not None else None
        if name in by_deployment:
            by_deployment[name].append(pod)
    # A partial scale-down can retain any of the live Pods. Count only the
    # minimum requests that must be released for each resource.
    return (
        sum(
            sum(
                sorted(
                    _pod_request(pod["spec"], pod["status"], resource)
                    for pod in incumbents
                )[: max(0, len(incumbents) - targets[name])]
            )
            for name, incumbents in by_deployment.items()
        )
        for resource in ("cpu", "memory")
    )


def _rollout_request(request: Mapping[str, Fraction | int]):
    return request["rollout_growth"] + request["surge"]


def _largest_request(planned: Sequence[Mapping[str, Any]], resource: str):
    return max(
        (
            row
            for row in planned
            if row["extra_pods"] or row[resource]["rollout_growth"]
        ),
        key=lambda row: _rollout_request(row[resource]),
        default=None,
    )


def _surge_report(row: Mapping[str, Any] | None):
    if row is None:
        return None
    return {
        "deployment": row["deployment"],
        "cpu_m": _rollout_request(row["cpu"]),
        "memory_mi": math.ceil(_rollout_request(row["memory"]) / MIB),
    }


def _required_request(planned: Sequence[Mapping[str, Any]], resource: str):
    requests = [row[resource] for row in planned]
    rollout = sum(request["rollout_growth"] for request in requests) + max(
        (request["surge"] for request in requests), default=0
    )
    # Rolling replacements can also increase the steady-state total.
    return max(rollout, sum(request["final_growth"] for request in requests))


def _resource_refusals(
    requirements: Iterable[tuple[str, Fraction | int, Fraction | int]],
):
    return [
        resource
        for resource, required, available in requirements
        if required and required > available
    ]


def evaluate_capacity(
    nodes: Mapping[str, Any],
    pods: Mapping[str, Any],
    namespace: str,
    deployments: Mapping[str, Mapping[str, Any]],
    live: Mapping[str, Mapping[str, Any]],
    *,
    replica_set_deployments: Mapping[str, str] | None = None,
    scale_down_only: Collection[str] = (),
):
    """Return request headroom and all refusals for the planned Deployments.

    Use live Deployment templates to measure growth during replacements.
    Credit for pure scale-downs requires the mapping from live ReplicaSet
    UIDs to their Deployment controllers.
    """
    [node] = nodes["items"]
    scheduled = _scheduled_pods(node, pods["items"])
    free_cpu, free_memory, free_gpu = _available(node, scheduled)
    credit_cpu, credit_memory = _scale_down_credit(
        scheduled,
        namespace,
        scale_down_targets(deployments, live),
        replica_set_deployments,
    )
    planned = list(_planned_capacity(deployments, live, scale_down_only))
    cpu_largest = _largest_request(planned, "cpu")
    memory_largest = _largest_request(planned, "memory")
    cpu_required = _required_request(planned, "cpu")
    cpu_required += CPU_RESERVE_M if cpu_largest else 0
    memory_required = _required_request(planned, "memory")
    # Only Pending Pods in the release namespace block by phase alone.
    # Any nonterminal Pod bound to the node still counts against its capacity.
    pending = sum(
        pod["metadata"]["namespace"] == namespace
        and pod["status"].get("phase") == "Pending"
        for pod in pods["items"]
    )
    reasons = ["pending_pods"] if pending else []
    reasons.extend(
        _resource_refusals(
            (
                ("cpu", cpu_required, (free_cpu + credit_cpu) * 1000),
                ("memory", memory_required, free_memory + credit_memory),
            )
        )
    )
    gpu_deployments = [row for row in planned if row["surge_gpu"]]
    if gpu_deployments:
        reasons.append("gpu_surge")
    additional_gpu = sum(row["additional_gpu"] for row in planned)
    if additional_gpu and additional_gpu > free_gpu:
        reasons.append("gpu_capacity")
    return {
        "capacity_preflight": "refused" if reasons else "ok",
        "reasons": reasons,
        "free_cpu_m": math.floor(free_cpu * 1000),
        "free_memory_mi": math.floor(free_memory / MIB),
        "scale_down_credit_cpu_m": math.floor(credit_cpu * 1000),
        "scale_down_credit_memory_mi": math.floor(credit_memory / MIB),
        "free_gpu": math.floor(free_gpu),
        "pending_pods": pending,
        "largest_cpu_surge": _surge_report(cpu_largest),
        "largest_memory_surge": _surge_report(memory_largest),
        "required_cpu_m": cpu_required,
        "required_memory_mi": math.ceil(memory_required / MIB),
        "cpu_reserve_m": CPU_RESERVE_M,
        "additional_gpu": additional_gpu,
        "gpu_surge_deployments": [
            {"deployment": row["deployment"], "gpus": row["surge_gpu"]}
            for row in gpu_deployments
        ],
    }


def capacity_counts(report: Mapping[str, Any]):
    """Select the numeric capacity fields for journal receipts."""
    counts = {
        key: report[key]
        for key in (
            "free_cpu_m",
            "free_memory_mi",
            "scale_down_credit_cpu_m",
            "scale_down_credit_memory_mi",
            "free_gpu",
            "pending_pods",
            "cpu_reserve_m",
            "required_cpu_m",
            "required_memory_mi",
            "additional_gpu",
        )
    }
    for key in ("largest_cpu_surge", "largest_memory_surge"):
        surge = report[key]
        if surge is not None:
            counts[key] = {
                "cpu_m": surge["cpu_m"],
                "memory_mi": surge["memory_mi"],
            }
    return counts


class SchedulerCapacityError(Exception):
    """The refresh could not establish scheduler capacity."""

    def __init__(self, error: Exception):
        super().__init__("scheduler_capacity_unavailable")
        self.report = {
            "status": str(self),
            "stage": "scheduler_capacity",
            "exception": type(error).__name__,
        }


def refresh_capacity(
    cluster: Cluster,
    namespace: str,
    active: str,
    candidate: str,
    retired: str | None,
):
    """Read scheduler capacity for the candidate's inherited Pod template.

    The refresh deletes the retired slot before it starts the candidate.
    """
    try:
        pods = [
            pod
            for pod in cluster.get("pods", "--all-namespaces")["items"]
            if retired is None
            or pod["metadata"].get("labels", {}).get(SLOT) != retired
        ]
        spec = cluster.get("deployment", active)["spec"]
        spec["replicas"] = 1
        report = evaluate_capacity(
            cluster.get("nodes"),
            {"items": pods},
            namespace,
            {candidate: spec},
            {
                row["metadata"]["name"]: row
                for row in cluster.get("deployments")["items"]
            },
        )
    except (
        OSError,
        SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ArithmeticError,
        RecursionError,
    ) as error:
        raise SchedulerCapacityError(error) from None
    return spec, report
