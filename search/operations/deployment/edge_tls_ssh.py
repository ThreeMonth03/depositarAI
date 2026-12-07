"""Read private tunnel settings and build a pinned SSH command."""

from pathlib import Path
import re
from shlex import join

from search.operations.deployment.edge_tls_config import LOOPBACK, port_number
from search.operations.shared import private_io
from search.serialization import strict_json


SSH = "/usr/bin/ssh"
INNER_HOST = "depositar-edge-tls-inner"
TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*")


def read_settings(fd, name):
    settings = strict_json(
        private_io.read_file(fd, name, mode=0o600, max_bytes=4096)
    )
    if (
        type(settings) is not dict
        or set(settings)
        != {"ssh_target", "ssh_port", "forward_port", "state_root"}
        or type(settings["ssh_target"]) is not str
        or not TARGET.fullmatch(settings["ssh_target"])
        or type(settings["state_root"]) is not str
        or not Path(settings["state_root"]).is_absolute()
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
