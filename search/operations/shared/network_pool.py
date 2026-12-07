"""Provision explicit product bridges while preserving sealed Compose plans."""

from contextlib import contextmanager
from hashlib import sha256
from ipaddress import IPv4Network, ip_network
import json
import os
import re
import subprocess

from search.operations.config import _BRIDGE_RANGES

POOL_VARIABLE = "DEPOSITARAI_NETWORK_POOL"
DEFAULT_POOL = "10.253.0.0/17"
BRIDGE_PREFIX = 28
INFERENCE_BRIDGE_ROLES = ("inference", "ranking")
_INITIAL_DYNAMIC_BRIDGES = (
    "catalog-search-backend",
    *INFERENCE_BRIDGE_ROLES,
    "release-website",
    "session-store-private",
    "gateway-ingress-or-private",
)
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
        "network_subnet_conflict",
        "network_create_failed",
    }
)


class NetworkPoolError(ValueError):
    """Closed Docker network diagnostics without host addresses or output."""


def initial_dynamic_bridge_count():
    """Count dynamic bridges for one catalog, inference, release and edge."""
    # Native public mode uses fixed ingress and one dynamic private bridge.
    return len(_INITIAL_DYNAMIC_BRIDGES)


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


def _default_pools(call):
    raw = json.loads(
        call(["info", "--format", "{{json .DefaultAddressPools}}"])
    )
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
    rows = json.loads(result.stdout)
    if type(rows) is not list:
        raise ValueError
    return [
        IPv4Network(destination)
        for row in rows
        if (destination := row["dst"]) not in {"default", "0.0.0.0/0"}
    ]


def _inspect(call, references):
    rows = []
    for offset in range(0, len(references), 128):
        batch = references[offset : offset + 128]
        raw = call(["network", "inspect", "--format", _INSPECT_FORMAT, *batch])
        rows.extend(json.loads(line) for line in raw.splitlines())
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
    return {row["name"] for row in rows}, occupied


def _observe(call):
    try:
        return _default_pools(call), _inventory(call)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ):
        raise NetworkPoolError("network_pool_inventory_failed") from None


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


def capacity(call):
    """Count IPv4 blocks available after Docker networks and host routes."""
    pool = product_pool()
    defaults, (_, occupied) = _observe(call)
    _pool_separate(pool, defaults)
    default = {"total": 0, "remaining": 0}
    for base, prefix in defaults:
        for field, count in _capacity(base, prefix, occupied).items():
            default[field] += count
    return {
        "docker_default": default,
        "product": _capacity(pool, BRIDGE_PREFIX, occupied),
    }


def _choose(pool, name, occupied):
    subnets = list(pool.subnets(new_prefix=BRIDGE_PREFIX))
    start = int.from_bytes(sha256(name.encode()).digest()[:4], "big")
    for offset in range(len(subnets)):
        subnet = subnets[(start + offset) % len(subnets)]
        if not any(subnet.overlaps(other) for other in occupied):
            return subnet
    raise NetworkPoolError("network_pool_exhausted")


def _planned(compose, pool, inventory):
    names, occupied = inventory
    dynamic = []
    networks = {}
    for role, policy in sorted(compose["networks"].items()):
        if policy.get("external") is True:
            continue
        if policy["name"] in names:
            raise NetworkPoolError("network_subnet_conflict")
        names.add(policy["name"])
        configs = policy.get("ipam", {}).get("config", [])
        if not configs:
            dynamic.append((role, policy))
            continue
        (ipam,) = configs
        subnet = IPv4Network(ipam["subnet"])
        if any(subnet.overlaps(other) for other in occupied):
            raise NetworkPoolError("network_subnet_conflict")
        occupied.append(subnet)
        networks[role] = policy, ipam
    for role, policy in dynamic:
        subnet = _choose(pool, policy["name"], occupied)
        occupied.append(subnet)
        networks[role] = policy, {"subnet": str(subnet)}
    return networks


def preflight(call, compose):
    """Validate settings and plan every fresh bridge without writing."""
    pool = product_pool()
    defaults, inventory = _observe(call)
    _pool_separate(pool, defaults)
    return _planned(compose, pool, inventory)


def _create_args(project, role, policy, ipam):
    args = ["network", "create", "--driver", "bridge"]
    for flag in ("internal", "attachable"):
        if policy.get(flag):
            args.append("--" + flag)
    for key, value in sorted(policy.get("driver_opts", {}).items()):
        args += ["--opt", f"{key}={value}"]
    for field, flag in (
        ("subnet", "subnet"),
        ("gateway", "gateway"),
        ("ip_range", "ip-range"),
    ):
        if field in ipam:
            args += ["--" + flag, ipam[field]]
    return [
        *args,
        "--label",
        "com.docker.compose.project=" + project,
        "--label",
        "com.docker.compose.network=" + role,
        policy["name"],
    ]


def _create(call, project, role, policy, ipam):
    try:
        raw = call(_create_args(project, role, policy, ipam))
        identifier = (
            raw.decode("ascii") if type(raw) is bytes else raw
        ).strip()
        if _ID.fullmatch(identifier) is not None:
            return identifier
    except (OSError, ValueError, subprocess.SubprocessError):
        # A competing Docker client can claim the subnet after observation.
        try:
            names, occupied = _inventory(call)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            subprocess.SubprocessError,
        ):
            raise NetworkPoolError("network_create_failed") from None
        subnet = IPv4Network(ipam["subnet"])
        if policy["name"] in names or any(
            subnet.overlaps(net) for net in occupied
        ):
            raise NetworkPoolError("network_subnet_conflict") from None
    raise NetworkPoolError("network_create_failed")


@contextmanager
def provision(call, compose):
    """Create only fresh owned bridges and keep their IDs through Compose up.

    Compose recognizes its project and network labels on the bridges. Keeping
    IPAM out of the sealed plans lets older checkouts use the same networks
    during a gateway rollback and verify a running shared inference slot.
    """
    planned = preflight(call, compose)
    created = {}
    try:
        for role, (policy, ipam) in planned.items():
            identifier = _create(call, compose["name"], role, policy, ipam)
            created[identifier] = policy["name"], ipam["subnet"]
        _verify_created(call, created)
        yield
        _verify_created(call, created)
    except BaseException:
        for identifier in reversed(created):
            try:
                # Docker refuses when a container still uses the bridge.
                call(["network", "rm", identifier])
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        raise


def _verify_created(call, created):
    try:
        rows = _inspect(call, [name for name, _ in created.values()])
        if sorted(row["id"] for row in rows) != sorted(created):
            raise NetworkPoolError("network_subnet_conflict")
        for row in rows:
            (ipam,) = row["ipam"]
            if (row["name"], ipam["Subnet"]) != created[row["id"]]:
                raise ValueError
    except NetworkPoolError:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ):
        raise NetworkPoolError("network_create_failed") from None
