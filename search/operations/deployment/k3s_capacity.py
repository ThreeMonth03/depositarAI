"""Read-only scheduler headroom check for a single-node k3s release."""

import math
import re
from fractions import Fraction
from subprocess import SubprocessError

GPU = "nvidia.com/gpu"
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


def _quantity(value):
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


def _container_request(container, statuses, resource):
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


def _pod_request(spec, status, resource):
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


def _planned_capacity(deployments, live_replicas):
    for name, spec in deployments.items():
        replicas = spec.get("replicas", 1)
        if not replicas:
            continue
        strategy = spec.get("strategy") or {}
        rolling = strategy.get("rollingUpdate") or {}
        surge = int(str(rolling.get("maxSurge", "25%")).removesuffix("%"))
        pod = spec["template"]["spec"]
        gpus = math.ceil(_pod_request(pod, {}, GPU))
        incumbents = live_replicas.get(name, 0)
        can_surge = surge > 0 and strategy.get("type") != "Recreate"
        yield {
            "deployment": name,
            "cpu_m": math.ceil(1000 * _pod_request(pod, {}, "cpu")),
            "memory": _pod_request(pod, {}, "memory"),
            "surge_gpu": gpus if incumbents and can_surge else 0,
            "additional_gpu": gpus * max(0, replicas - incumbents),
        }


def _available(node, pods):
    live = [
        pod
        for pod in pods
        if pod["spec"].get("nodeName") == node["metadata"]["name"]
        and pod["status"].get("phase") not in {"Succeeded", "Failed"}
    ]
    return (
        _quantity(node["status"]["allocatable"].get(resource, 0))
        - sum(
            _pod_request(pod["spec"], pod["status"], resource) for pod in live
        )
        for resource in ("cpu", "memory", GPU)
    )


def _surge_report(row):
    if row is None:
        return None
    return {
        "deployment": row["deployment"],
        "cpu_m": row["cpu_m"],
        "memory_mi": math.ceil(row["memory"] / MIB),
    }


def evaluate_capacity(nodes, pods, namespace, deployments, live_replicas):
    """Return request headroom and all refusals for the planned Deployments."""
    [node] = nodes["items"]
    free_cpu, free_memory, free_gpu = _available(node, pods["items"])
    planned = list(_planned_capacity(deployments, live_replicas))
    cpu_largest = max(planned, key=lambda row: row["cpu_m"], default=None)
    memory_largest = max(planned, key=lambda row: row["memory"], default=None)
    # Only Pending Pods in the release namespace block by phase alone.
    # Any nonterminal Pod bound to the node still counts against its capacity.
    pending = sum(
        pod["metadata"]["namespace"] == namespace
        and pod["status"].get("phase") == "Pending"
        for pod in pods["items"]
    )
    reasons = ["pending_pods"] if pending else []
    if cpu_largest and free_cpu * 1000 < cpu_largest["cpu_m"] + CPU_RESERVE_M:
        reasons.append("cpu")
    if memory_largest and free_memory < memory_largest["memory"]:
        reasons.append("memory")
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
        "free_gpu": math.floor(free_gpu),
        "pending_pods": pending,
        "largest_cpu_surge": _surge_report(cpu_largest),
        "largest_memory_surge": _surge_report(memory_largest),
        "cpu_reserve_m": CPU_RESERVE_M,
        "additional_gpu": additional_gpu,
        "gpu_surge_deployments": [
            {"deployment": row["deployment"], "gpus": row["surge_gpu"]}
            for row in gpu_deployments
        ],
    }


def capacity_counts(report):
    """Select the numeric capacity fields for journal receipts."""
    counts = {
        key: report[key]
        for key in (
            "free_cpu_m",
            "free_memory_mi",
            "free_gpu",
            "pending_pods",
            "cpu_reserve_m",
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

    def __init__(self, error):
        super().__init__("scheduler_capacity_unavailable")
        self.report = {
            "status": str(self),
            "stage": "scheduler_capacity",
            "exception": type(error).__name__,
        }


def refresh_capacity(cluster, namespace, active, candidate):
    """Read scheduler capacity for the candidate's inherited Pod template."""
    try:
        spec = cluster.get("deployment", active)["spec"]
        spec["replicas"] = 1
        report = evaluate_capacity(
            cluster.get("nodes"),
            cluster.get("pods", "--all-namespaces"),
            namespace,
            {candidate: spec},
            {
                row["metadata"]["name"]: row["spec"].get("replicas", 1)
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
