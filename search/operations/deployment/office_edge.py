"""Verify the office VM listener and control its maintenance marker."""

import fcntl
import os
import ssl
import subprocess
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from http.client import HTTPSConnection

from search.operations.deployment import edge_tls_assets as tls
from search.operations.deployment import (
    office_edge_config,
    runtime_docker,
)
from search.operations.deployment.public_entry import modes
from search.operations.shared import container_logging, private_io
from search.serialization import strict_json


class VmListenerError(ValueError):
    """A fixed diagnostic for a missing or incompatible VM listener."""


def _restore_time(value):
    if value is None:
        return b"unknown\n"
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None or instant <= datetime.now(timezone.utc):
        raise ValueError("vm_maintenance_restore_time_invalid")
    return (
        instant.astimezone(timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ\n")
        .encode("ascii")
    )


def _verify_vm_maintenance(public_origin, ca_file):
    host, authority, port = tls.public_authority(public_origin)
    context = ssl.create_default_context(cafile=ca_file)
    with closing(
        HTTPSConnection(host, port, context=context, timeout=5)
    ) as connection:
        connection.request("GET", "/", headers={"Host": authority})
        with connection.getresponse() as response:
            if (
                response.status != 503
                or response.getheader(office_edge_config.VM_MAINTENANCE_HEADER)
                != "planned"
                or modes.MAINTENANCE_MARKER not in response.read(8192)
            ):
                raise ValueError("vm_maintenance_not_active")


def _inspect_vm_listener():
    docker = runtime_docker.Docker("/proc/self/fd", None)
    running = docker.call(
        [
            "ps",
            "--quiet",
            "--no-trunc",
            "--filter",
            "label=com.docker.compose.project=depositar-office-edge",
            "--filter",
            "label=com.docker.compose.service=edge",
        ]
    )
    (identifier,) = runtime_docker._container_ids(running)
    inspection = docker.call(
        [
            "container",
            "inspect",
            "--format",
            "[{{json .HostConfig.LogConfig}},{{json .Mounts}}]",
            identifier,
        ]
    )
    logging, mounts = strict_json(inspection)
    return identifier, logging, mounts


def _verify_vm_logging(directory, *, rollback_to_legacy=False):
    try:
        identifier, logging, mounts = _inspect_vm_listener()
        source = str(directory.resolve())
        mounted = any(
            mount["Type"] == "bind"
            and mount["Destination"] == tls.DIRECTORY
            and mount["Source"] == source
            and mount["RW"] is False
            for mount in mounts
        )
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise VmListenerError("vm_listener_unverified") from error
    if not mounted:
        raise VmListenerError("vm_listener_unverified")
    expected = (
        {"Type": "journald", "Config": {"tag": "{{.Name}}"}}
        if rollback_to_legacy
        else container_logging.inspect_config()
    )
    if logging != expected:
        raise VmListenerError("vm_listener_logging_policy_invalid")
    return identifier


@contextmanager
def _locked_vm_directory(directory):
    fd = private_io.open_directory(directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def vm_switch_gateway(directory, command):
    """Run a host gateway switch with the same verified VM listener."""
    with _locked_vm_directory(directory):
        listener = _verify_vm_logging(directory)
        subprocess.run(command, check=True)
        if _verify_vm_logging(directory) != listener:
            raise VmListenerError("vm_listener_changed")


def vm_downtime(
    directory,
    public_origin,
    command,
    *,
    restore_at,
    ca_file,
    rollback_to_legacy=False,
):
    """Keep VM maintenance active through stop and verified startup."""
    # An interrupted or failed command leaves its maintenance response active.
    estimate = _restore_time(restore_at)
    name = office_edge_config.VM_MAINTENANCE_FILE
    with _locked_vm_directory(directory) as fd:
        private_io.write_file(fd, name, estimate, replace=True, max_bytes=32)
        _verify_vm_maintenance(public_origin, ca_file)
        subprocess.run(command, check=True)
        _verify_vm_logging(directory, rollback_to_legacy=rollback_to_legacy)
        os.unlink(name, dir_fd=fd)
