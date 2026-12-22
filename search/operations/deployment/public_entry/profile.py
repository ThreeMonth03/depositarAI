"""Validate public ingress profiles and project the k3s policy."""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from dataclasses import asdict, dataclass, fields
from math import gcd
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from search.operations.config import native_gateway_network
from search.operations.deployment import (
    composition,
    edge_assets,
    edge_tls_config,
    tls,
)
from search.operations.shared import (
    namespace,
    network_pool,
    private_io,
)
from search.operations.shared.paths import repository_root
from search.serialization import strict_json

from .antibot import NETWORK
from .policy import QUOTA_DEFAULTS, EntryQuotas, normalize_trusted_proxies
from .quota import CEILINGS

APISIX_IMAGE = (
    "apache/apisix:3.21.0-debian@sha256:"
    "1741a8e1186e5c39ea10e6b4fb3e682534d1705efb8328195de5b41ad0657380"
)
_json = edge_assets.asset_json
APISIX_AUDIT_HTTP = edge_assets.APISIX_AUDIT_HTTP
REDIS_CONFIG = edge_assets.REDIS_CONFIG
PROJECT = "depositar-ai-public-entry"
MAX_CONFIG_BYTES = 16384
HEX = re.compile(r"[0-9a-f]{64}\Z")
PRIVATE_IPV4 = tuple(
    ipaddress.IPv4Network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
ROOT = repository_root()
REQUIRED_FIELDS = frozenset(
    {
        "schema_version",
        "state_root",
        "public_origin",
        "edge_secret_file",
        "redis_password_file",
    }
)
OPTIONAL_FIELDS = frozenset(
    {
        "loopback_port",
        "quota_global",
        "quota_window_seconds",
        "session_limit",
        "session_per_network",
        "session_global",
        "session_window_seconds",
        "tightened_quotas",
        "trusted_proxy_cidrs",
        "network_subnets",
        "native_gateway_subnet",
        "native_gateway_tls",
        "edge_tls_subnet",
        "access_mode",
        "quota_per_guest",
        "quota_per_network",
        "quota_individual_window_seconds",
        "quota_network_window_seconds",
        "quota_global_window_seconds",
        "guest_session_secret_file",
        "antibot_enabled",
        "antibot_signing_key_file",
        "abuse_allowlist",
        "observability_access",
    }
)
RETIRED_FIELDS = frozenset(
    {
        "oidc_issuer",
        "oidc_discovery",
        "oidc_client_id",
        "oidc_client_secret_file",
        "oidc_session_secret_file",
        "oidc_ca_file",
        "quota_per_account",
        "quota_guest_pool",
        "quota_user_pool",
        "quota_pool_window_seconds",
    }
)
OPERATOR_CODES = frozenset(
    {
        "public_entry_oidc_retired",
        "public_entry_access_mode_retired",
        "public_entry_staging_capacity",
        "public_entry_notice_unverified",
    }
)
LIMIT_BOUNDS = {
    "loopback_port": (1024, 65535),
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
DEFAULT_LIMITS = {"loopback_port": 18084, **QUOTA_DEFAULTS}

# One source network may use at most this fraction of a site-wide budget,
# so a few networks cannot exhaust it for everyone else.
NETWORK_SHARE = 4


class PublicEntryError(ValueError):
    """Closed diagnostics: never interpolate secret or operator input bytes."""

    remove_fields: tuple[str, ...]


@dataclass(frozen=True)
class PublicEntryConfig:
    schema_version: int
    state_root: Path
    public_origin: str
    edge_secret_file: Path
    redis_password_file: Path
    access_mode: str = "anonymous"
    quota_per_guest: int = DEFAULT_LIMITS["quota_per_guest"]
    quota_per_network: int = DEFAULT_LIMITS["quota_per_network"]
    guest_session_secret_file: Path | None = None
    antibot_enabled: bool = False
    antibot_signing_key_file: Path | None = None
    loopback_port: int = DEFAULT_LIMITS["loopback_port"]
    quota_global: int = DEFAULT_LIMITS["quota_global"]
    quota_window_seconds: int = DEFAULT_LIMITS["quota_window_seconds"]
    # Each turn rule may count in its own window; None uses
    # quota_window_seconds.
    quota_individual_window_seconds: int | None = None
    quota_network_window_seconds: int | None = None
    quota_global_window_seconds: int | None = None
    session_limit: int = DEFAULT_LIMITS["session_limit"]
    session_per_network: int = DEFAULT_LIMITS["session_per_network"]
    session_global: int = DEFAULT_LIMITS["session_global"]
    session_window_seconds: int = DEFAULT_LIMITS["session_window_seconds"]
    tightened_quotas: dict[str, int] | None = None
    trusted_proxy_cidrs: tuple[str, ...] = ()
    network_subnets: dict[str, str] | None = None
    native_gateway_subnet: str | None = None
    native_gateway_tls: Path | None = None
    edge_tls_subnet: str | None = None

    abuse_allowlist: tuple[str, ...] | None = None
    observability_access: bool | None = None

    def to_k3s_policy(self):
        """Adapt a native entry profile during the rollback window."""
        from search.operations.deployment.k3s_assets import K3sEntryPolicy

        if (
            not self.native_gateway_subnet
            or self.native_gateway_tls is None
            or self.edge_tls_subnet
            or not self.antibot_enabled
        ):
            raise ValueError("k3s_native_shadow_profile_required")
        return K3sEntryPolicy(
            public_origin=self.public_origin,
            tls_directory=self.native_gateway_tls,
            trusted_proxy_cidrs=self.trusted_proxy_cidrs,
            quotas=EntryQuotas(
                **{
                    field.name: getattr(self, field.name)
                    for field in fields(EntryQuotas)
                }
            ),
            abuse_allowlist=self.abuse_allowlist or (),
            observability_access=bool(self.observability_access),
        )

    def publishing_subnet(self) -> ipaddress.IPv4Network:
        """Reserve the deterministic publishing subnet for a new profile."""
        if (subnets := self.network_subnets) is None:
            raise PublicEntryError("public_entry_network_subnets_required")
        reserved = (self.native_gateway_subnet, self.edge_tls_subnet)
        peers = (*subnets.values(), *reserved)
        try:
            return network_pool.publishing_subnet(
                subnets[NETWORK],
                (subnet for subnet in peers if subnet is not None),
            )
        except network_pool.NetworkPoolError:
            raise PublicEntryError(
                "public_entry_network_subnets_overlap"
            ) from None

    def input_paths(self, config_file):
        """Return the private configuration, state and material paths."""
        return (Path(os.path.normpath(config_file)),) + tuple(
            path for path in vars(self).values() if isinstance(path, Path)
        )

    def to_dict(self):
        result = asdict(self)
        for key, value in result.items():
            if isinstance(value, Path):
                result[key] = str(value)
        result["trusted_proxy_cidrs"] = list(self.trusted_proxy_cidrs)
        if self.abuse_allowlist is not None:
            result["abuse_allowlist"] = list(self.abuse_allowlist)
        # Unset optional fields stay absent, so earlier configurations keep
        # the same canonical form.
        return {
            key: value for key, value in result.items() if value is not None
        }


def _require(condition, code):
    if not condition:
        raise PublicEntryError("public_entry_" + code)


def standalone_notice_mount(key_source):
    """Use the product state root from the private backend's key binding."""
    key = Path(key_source)
    _require(
        key.is_absolute()
        and ".." not in key.parts
        and len(key.parts) >= 4
        and key.parts[-2:] == ("secrets", "api_key"),
        "notice_unverified",
    )
    return composition.notice_mount(key.parents[1])


def verify_notice_directory(source, *, create=False):
    directory = Path(source)
    try:
        namespace.check_directory(directory.parent, private=True)
        os.close(private_io.open_directory(directory, create=create))
    except (OSError, ValueError):
        raise PublicEntryError("public_entry_notice_unverified") from None


def _path(raw, repo_root, *, inspect=True):
    _require(
        type(raw) is str and raw and not any(c in raw for c in "\x00\r\n,"),
        "path_invalid",
    )
    path = Path(raw)
    _require(
        path.is_absolute() and ".." not in path.parts and path != Path("/"),
        "path_invalid",
    )
    _require(
        path != repo_root
        and repo_root not in path.parents
        and path not in repo_root.parents,
        "path_in_repository",
    )
    _require(
        not inspect
        or all(not item.is_symlink() for item in (path, *path.parents)),
        "path_symlink",
    )
    return path


def _read_private(path, *, uid, maximum):
    parent = path.parent.lstat()
    _require(
        stat.S_ISDIR(parent.st_mode)
        and parent.st_uid == uid
        and stat.S_IMODE(parent.st_mode) == 0o700,
        "file_parent_unsafe",
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == uid
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) in (0o400, 0o600),
            "file_unsafe",
        )
        _require(1 <= before.st_size <= maximum, "file_size")
        encoded = os.read(fd, maximum + 1)
        after = os.fstat(fd)
        _require(
            len(encoded) == before.st_size
            and private_io.identity(before) == private_io.identity(after)
            and private_io.identity(after)
            == private_io.identity(path.lstat()),
            "file_changed",
        )
        return encoded
    finally:
        os.close(fd)


def validate_public_origin(raw: str) -> SplitResult:
    """Validate the fixed HTTPS origin shared by the public entry proxies."""
    _require(
        type(raw) is str
        and 1 <= len(raw) <= 2048
        and raw.isascii()
        and not any(c.isspace() or ord(c) < 32 for c in raw),
        "url_invalid",
    )
    value = urlsplit(raw)
    if (
        value.scheme != "https"
        or not (hostname := value.hostname)
        or value.username is not None
        or value.password is not None
        or value.query
        or value.fragment
        or "\\" in raw
    ):
        raise PublicEntryError("public_entry_url_invalid")
    _require(value.port is None or 1 <= value.port <= 65535, "url_invalid")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        _require(
            len(hostname) <= 253
            and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in hostname.split(".")
            ),
            "url_host_invalid",
        )
    _require(
        raw == value.geturl()
        and re.fullmatch(r"[a-z0-9.:\[\]%_~-]+", value.netloc),
        "url_invalid",
    )
    _require(value.path == "" and value.port != 443, "origin_invalid")
    return value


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
    limits = DEFAULT_LIMITS.copy()
    limits.update(
        (name, value[name]) for name in LIMIT_BOUNDS if name in value
    )
    _require(limits["loopback_port"] != 18083, "private_port_reserved")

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
    normal = {name: value.get(name, DEFAULT_LIMITS[name]) for name in CEILINGS}
    _validate_quota_limits({**value, **tightened})
    _require(
        all(tightened[name] <= normal[name] for name in CEILINGS)
        and tightened != normal,
        "tightened_quotas_invalid",
    )


def _reject_retired_fields(value):
    # Use the known field names only. Unknown OIDC-prefixed input can itself
    # contain private data and receives a fixed prefix-level diagnostic.
    fields = sorted(RETIRED_FIELDS.intersection(value))
    if any(
        isinstance(key, str)
        and key.startswith("oidc_")
        and key not in RETIRED_FIELDS
        for key in value
    ):
        fields.append("oidc_*")
    if fields:
        error = PublicEntryError("public_entry_oidc_retired")
        error.remove_fields = tuple(fields)
        raise error
    if value.get("access_mode") in ("mixed", "login_required"):
        raise PublicEntryError("public_entry_access_mode_retired")


def _validate_access(value):
    _require(
        value.get("access_mode", "anonymous") == "anonymous",
        "access_mode_invalid",
    )
    enabled = value.get("antibot_enabled", False)
    _require(type(enabled) is bool, "antibot_invalid")
    _require("guest_session_secret_file" in value, "guest_secret_required")
    _require(enabled, "anonymous_antibot_required")
    _require("antibot_signing_key_file" in value, "antibot_secret_required")


def _read_secrets(value, parsed, *, repo_root, uid):
    fields = [
        field
        for field in (
            "edge_secret_file",
            "redis_password_file",
            "guest_session_secret_file",
            "antibot_signing_key_file",
        )
        if field in value
    ]
    for field in fields:
        parsed[field] = _path(value[field], repo_root)
        encoded = _read_private(parsed[field], uid=uid, maximum=4097)
        if encoded.endswith(b"\n"):
            encoded = encoded[:-1]
        _require(
            HEX.fullmatch(encoded.decode("ascii")) is not None,
            "secret_invalid",
        )
    _require(
        len({parsed[field] for field in fields}) == len(fields),
        "secret_paths_overlap",
    )


def _parse_network_subnets(value):
    subnets = value["network_subnets"]
    _require(
        type(subnets) is dict
        and set(subnets)
        in (
            {"website", "quota", "outbound"},
            {"website", "quota", "outbound", "antibot-gateway"},
        )
        and (
            "antibot-gateway" not in subnets
            or value.get("antibot_enabled", False)
        ),
        "network_subnets_invalid",
    )
    networks = []
    normalized = {}
    for name, raw in subnets.items():
        if type(raw) is not str:
            raise PublicEntryError("public_entry_network_subnets_invalid")
        network = ipaddress.ip_network(raw, strict=True)
        _require(
            isinstance(network, ipaddress.IPv4Network)
            and 24 <= network.prefixlen <= 28
            and any(network.subnet_of(private) for private in PRIVATE_IPV4),
            "network_subnets_invalid",
        )
        _require(
            all(not network.overlaps(previous) for previous in networks),
            "network_subnets_overlap",
        )
        networks.append(network)
        normalized[name] = str(network)
    return normalized


def _normalize_trusted_proxy_cidrs(cidrs, *, narrow=False):
    try:
        return normalize_trusted_proxies(cidrs, narrow=narrow)
    except ValueError as error:
        raise PublicEntryError(str(error)) from None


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


def _native_config(value, parsed, repo_root, uid, inspect_tls):
    if "native_gateway_subnet" not in value:
        _require("native_gateway_tls" not in value, "native_tls_unexpected")
        return
    _require(
        "native_gateway_tls" in value and value.get("antibot_enabled") is True,
        "native_tls_and_antibot_required",
    )
    parsed["native_gateway_subnet"] = str(
        native_gateway_network(value["native_gateway_subnet"])
    )
    directory = _path(
        value["native_gateway_tls"], repo_root, inspect=inspect_tls
    )
    if inspect_tls:
        for filename in tls.generation_files(*tls.NATIVE_PEERS):
            _read_private(directory / filename, uid=uid, maximum=16384)
    parsed["native_gateway_tls"] = directory


def _parse_edge_tls(value, parsed):
    native_subnet = parsed.get("native_gateway_subnet")
    _require(native_subnet is not None, "edge_tls_native_gateway_required")
    network = edge_tls_config.link_network(value["edge_tls_subnet"])
    peers = (native_subnet, *parsed.get("network_subnets", {}).values())
    _require(
        all(
            not network.overlaps(ipaddress.ip_network(peer)) for peer in peers
        ),
        "edge_tls_subnet_overlap",
    )
    _require(not parsed["trusted_proxy_cidrs"], "edge_tls_proxy_conflict")
    edge_tls_config.public_authority(parsed["public_origin"])
    return str(network)


def validate_public_entry_config(
    value, *, repo_root=None, uid=None, inspect_tls=True
):
    """Validate existing private inputs, including bounded secret-file formats.

    Read-only reports can defer native TLS files to the expiry inventory.
    """
    repo_root = ROOT if repo_root is None else Path(repo_root).resolve()
    uid = os.geteuid() if uid is None else uid
    try:
        _require(type(value) is dict, "fields")
        _reject_retired_fields(value)
        _require(
            value.keys() >= REQUIRED_FIELDS
            and not value.keys() - REQUIRED_FIELDS - OPTIONAL_FIELDS,
            "fields",
        )
        _require(
            type(value["schema_version"]) is int
            and value["schema_version"] == 1,
            "schema",
        )
        parsed = dict(value)
        parsed["state_root"] = _path(value["state_root"], repo_root)
        root_info = parsed["state_root"].lstat()
        _require(
            stat.S_ISDIR(root_info.st_mode)
            and root_info.st_uid == uid
            and stat.S_IMODE(root_info.st_mode) == 0o700,
            "state_root_unsafe",
        )
        _validate_access(value)
        _parse_abuse_settings(value, parsed)
        validate_public_origin(value["public_origin"])
        _native_config(value, parsed, repo_root, uid, inspect_tls)
        _read_secrets(value, parsed, repo_root=repo_root, uid=uid)
        _validate_quota_limits(value)
        _validate_quota_modes(value)
        parsed["trusted_proxy_cidrs"] = _normalize_trusted_proxy_cidrs(
            value.get("trusted_proxy_cidrs", []),
            narrow="edge_tls_subnet" not in value,
        )
        if "network_subnets" in value:
            parsed["network_subnets"] = _parse_network_subnets(value)
        if "edge_tls_subnet" in value:
            parsed["edge_tls_subnet"] = _parse_edge_tls(value, parsed)
        # The guest-only mode pins the edge's address in a known subnet, so
        # the gateway trusts that one address and knows its own networks.
        _require(
            "antibot-gateway" in parsed.get("network_subnets", {}),
            "network_subnets_required",
        )
        return PublicEntryConfig(**parsed)
    except PublicEntryError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, OverflowError):
        raise PublicEntryError("public_entry_configuration_invalid") from None


def load_public_entry_config(
    path, *, repo_root=None, uid=None, inspect_tls=True
):
    uid = os.geteuid() if uid is None else uid
    try:
        path = Path(path)
        _require(
            path.is_absolute()
            and all(not p.is_symlink() for p in (path, *path.parents)),
            "config_path_invalid",
        )
        raw = _read_private(path, uid=uid, maximum=MAX_CONFIG_BYTES)
        try:
            value = strict_json(raw)
        except ValueError as error:
            if error.args == ("duplicate JSON key",):
                raise PublicEntryError("public_entry_duplicate_key") from None
            raise
        return validate_public_entry_config(
            value, repo_root=repo_root, uid=uid, inspect_tls=inspect_tls
        )
    except PublicEntryError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, OverflowError):
        raise PublicEntryError("public_entry_configuration_invalid") from None
