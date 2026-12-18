"""Check the actual namespace and mounts of an offline CI lane."""

import errno
import os
import socket
from pathlib import Path


def main() -> None:
    interfaces = {name for _, name in socket.if_nameindex()}
    if interfaces != {"lo"}:
        raise SystemExit(
            f"unexpected network interfaces: {sorted(interfaces)}"
        )
    with socket.socket() as connection:
        connection.settimeout(2)
        if connection.connect_ex(("192.0.2.1", 443)) != errno.ENETUNREACH:
            raise SystemExit("offline lane did not reject an external route")
    if Path("/var/run/docker.sock").exists():
        raise SystemExit("offline lane can see a Docker socket")
    for path in ("/", "/opt/ci-env"):
        if not os.statvfs(path).f_flag & os.ST_RDONLY:
            raise SystemExit(f"expected a read-only mount at {path}")
    if os.umask(0o022) != 0o022:
        raise SystemExit("check did not start with umask 022")
    print(
        "Offline lane has loopback only, no external route or Docker socket, "
        "and read-only root and lock environment."
    )


if __name__ == "__main__":
    main()
