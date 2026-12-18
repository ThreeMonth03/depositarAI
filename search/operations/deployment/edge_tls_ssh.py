"""Read private tunnel settings and build a pinned SSH command."""

import os
import re
from pathlib import Path
from shlex import join

from search.operations.deployment.edge_tls_assets import LOOPBACK, port_number
from search.operations.shared import private_io
from search.serialization import strict_json

SSH = "/usr/bin/ssh"
INNER_HOST = "depositar-edge-tls-inner"
TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*")


def _read_settings(fd, name):
    settings = strict_json(
        private_io.read_file(fd, name, mode=0o600, max_bytes=4096)
    )
    common = {"ssh_target", "ssh_port", "forward_port"}
    if (
        type(settings) is not dict
        or set(settings)
        not in (common | {"state_root"}, common | {"k3s_origin_port"})
        or type(settings["ssh_target"]) is not str
        or not TARGET.fullmatch(settings["ssh_target"])
    ):
        raise ValueError("edge_tls_reverse_settings_invalid")
    port_number(settings["ssh_port"])
    port_number(settings["forward_port"])
    return settings


def _ssh(directory, key):
    return [
        SSH,
        "-F",
        "/dev/null",
        "-T",
        "-a",
        "-x",
        "-o",
        "BatchMode=yes",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        f"UserKnownHostsFile={directory / 'known_hosts'}",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        "PreferredAuthentications=publickey",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "IdentityAgent=none",
        "-i",
        str(directory / key),
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
    ]


def command(directory, settings, origin_port):
    target = settings["ssh_target"]
    user, _ = target.split("@")
    proxy = [
        *_ssh(directory, "transport_id"),
        "-p",
        str(settings["ssh_port"]),
        "--",
        target,
        "edge-tls-transport",
    ]
    # OpenSSH expands percent tokens before invoking the proxy through a shell.
    proxy_command = join(proxy).replace("%", "%%")
    forward_port = settings["forward_port"]
    return [
        *_ssh(directory, "id"),
        "-N",
        "-o",
        f"ProxyCommand={proxy_command}",
        "-R",
        f"{LOOPBACK}:{forward_port}:{LOOPBACK}:{origin_port}",
        "--",
        f"{user}@{INNER_HOST}",
    ]


def reverse_command(settings_path):
    """Build the office tunnel from a private origin selection."""
    directory = settings_path.parent
    fd = private_io.open_directory(directory)
    try:
        settings = _read_settings(fd, settings_path.name)
    finally:
        os.close(fd)
    if "k3s_origin_port" in settings:
        origin_port = port_number(settings["k3s_origin_port"])
    else:
        from search.operations.deployment import edge_tls

        state_root = settings["state_root"]
        if type(state_root) is not str or not Path(state_root).is_absolute():
            raise ValueError("edge_tls_reverse_settings_invalid")
        origin_port = edge_tls.reverse_origin_port(Path(state_root))
    return command(directory, settings, origin_port)
