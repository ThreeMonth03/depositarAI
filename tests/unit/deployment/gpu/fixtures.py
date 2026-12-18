"""GPU ownership fixtures fixtures and regressions."""

from __future__ import annotations

import copy
import json
from dataclasses import asdict
from pathlib import Path

from search.operations.config import GPUConfig, ProductConfig
from search.operations.deployment.gpu import collect as gpu_collect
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


class FakeRunner:
    def __init__(self, containers=(), *, compute="", pids=None):
        self.containers = {row["Id"]: copy.deepcopy(row) for row in containers}
        self.compute = compute
        self.pids = {} if pids is None else pids
        self.calls = []
        self.ps_count = 0
        self.inspect_count = {}
        self.new_ids = None
        self.changed_inspect = None
        self.result_override = None
        self.default_runtime = "runc"

    def __call__(self, argv, *, timeout, max_bytes):
        self.calls.append((argv, timeout, max_bytes))
        if self.result_override is not None:
            return self.result_override
        if argv[0] == "nvidia-smi":
            result = self._nvidia_output(argv)
        elif argv[0] == "python3":
            result = self._python_probe_output(argv)
        else:
            result = self._docker_output(argv)
        return gpu_contract.CommandResult(0, result)

    def _nvidia_output(self, argv):
        if argv[1] == "--query-gpu=uuid,index":
            return INVENTORY
        return self.compute

    def _python_probe_output(self, argv):
        if argv[1:5] != ["-I", "-S", "-B", "-c"]:
            raise AssertionError("metadata probe must use isolated Python")
        return "ok\n"

    def _docker_output(self, argv):
        if (
            tuple(argv[: len(gpu_collect.DOCKER_PREFIX)])
            != gpu_collect.DOCKER_PREFIX
        ):
            raise AssertionError("wrong local Docker command prefix")
        command = argv[len(gpu_collect.DOCKER_PREFIX)]
        if command == "info":
            return json.dumps(
                {"OSType": "linux", "DefaultRuntime": self.default_runtime}
            )
        if command == "ps":
            return self._docker_ps_output()
        if command == "inspect":
            return self._docker_inspect_output(argv[-1])
        if command == "top":
            if argv[-2:] != ["-eo", "pid"]:
                raise AssertionError("top must omit secret command lines")
            return self.pids[argv[-3]]
        raise AssertionError("mutating or unsupported Docker command")

    def _docker_ps_output(self):
        self.ps_count += 1
        ids = (
            self.containers
            if self.ps_count == 1 or self.new_ids is None
            else self.new_ids
        )
        return "\n".join(sorted(ids))

    def _docker_inspect_output(self, identifier):
        self.inspect_count[identifier] = (
            self.inspect_count.get(identifier, 0) + 1
        )
        row = copy.deepcopy(self.containers[identifier])
        if (
            self.inspect_count[identifier] > 1
            and self.changed_inspect is not None
        ):
            self.changed_inspect(row)
        row["HostConfig"]["DeviceRequests"].append(None)
        if "VolumeMounts" in row["HostConfig"]:
            row["HostConfig"]["VolumeMounts"].append(None)
        row["NVIDIAEnv"].append(None)
        return json.dumps(row)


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


class LocalVolumeRunner(FakeRunner):
    def __init__(self, containers=()):
        super().__init__(containers)
        self.root = "/var/lib/docker"
        self.volume_calls = 0
        self.info_calls = 0
        self.changed_metadata = None
        self.changed_root = None

    def __call__(self, argv, **limits):
        if (
            argv[0] == "docker"
            and argv[len(gpu_collect.DOCKER_PREFIX)] == "volume"
        ):
            self.calls.append((argv, limits["timeout"], limits["max_bytes"]))
            self.volume_calls += 1
            metadata = asdict(local_volume_proof(argv[-1], self.root))
            del metadata["docker_root_dir"]
            if self.changed_metadata is not None:
                self.changed_metadata(metadata, self.volume_calls)
            return gpu_contract.CommandResult(0, json.dumps(metadata))
        result = super().__call__(argv, **limits)
        if (
            argv[0] == "docker"
            and argv[len(gpu_collect.DOCKER_PREFIX)] == "info"
        ):
            self.info_calls += 1
            info = json.loads(result.stdout)
            info["DockerRootDir"] = (
                self.changed_root
                if self.info_calls > 1 and self.changed_root is not None
                else self.root
            )
            return gpu_contract.CommandResult(0, json.dumps(info))
        return result
