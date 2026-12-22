"""Collect bounded Docker metadata for deployment test fixtures."""

from __future__ import annotations

import math
import os
import selectors
import signal
import subprocess
import time

from . import contract

COMMAND_TIMEOUT_SECONDS = 15


# A projected inspect record: no ordinary Env, Labels, Cmd, health logs, or
# DeviceRequest Options values. Terminal nulls avoid Go template comma state.
_ENV_CONDITION = "or " + " ".join(
    f'(eq $key "{key}")' for key in contract.NVIDIA_KEYS
)


INSPECT_FORMAT = (
    '{"Id":{{json .Id}},"Image":{{json .Image}},'
    '"RestartCount":{{json .RestartCount}},"State":{'
    '"Running":{{json .State.Running}},"Paused":{{json .State.Paused}},'
    '"Restarting":{{json .State.Restarting}},"Dead":{{json .State.Dead}},'
    '"Pid":{{json .State.Pid}},"StartedAt":{{json .State.StartedAt}}},'
    '"HostConfig":{'
    '"Runtime":{{json .HostConfig.Runtime}},'
    '"PidMode":{{json .HostConfig.PidMode}},'
    '"IpcMode":{{json .HostConfig.IpcMode}},'
    '"Privileged":{{json .HostConfig.Privileged}},'
    '"Devices":{{json .HostConfig.Devices}},'
    '"DeviceCgroupRules":{{json .HostConfig.DeviceCgroupRules}},'
    '"CapAdd":{{json .HostConfig.CapAdd}},'
    '"VolumesFrom":{{json .HostConfig.VolumesFrom}},'
    '"AnnotationsPresent":{{if index .HostConfig '
    '"Annotations"}}true{{else}}false{{end}},'
    '"Binds":{{json .HostConfig.Binds}},'
    '"MountSpecsCount":{{if index .HostConfig "Mounts"}}{{len (index '
    '.HostConfig "Mounts")}}{{else}}0{{end}},'
    '"VolumeMounts":[{{range (index .HostConfig "Mounts")}}'
    '{{if eq .Type "volume"}}{{$opts := index . "VolumeOptions"}}{'
    '"Source":{{json .Source}},"Target":{{json .Target}},'
    '"ReadOnly":{{if index . "ReadOnly"}}true{{else}}false{{end}},'
    '"NoCopy":{{if and $opts (index $opts "NoCopy")}}'
    "true{{else}}false{{end}},"
    '"Subpath":{{if and $opts (index $opts "Subpath")}}'
    '{{json (index $opts "Subpath")}}'
    '{{else}}""{{end}},'
    '"DriverConfigPresent":{{if and $opts (index $opts "DriverConfig")}}'
    "true{{else}}false{{end}}},{{end}}{{end}}null],"
    '"DeviceRequests":[{{range .HostConfig.DeviceRequests}}{'
    '"Driver":{{json .Driver}},"Count":{{json .Count}},'
    '"DeviceIDs":{{json .DeviceIDs}},"Capabilities":{{json .Capabilities}},'
    '"OptionsEmpty":{{if .Options}}false{{else}}true{{end}}},{{end}}null]},'
    '"Mounts":{{json .Mounts}},"NVIDIAEnv":['
    '{{range .Config.Env}}{{$key := index (split . "=") 0}}{{if '
    + _ENV_CONDITION
    + "}}{{json .}},{{end}}{{end}}null]}"
)


def bounded_runner(argv, *, timeout, max_bytes):
    """Stream bounded local CLI output; terminate only the spawned CLI group.

    Injected runners must honor the same deadline/output contract. This default
    uses no shell, no stdin, a fixed tool PATH/locale, and no caller Docker
    context/host/config or NVIDIA variables. The explicit Linux local socket
    prevents inspecting a remote Docker host against local nvidia-smi PIDs.
    """
    _runner_limits(timeout, max_bytes)
    process = None
    selector = selectors.DefaultSelector()
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    total = 0
    completed = False
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": os.defpath, "LC_ALL": "C", "LANG": "C"},
            start_new_session=True,
        )
        for name in streams:
            stream = getattr(process, name)
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        result = _stream_command_output(
            process, selector, streams, total, timeout, max_bytes
        )
        completed = True
        return result
    except contract.GPUOwnershipError:
        raise
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise contract.GPUOwnershipError(
            "gpu_ownership_command_failed"
        ) from None
    finally:
        selector.close()
        if process is not None:
            if not completed:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            for name in streams:
                stream = getattr(process, name)
                if stream is not None:
                    stream.close()


def _stream_command_output(
    process, selector, streams, total, timeout, max_bytes
):
    deadline = time.monotonic() + timeout
    while selector.get_map():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise contract.GPUOwnershipError("gpu_ownership_command_timeout")
        for key, _mask in selector.select(remaining):
            chunk = os.read(key.fileobj.fileno(), min(65536, max_bytes + 1))
            if not chunk:
                selector.unregister(key.fileobj)
                continue
            total += len(chunk)
            if total > max_bytes:
                raise contract.GPUOwnershipError(
                    "gpu_ownership_command_output_limit"
                )
            streams[key.data].extend(chunk)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise contract.GPUOwnershipError("gpu_ownership_command_timeout")
    process.wait(timeout=remaining)
    return contract.CommandResult(
        process.returncode,
        streams["stdout"].decode("utf-8", errors="strict"),
        streams["stderr"].decode("utf-8", errors="strict"),
    )


def _runner_limits(timeout, max_bytes):
    if (
        type(timeout) not in {int, float}
        or not math.isfinite(timeout)
        or not 0 < timeout <= COMMAND_TIMEOUT_SECONDS
        or type(max_bytes) is not int
        or not 1 <= max_bytes <= contract.MAX_OUTPUT_BYTES
    ):
        raise contract.GPUOwnershipError(
            "gpu_ownership_command_limits_invalid"
        )
