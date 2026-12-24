"""Validate the entry quotas and allowlist that a site keeps in Helm."""

import ipaddress
from dataclasses import fields
from math import gcd

from .policy import QUOTA_DEFAULTS, EntryQuotas
from .quota import CEILINGS

LIMIT_BOUNDS = {
    "quota_global": (1, 100000),
    "quota_per_guest": (1, 10000),
    "quota_per_network": (1, 100000),
    "quota_window_seconds": (60, 604800),
    "quota_individual_window_seconds": (60, 604800),
    "quota_network_window_seconds": (60, 604800),
    "quota_global_window_seconds": (60, 604800),
    "session_limit": (1, 1000),
    "session_per_network": (1, 10000),
    "session_global": (1, 100000),
    "session_window_seconds": (60, 86400),
}

# One source network may use at most this fraction of a site-wide budget,
# so a few networks cannot exhaust it for everyone else.
NETWORK_SHARE = 4


class PublicEntryError(ValueError):
    """Closed diagnostics: never interpolate secret or operator input bytes."""


def _require(condition, code):
    if not condition:
        raise PublicEntryError("public_entry_" + code)


def _fits(narrow, wide):
    """Tell whether a narrower limit can bind before the wider one.

    Each limit is ``(count, window_seconds)``. Within one narrow window the
    wider scope admits at most its count once per wider window that the
    narrow window spans, so equal windows reduce to comparing counts.
    """
    (count, window), (wide_count, wide_window) = narrow, wide
    return count <= wide_count * -(-window // wide_window)


def _network_share_fits(network, total):
    network_count, network_window = network
    total_count, total_window = total
    # With epoch-aligned counters, the latest possible start of a global
    # window within a network window is one gcd before the network reset.
    last_offset = network_window - gcd(network_window, total_window)
    windows = (
        last_offset + total_window + network_window - 1
    ) // network_window
    return network_count * windows * NETWORK_SHARE <= total_count


def _validate_quota_limits(value):
    """Validate admission limits, their windows and their nesting."""
    for name, (low, high) in LIMIT_BOUNDS.items():
        if name in value:
            _require(
                type(value[name]) is int and low <= value[name] <= high,
                "limits_invalid",
            )
    limits = QUOTA_DEFAULTS.copy()
    limits.update(
        (name, value[name]) for name in LIMIT_BOUNDS if name in value
    )

    def limit(count, rule):
        window = limits.get("quota_" + rule + "_window_seconds")
        return limits[count], window or limits["quota_window_seconds"]

    total = limit("quota_global", "global")
    guest = limit("quota_per_guest", "individual")
    network = limit("quota_per_network", "network")
    _require(
        _fits(guest, network)
        and _network_share_fits(network, total)
        and _fits(guest, total),
        "network_limits_invalid",
    )
    _require(
        limits["session_limit"] <= limits["session_per_network"]
        and limits["session_per_network"] * NETWORK_SHARE
        <= limits["session_global"],
        "session_limits_invalid",
    )


def _validate_quota_modes(value):
    if "tightened_quotas" not in value:
        return
    tightened = value["tightened_quotas"]
    _require(
        type(tightened) is dict and tightened.keys() == set(CEILINGS),
        "tightened_quotas_invalid",
    )
    normal = {name: value.get(name, QUOTA_DEFAULTS[name]) for name in CEILINGS}
    _validate_quota_limits({**value, **tightened})
    _require(
        all(tightened[name] <= normal[name] for name in CEILINGS)
        and tightened != normal,
        "tightened_quotas_invalid",
    )


def _parse_abuse_settings(value, parsed):
    if "observability_access" in value:
        _require(
            type(value["observability_access"]) is bool,
            "observability_access_invalid",
        )
    if "abuse_allowlist" not in value:
        return
    entries = value["abuse_allowlist"]
    _require(type(entries) is list and len(entries) <= 32, "abuse_allowlist")
    networks = []
    for entry in entries:
        if type(entry) is not str or "%" in entry:
            raise PublicEntryError("public_entry_abuse_allowlist")
        network = ipaddress.ip_network(entry, strict=True)
        _require(
            network.prefixlen >= (24 if network.version == 4 else 64)
            and not network.is_multicast
            and not network.is_unspecified
            # nginx geo looks up mapped client addresses as IPv4.
            and not (
                isinstance(network, ipaddress.IPv6Network)
                and network.network_address.ipv4_mapped is not None
            ),
            "abuse_allowlist",
        )
        networks.append(str(network))
    _require(len(set(networks)) == len(networks), "abuse_allowlist")
    parsed["abuse_allowlist"] = tuple(networks)


def validate_entry_policy(value):
    """Validate ``entryPolicy``. A field without a value has its default."""
    quotas = {field.name for field in fields(EntryQuotas)}
    allowed = quotas | {"abuse_allowlist", "observability_access"}
    _require(type(value) is dict and value.keys() <= allowed, "fields")
    parsed = {"abuse_allowlist": (), "observability_access": False, **value}
    _parse_abuse_settings(value, parsed)
    _validate_quota_limits(value)
    _validate_quota_modes(value)
    return {
        "quotas": EntryQuotas(
            **{name: parsed.pop(name) for name in quotas & value.keys()}
        ),
        **parsed,
    }
