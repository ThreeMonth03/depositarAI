"""Count free Docker network blocks and choose a public-entry subnet."""

import os
import re
import subprocess
from ipaddress import IPv4Network, ip_network
from itertools import chain

from search.operations.config import _BRIDGE_RANGES
from search.serialization import strict_json

POOL_VARIABLE = "DEPOSITARAI_NETWORK_POOL"
DEFAULT_POOL = "10.253.0.0/17"
BRIDGE_PREFIX = 28
_DOCKER_DEFAULTS = (
    ("172.17.0.0/16", 16),
    ("172.18.0.0/16", 16),
    ("172.19.0.0/16", 16),
    ("172.20.0.0/14", 16),
    ("172.24.0.0/14", 16),
    ("172.28.0.0/14", 16),
    ("192.168.0.0/16", 20),
)
_INSPECT_FORMAT = (
    '{"name":{{json .Name}},"ipam":{{json .IPAM.Config}},"id":{{json .Id}}}'
)
_ID = re.compile(r"[0-9a-f]{64}\Z")

ERROR_CODES = frozenset(
    {
        "network_pool_invalid",
        "network_pool_inventory_failed",
        "network_pool_exhausted",
    }
)


class NetworkPoolError(ValueError):
    """Closed Docker network diagnostics without host addresses or output."""


def publishing_subnet(edge_subnet, reserved):
    """Select the first free /28 after the edge within its private range."""
    edge = IPv4Network(edge_subnet)
    private = next(pool for pool in _BRIDGE_RANGES if edge.subnet_of(pool))
    peers = [edge, *(IPv4Network(subnet) for subnet in reserved)]
    start = int(edge.broadcast_address) + 1
    step = 1 << (32 - BRIDGE_PREFIX)
    addresses = chain(
        range(start, int(private.broadcast_address) + 1, step),
        range(int(private.network_address), start, step),
    )
    for address in addresses:
        candidate = IPv4Network((address, BRIDGE_PREFIX))
        if all(not candidate.overlaps(peer) for peer in peers):
            return candidate
    raise NetworkPoolError("network_pool_exhausted")


def ingress_reservations(config):
    """Return the configured native public entry's publishing reservation."""
    entry = config.native_public_entry
    if entry is None or entry.ingress_subnet is None:
        return ()
    return (entry.ingress_subnet,)


def product_pool():
    """Read the optional private IPv4 range for newly created bridges."""
    try:
        pool = IPv4Network(os.environ.get(POOL_VARIABLE, DEFAULT_POOL))
        if 16 <= pool.prefixlen <= BRIDGE_PREFIX and any(
            pool.subnet_of(private) for private in _BRIDGE_RANGES
        ):
            return pool
    except ValueError:
        pass
    raise NetworkPoolError("network_pool_invalid")


def _json(raw):
    return strict_json(raw.encode("utf-8") if isinstance(raw, str) else raw)


def _default_pools(call):
    raw = _json(call(["info", "--format", "{{json .DefaultAddressPools}}"]))
    if raw is None or raw == []:
        return [(IPv4Network(base), size) for base, size in _DOCKER_DEFAULTS]
    if type(raw) is not list or len(raw) > 256:
        raise ValueError
    pools = []
    for entry in raw:
        base = ip_network(entry["Base"])
        size = entry["Size"]
        if (
            type(size) is not int
            or not base.prefixlen <= size <= base.max_prefixlen
        ):
            raise ValueError
        if base.version == 4:
            pools.append((base, size))
    # Docker sorts by address and prefix length, preserving the first
    # setting for identical bases and discarding contained bases.
    distinct = []
    for base, size in sorted(pools, key=lambda entry: entry[0]):
        if not distinct or not base.overlaps(distinct[-1][0]):
            distinct.append((base, size))
    return distinct


def require_local_daemon(call):
    """Require the Docker client's effective endpoint to be a Unix socket."""
    try:
        raw = call(
            [
                "context",
                "inspect",
                "--format",
                "{{.Endpoints.docker.Host}}",
            ]
        )
        host = raw.decode("ascii") if isinstance(raw, bytes) else raw
        if type(host) is str and host.strip().startswith("unix:///"):
            return
    except NetworkPoolError:
        raise
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    raise NetworkPoolError("network_pool_inventory_failed")


def _host_routes():
    """Read IPv4 destinations on the Linux host running the local daemon."""
    result = subprocess.run(
        ["ip", "-j", "-4", "route", "show", "table", "all"],
        check=True,
        capture_output=True,
        timeout=10,
        stdin=subprocess.DEVNULL,
    )
    if len(result.stdout) > 4 * 1024**2:
        raise ValueError
    rows = strict_json(result.stdout)
    if type(rows) is not list:
        raise ValueError
    routes = []
    for row in rows:
        if row["dst"] in {"default", "0.0.0.0/0"}:
            continue
        routes.append(IPv4Network(row["dst"]))
    return routes


def _inspect(call, references):
    rows = []
    for offset in range(0, len(references), 128):
        batch = references[offset : offset + 128]
        raw = call(["network", "inspect", "--format", _INSPECT_FORMAT, *batch])
        rows.extend(_json(line) for line in raw.splitlines())
    return rows


def _inventory(call):
    raw = call(["network", "ls", "--quiet", "--no-trunc"])
    ids = raw.decode("ascii") if type(raw) is bytes else raw
    ids = ids.splitlines()
    if (
        len(ids) > 2048
        or len(set(ids)) != len(ids)
        or any(_ID.fullmatch(identifier) is None for identifier in ids)
    ):
        raise ValueError
    rows = _inspect(call, ids)
    if sorted(row["id"] for row in rows) != sorted(ids):
        raise ValueError
    subnets = [
        ip_network(spec["Subnet"])
        for row in rows
        for spec in row["ipam"] or []
    ]
    occupied = [subnet for subnet in subnets if subnet.version == 4]
    occupied.extend(_host_routes())
    return occupied


def _observe(call, reserved):
    try:
        defaults = _default_pools(call)
        occupied = _inventory(call)
        occupied.extend(IPv4Network(subnet) for subnet in reserved)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        raise NetworkPoolError("network_pool_inventory_failed") from None
    return defaults, occupied


def _pool_separate(pool, defaults):
    if any(pool.overlaps(base) for base, _ in defaults):
        raise NetworkPoolError("network_pool_invalid")


def _capacity(pool, prefix, occupied):
    # Index the covered blocks so large custom Docker pools stay bounded.
    start = int(pool.network_address)
    end = int(pool.broadcast_address)
    shift = 32 - prefix
    ranges = sorted(
        (
            (max(start, int(net.network_address)) - start) >> shift,
            (min(end, int(net.broadcast_address)) - start) >> shift,
        )
        for net in occupied
        if pool.overlaps(net)
    )
    total = 1 << (prefix - pool.prefixlen)
    used, previous_end = 0, -1
    for first, last in ranges:
        used += max(0, last - max(previous_end, first - 1))
        previous_end = max(previous_end, last)
    return {"total": total, "remaining": total - used}


def capacity(call, *, reserved=()):
    """Count free blocks after networks, host routes and reservations."""
    pool = product_pool()
    defaults, occupied = _observe(call, reserved)
    _pool_separate(pool, defaults)
    default = {"total": 0, "remaining": 0}
    for base, prefix in defaults:
        for field, count in _capacity(base, prefix, occupied).items():
            default[field] += count
    return {
        "docker_default": default,
        "product": _capacity(pool, BRIDGE_PREFIX, occupied),
    }
