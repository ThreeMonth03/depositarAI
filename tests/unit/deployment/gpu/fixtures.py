"""Fixtures for the pure GPU snapshot validator."""

from __future__ import annotations

from pathlib import Path

from search.operations.config import GPUConfig, ProductConfig
from search.operations.deployment.gpu import contract as gpu_contract

UUIDS = tuple(
    f"GPU-00000000-0000-0000-0000-{index:012d}" for index in range(1, 5)
)


GPUS = GPUConfig(UUIDS[0], (UUIDS[1], UUIDS[2]), UUIDS[3])


CONFIG = ProductConfig(
    2,
    Path("/state"),
    Path("/api"),
    Path("/embedding"),
    Path("/reranker"),
    GPUS,
)


INVENTORY = "\n".join(f"{value}, {index}" for index, value in enumerate(UUIDS))


IMAGE = "sha256:" + "a" * 64


SCOPE_ID = "1" * 64


PLANNER_ID = "2" * 64


RERANKER_ID = "3" * 64


CPU_ID = "4" * 64


SCOPE = gpu_contract.GPUContainerProof(SCOPE_ID, IMAGE, "scope", (UUIDS[0],))


PLANNER = gpu_contract.GPUContainerProof(
    PLANNER_ID, IMAGE, "planner", UUIDS[1:3]
)


RERANKER = gpu_contract.GPUContainerProof(
    RERANKER_ID, IMAGE, "reranker", (UUIDS[3],)
)


def container(identifier=CPU_ID, *, pid=100, gpu_uuids=()):
    return {
        "Id": identifier,
        "Image": IMAGE,
        "RestartCount": 0,
        "State": {
            "Running": True,
            "Paused": False,
            "Restarting": False,
            "Dead": False,
            "Pid": pid,
            "StartedAt": "2026-10-08T00:00:00.000000000Z",
        },
        "HostConfig": {
            "Runtime": "runc",
            "PidMode": "",
            "IpcMode": "private",
            "Privileged": False,
            "Devices": None,
            "DeviceCgroupRules": None,
            "CapAdd": None,
            "VolumesFrom": None,
            "AnnotationsPresent": False,
            "Binds": None,
            "MountSpecsCount": 0,
            "DeviceRequests": []
            if not gpu_uuids
            else [
                {
                    "Driver": "nvidia",
                    "Count": 0,
                    "DeviceIDs": list(gpu_uuids),
                    "Capabilities": [["gpu"]],
                    "OptionsEmpty": True,
                }
            ],
        },
        "Mounts": [],
        "NVIDIAEnv": [],
    }


def scope_container():
    return container(SCOPE_ID, pid=101, gpu_uuids=SCOPE.gpu_uuids)


def bind(row, source, target="/data"):
    row["HostConfig"]["Binds"] = [f"{source}:{target}:ro,rprivate"]
    row["Mounts"] = [
        {
            "Type": "bind",
            "Source": source,
            "Destination": target,
            "Propagation": "rprivate",
            "RW": False,
        }
    ]
    return row


def trace_bff(source, identifier=CPU_ID):
    row = bind(container(identifier), source, "/run/depositar/traces")
    row["HostConfig"].update(Binds=None, MountSpecsCount=1)
    row["Mounts"][0]["RW"] = True
    row["NVIDIAEnv"] = ["NVIDIA_VISIBLE_DEVICES=void"]
    return row


def local_volume_proof(name="catalog-index", root="/var/lib/docker"):
    return gpu_contract.LocalVolumeProof(
        name=name,
        driver="local",
        scope="local",
        options_empty=True,
        mountpoint=root + "/volumes/" + name + "/_data",
        created_at="2026-10-21T00:00:00Z",
        docker_root_dir=root,
    )


def volume_container(proof=None):
    proof = local_volume_proof() if proof is None else proof
    row = container()
    row["HostConfig"]["MountSpecsCount"] = 1
    row["Mounts"] = [
        {
            "Type": "volume",
            "Name": proof.name,
            "Driver": "local",
            "Source": proof.mountpoint,
            "Destination": "/usr/share/opensearch/data",
            "RW": True,
            "Propagation": "",
        }
    ]
    return row
