"""Allocate CPU integration fixtures without claiming existing networks."""

import ipaddress
import json
import os
import re
import shutil
import uuid
from functools import wraps

BIND_CONFLICT = re.compile(
    r"bind(?:\(\))?[^\n]*[Aa]ddress already in use|port is already allocated"
)
CHANGED = re.compile(r"Pool overlaps|network \S+ not found")


def retry_networks(set_up):
    """Repeat setup after a confirmed network or listener collision."""

    @wraps(set_up)
    def retry(test):
        cls = test if isinstance(test, type) else type(test)
        for _ in range(4):
            # Undo only this attempt. A subclass can have earlier cleanups.
            earlier, cls._class_cleanups = cls._class_cleanups, []
            try:
                return set_up(test)
            except AssertionError as error:
                if not (
                    CHANGED.search(str(error))
                    or BIND_CONFLICT.search(str(error))
                ):
                    raise
                cls.doClassCleanups()
                if cls.tearDown_exceptions:
                    raise
            finally:
                cls._class_cleanups = earlier + cls._class_cleanups
        return set_up(test)

    return retry


def compose_networks(
    command, names, *, default_pool="198.18.0.0/15", allocation_prefix=28
):
    """Choose unused subnets for disposable Compose networks."""
    pool = ipaddress.ip_network(
        os.environ.get("DEPOSITAR_TEST_PUBLIC_SUBNET_POOL", default_pool)
    )
    if pool.version != 4 or not 8 <= pool.prefixlen <= 24:
        raise AssertionError("test subnet pool must be an IPv4 /8 through /24")
    used = []
    identifiers = command(
        ["docker", "network", "ls", "--quiet"]
    ).stdout.split()
    if identifiers:
        networks = json.loads(
            command(["docker", "network", "inspect", *identifiers]).stdout
        )
        used.extend(
            ipaddress.ip_network(item["Subnet"])
            for network in networks
            for item in (network["IPAM"].get("Config") or [])
            if item.get("Subnet")
        )
    if shutil.which("ip"):
        routes = json.loads(command(["ip", "-j", "route", "show"]).stdout)
        used.extend(
            ipaddress.ip_network(route["dst"], strict=False)
            for route in routes
            if route.get("dst", "default") != "default"
        )
    count = 1 << (allocation_prefix - pool.prefixlen)
    stride = 1 << (32 - allocation_prefix)
    start = uuid.uuid4().int % count
    selected = []
    for offset in range(min(count, 4096)):
        address = (
            int(pool.network_address) + ((start + offset) % count) * stride
        )
        reserved = ipaddress.ip_network((address, allocation_prefix))
        if any(reserved.overlaps(existing) for existing in used):
            continue
        # Wider reservations also leave room for derived peer subnets.
        selected.append(ipaddress.ip_network((address, 28)))
        if len(selected) == len(names):
            break
    if len(selected) != len(names):
        raise AssertionError(
            "not enough nonoverlapping disposable test subnets"
        )
    return {
        name: {
            "internal": True,
            "ipam": {"config": [{"subnet": str(subnet)}]},
        }
        for name, subnet in zip(names, selected)
    }
