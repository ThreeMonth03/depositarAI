"""Validate the entry quotas and allowlist that a site keeps in Helm."""

import ipaddress
from collections.abc import Mapping
from dataclasses import fields
from math import gcd
from typing import Any

from depositarai.environment import number_fault
from depositarai.operations.deployment.release.commands import ReleaseError
from depositarai.operations.deployment.release.retired_settings import migrate

from .policy import QUOTA_DEFAULTS, EntryQuotas
from .quota import CEILINGS, WINDOWS

LIMIT_BOUNDS = {
    "quota_global": (1, 100000),
    "quota_per_guest": (1, 10000),
    "quota_per_network": (1, 100000),
    "quota_window_seconds": (60, 604800),
    "quota_guest_window_seconds": (60, 604800),
    "quota_network_window_seconds": (60, 604800),
    "quota_global_window_seconds": (60, 604800),
    "session_per_guest": (1, 1000),
    "session_per_network": (1, 10000),
    "session_global": (1, 100000),
    "session_window_seconds": (60, 86400),
}

# One source network may use at most this fraction of a site-wide budget,
# so a few networks cannot exhaust it for everyone else.
NETWORK_SHARE = 4


class PublicEntryError(ValueError):
    """A closed code, and in ``detail`` the field and what it should be.

    Neither repeats a secret or a text of the operator. Numbers are fine.
    """

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.detail = detail


def _require(condition: bool, code: str, detail: str = ""):
    if not condition:
        raise PublicEntryError("public_entry_" + code, detail)


def _fits(narrow: tuple[int, int], wide: tuple[int, int]):
    """Tell whether a narrower limit can bind before the wider one.

    Each limit is ``(count, window_seconds)``. Within one narrow window the
    wider scope admits at most its count once per wider window that the
    narrow window spans, so equal windows reduce to comparing counts.
    """
    (count, window), (wide_count, wide_window) = narrow, wide
    return count <= wide_count * -(-window // wide_window)


def _network_share_fits(network: tuple[int, int], total: tuple[int, int]):
    network_count, network_window = network
    total_count, total_window = total
    # With epoch-aligned counters, the latest possible start of a global
    # window within a network window is one gcd before the network reset.
    last_offset = network_window - gcd(network_window, total_window)
    windows = (
        last_offset + total_window + network_window - 1
    ) // network_window
    return network_count * windows * NETWORK_SHARE <= total_count


# Each count must fit into the wider one.
NESTING = (
    ("quota_per_guest", "quota_per_network", _fits),
    ("quota_per_network", "quota_global", _network_share_fits),
    ("quota_per_guest", "quota_global", _fits),
    ("session_per_guest", "session_per_network", _fits),
    ("session_per_network", "session_global", _network_share_fits),
)


def _validate_quota_limits(value: Mapping[str, Any], where: str = ""):
    """Validate admission limits, their windows and their nesting."""
    for name, bounds in LIMIT_BOUNDS.items():
        if name in value and (fault := number_fault(value[name], *bounds)):
            raise PublicEntryError(
                "public_entry_limits_invalid", f"{where}{name}: {fault}"
            )
    limits = QUOTA_DEFAULTS.copy()
    limits.update(
        (name, value[name]) for name in LIMIT_BOUNDS if name in value
    )

    def limit(count: str):
        name = WINDOWS.get(count, "session_window_seconds")
        window = limits.get(name)
        return limits[count], window or limits["quota_window_seconds"]

    for name, larger, fits in NESTING:
        few, many = limit(name), limit(larger)
        part = "a quarter of " if fits is _network_share_fits else ""
        kind = "session" if name.startswith("session") else "network"
        _require(
            fits(few, many),
            kind + "_limits_invalid",
            f"{where}{name}: {few[0]} in {few[1]} s doesn't fit into "
            f"{part}{larger}, {many[0]} in {many[1]} s",
        )


def _validate_quota_modes(value: Mapping[str, Any]):
    if "tightened_quotas" not in value:
        return
    tightened: dict[str, int] = value["tightened_quotas"]
    _require(
        type(tightened) is dict and tightened.keys() == set(CEILINGS),
        "tightened_quotas_invalid",
        "tightened_quotas: expected exactly " + ", ".join(CEILINGS),
    )
    normal = {name: value.get(name, QUOTA_DEFAULTS[name]) for name in CEILINGS}
    _validate_quota_limits({**value, **tightened}, "tightened_quotas.")
    looser = [name for name in CEILINGS if tightened[name] > normal[name]]
    _require(
        not looser and tightened != normal,
        "tightened_quotas_invalid",
        f"tightened_quotas: expected less than normal, too high: {looser}",
    )


def _parse_abuse_settings(value: Mapping[str, Any], parsed: dict[str, Any]):
    if "observability_access" in value:
        _require(
            type(value["observability_access"]) is bool,
            "observability_access_invalid",
            "observability_access: expected true or false",
        )
    if "abuse_allowlist" not in value:
        return
    entries = value["abuse_allowlist"]
    _require(
        type(entries) is list and len(entries) <= 32,
        "abuse_allowlist",
        "abuse_allowlist: expected a list of at most 32 networks",
    )
    networks = []
    for position, entry in enumerate(entries, 1):
        detail = (
            f"abuse_allowlist, entry {position}: expected the first address "
            "and the prefix of a new network, at least /24 (IPv6 /64)"
        )
        if type(entry) is not str or "%" in entry:
            raise PublicEntryError("public_entry_abuse_allowlist", detail)
        try:
            network = ipaddress.ip_network(entry, strict=True)
        except ValueError:
            raise PublicEntryError(
                "public_entry_abuse_allowlist", detail
            ) from None
        _require(
            network.prefixlen >= (24 if network.version == 4 else 64)
            and not network.is_multicast
            and not network.is_unspecified
            # nginx geo looks up mapped client addresses as IPv4.
            and not (
                isinstance(network, ipaddress.IPv6Network)
                and network.network_address.ipv4_mapped is not None
            )
            and str(network) not in networks,
            "abuse_allowlist",
            detail,
        )
        networks.append(str(network))
    parsed["abuse_allowlist"] = tuple(networks)


def validate_entry_policy(value: Mapping[str, Any]):
    """Validate ``entryPolicy``. A field without a value has its default."""
    # Remove after 2027-03-31: callers can supply a policy on its own.
    if isinstance(value, dict):
        try:
            value = migrate({"entryPolicy": value})["entryPolicy"]
        except ReleaseError as error:
            raise PublicEntryError("public_entry_fields", str(error)) from None
    quotas = {field.name for field in fields(EntryQuotas)}
    allowed = quotas | {"abuse_allowlist", "observability_access"}
    _require(
        type(value) is dict and value.keys() <= allowed,
        "fields",
        "entryPolicy: expected only " + ", ".join(sorted(allowed)),
    )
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
