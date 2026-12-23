"""Shared public-entry quota, mode and trusted proxy settings."""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network, ip_network

# The mode selector is mounted read-only in both deployment runtimes.
MODE_MOUNT = "/etc/depositar-public-entry-mode"
MODE_OPEN_FILE = MODE_MOUNT + "/current/open"
MAINTENANCE_CODE = "public_entry_maintenance"
MAINTENANCE_MARKER = b'data-public-entry-mode="maintenance"'

# Requests per second and burst of one address, for each public page and for
# the files of all pages. One page takes about ten files at once.
PAGE_LIMIT = {"rate": 3, "burst": 12}
FILE_LIMIT = {"rate": 20, "burst": 120}

QUOTA_DEFAULTS = {
    "quota_per_guest": 20,
    "quota_per_network": 60,
    "quota_global": 300,
    "quota_window_seconds": 3600,
    "session_limit": 10,
    "session_per_network": 40,
    "session_global": 1000,
    "session_window_seconds": 3600,
}

# Only named proxies on loopback or a site-sized private network may
# attest visitor addresses on the public entry.
PROXY_IPV4_RANGES = tuple(
    IPv4Network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
    )
)
PROXY_IPV6_RANGES = (IPv6Network("::1/128"), IPv6Network("fc00::/7"))
PROXY_PREFIX_MINIMUM = {4: 16, 6: 48}


@dataclass(frozen=True)
class EntryQuotas:
    """Quota ceilings and windows supplied by a validated entry profile."""

    quota_per_guest: int = QUOTA_DEFAULTS["quota_per_guest"]
    quota_per_network: int = QUOTA_DEFAULTS["quota_per_network"]
    quota_global: int = QUOTA_DEFAULTS["quota_global"]
    quota_window_seconds: int = QUOTA_DEFAULTS["quota_window_seconds"]
    quota_individual_window_seconds: int | None = None
    quota_network_window_seconds: int | None = None
    quota_global_window_seconds: int | None = None
    session_limit: int = QUOTA_DEFAULTS["session_limit"]
    session_per_network: int = QUOTA_DEFAULTS["session_per_network"]
    session_global: int = QUOTA_DEFAULTS["session_global"]
    session_window_seconds: int = QUOTA_DEFAULTS["session_window_seconds"]
    tightened_quotas: dict[str, int] | None = None


def _is_private_proxy(network):
    if isinstance(network, IPv4Network):
        return any(network.subnet_of(private) for private in PROXY_IPV4_RANGES)
    return any(network.subnet_of(private) for private in PROXY_IPV6_RANGES)


def _trusted_proxy(raw, *, narrow):
    if type(raw) is not str:
        raise ValueError("public_entry_trusted_proxy_invalid")
    try:
        network = ip_network(raw, strict=True)
    except ValueError:
        raise ValueError("public_entry_trusted_proxy_invalid") from None
    if network.prefixlen == 0 or network.is_multicast:
        raise ValueError("public_entry_trusted_proxy_invalid")
    if narrow and (
        network.prefixlen < PROXY_PREFIX_MINIMUM[network.version]
        or not _is_private_proxy(network)
    ):
        raise ValueError("public_entry_trusted_proxy_invalid")
    return str(network)


def normalize_trusted_proxies(cidrs, *, narrow=False):
    """Validate unique proxy CIDRs and preserve their input order."""
    if type(cidrs) is not list or len(cidrs) > 16:
        raise ValueError("public_entry_trusted_proxy_invalid")
    if narrow and not cidrs:
        raise ValueError("public_entry_trusted_proxy_required")
    normalized = tuple(_trusted_proxy(cidr, narrow=narrow) for cidr in cidrs)
    if len(set(normalized)) != len(normalized):
        raise ValueError("public_entry_trusted_proxy_invalid")
    return normalized
