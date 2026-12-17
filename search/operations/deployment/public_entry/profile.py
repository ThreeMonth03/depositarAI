"""
Prepare an isolated public edge; never activate it or change the private trial.

APISIX owns synchronous Redis admission counters. The rewrite adapter passes
the challenge-bound guest identity and the search-session bearer to the BFF.
Credentials are file references, never rendered configuration values.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from math import gcd
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from search.operations.config import native_gateway_network
from search.operations.deployment import composition, edge_tls_config, tls
from search.operations.deployment.session_store import (
    REDIS_IMAGE as REDIS_IMAGE,
)
from search.operations.shared import (
    namespace,
    network_pool,
    private_io,
    redis_retention,
)
from search.operations.shared.container_logging import logging_config
from search.serialization import strict_json
from search.web.origin import NATIVE_PUBLIC_VERSION

from . import modes
from .antibot import INGRESS, NETWORK, pinned_edge, render_antibot
from .identity import identity_lua, render_identity
from .quota import (
    CEILINGS,
    lua_source,
    render_counter,
    render_quota_selection,
    render_refund,
)
from .redis_disk import START_COMMAND, START_GUARD

APISIX_IMAGE = (
    "apache/apisix:3.21.0-debian@sha256:"
    "1741a8e1186e5c39ea10e6b4fb3e682534d1705efb8328195de5b41ad0657380"
)
PROJECT = "depositar-ai-public-entry"
MAX_CONFIG_BYTES = 16384
HEX = re.compile(r"[0-9a-f]{64}\Z")
PRIVATE_IPV4 = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
ROOT = Path(__file__).resolve().parents[4]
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
DEFAULT_LIMITS = {
    "loopback_port": 18084,
    "quota_per_guest": 20,
    "quota_per_network": 60,
    "quota_global": 300,
    "quota_window_seconds": 3600,
    "session_limit": 10,
    "session_per_network": 40,
    "session_global": 1000,
    "session_window_seconds": 3600,
}


# One source network may use at most this fraction of a site-wide budget,
# so a few networks cannot exhaust it for everyone else.
NETWORK_SHARE = 4
# Request rate per source network on the anonymous API routes. A network is
# a whole /24 or /48 site, so it gets more room than one address does.
NETWORK_RATE = {"rate": 10, "burst": 40}


# The guest-only mode counts visitors by the address its proxies report, so
# it trusts only named proxies on loopback or a private network, each within
# one site-sized prefix.
PROXY_RANGES = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::1/128",
        "fc00::/7",
    )
)
PROXY_PREFIX_MINIMUM = {4: 16, 6: 48}


class PublicEntryError(ValueError):
    """Closed diagnostics: never interpolate secret or operator input bytes."""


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

    def publishing_subnet(self) -> ipaddress.IPv4Network:
        """Reserve the deterministic publishing subnet for a new profile."""
        peers = (
            *self.network_subnets.values(),
            self.native_gateway_subnet,
            self.edge_tls_subnet,
        )
        try:
            return network_pool.publishing_subnet(
                self.network_subnets[NETWORK],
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
    _require(
        value.scheme == "https"
        and value.hostname
        and value.username is None
        and value.password is None
        and not value.query
        and not value.fragment
        and "\\" not in raw,
        "url_invalid",
    )
    _require(value.port is None or 1 <= value.port <= 65535, "url_invalid")
    try:
        ipaddress.ip_address(value.hostname)
    except ValueError:
        _require(
            len(value.hostname) <= 253
            and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in value.hostname.split(".")
            ),
            "url_host_invalid",
        )
    # IPv6 scope IDs also become literal text in the proxy configuration.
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
    """Check every configured secret file's format; return their fields."""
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
    """Return canonical private Docker subnets for the entry's networks."""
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
        _require(type(raw) is str, "network_subnets_invalid")
        network = ipaddress.ip_network(raw, strict=True)
        _require(
            network.version == 4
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
    """Return unique canonical proxy CIDRs in the original input order.

    :param narrow: require at least one proxy, each on loopback or a private
        network within PROXY_PREFIX_MINIMUM.
    """
    _require(type(cidrs) is list and len(cidrs) <= 16, "trusted_proxy_invalid")
    _require(not narrow or cidrs, "trusted_proxy_required")
    normalized = []
    for cidr in cidrs:
        _require(type(cidr) is str, "trusted_proxy_invalid")
        try:
            network = ipaddress.ip_network(cidr, strict=True)
        except ValueError:
            network = None
        _require(network is not None, "trusted_proxy_invalid")
        _require(
            network.prefixlen > 0 and not network.is_multicast,
            "trusted_proxy_invalid",
        )
        _require(
            not narrow
            or network.prefixlen >= PROXY_PREFIX_MINIMUM[network.version]
            and any(
                network.version == private.version
                and network.subnet_of(private)
                for private in PROXY_RANGES
            ),
            "trusted_proxy_invalid",
        )
        normalized.append(str(network))
    _require(len(set(normalized)) == len(normalized), "trusted_proxy_invalid")
    return tuple(normalized)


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
        _require(type(entry) is str and "%" not in entry, "abuse_allowlist")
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
            REQUIRED_FIELDS <= value.keys()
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


def _json(value):
    return (
        json.dumps(
            value, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    )


def _sanitize(
    config, *, api=False, mutating=False, cookie_auth=False, turn=False
):
    """Validate boundary inputs and stash the search-session bearer."""
    authority = urlsplit(config.public_origin).netloc
    return (
        """return function(conf, ctx)
 local core = require('apisix.core')
 local h, err = ngx.req.get_headers(64)
 if err then return 400, {error={code='invalid_request'}} end
 for _, name in ipairs({'host','origin','authorization',"""
        """'content-length','content-type'}) do
  if type(h[name]) == 'table' then return 400, """
        """{error={code='invalid_request'}} end
 end
 if type(h.host) ~= 'string' or string.lower(h.host) ~= %s then
  return 421, {error={code='host_denied'}}
 end
 %s
 %s
 if h.cookie ~= nil and type(h.cookie) ~= 'string' then
  return 400, {error={code='invalid_request'}}
 end
 ctx.depositar_authorization = h.authorization
 -- Only the challenge edge sets this; the identity adapter alone reads it.
 ctx.depositar_challenge = h['x-depositar-challenge']
 for name in pairs(h) do
  if string.sub(name, 1, 12) == 'x-depositar-' then
   core.request.set_header(ctx, name, nil)
  end
 end
 for _, name in ipairs({'Authorization','X-ID-Token','X-Raw-ID-Token',"""
        """'X-Userinfo','X-Access-Token',
  'X-Refresh-Token','Forwarded','X-Forwarded-Host','X-Forwarded-Proto',
  'X-Forwarded-Port','X-Forwarded-For','X-Real-IP'}) do
  core.request.set_header(ctx, name, nil)
 end
 core.request.set_header(ctx, 'X-Forwarded-Proto', 'https')
 core.request.set_header(ctx, 'X-Forwarded-Host', %s)
 core.request.set_header(ctx, 'X-Forwarded-Port', %s)
 %s%s%s
end"""
    ) % (
        json.dumps(authority),
        "if ngx.var.args then return 400, {error={code='invalid_request'}} end"
        if api
        else "",
        (
            "if h.origin ~= "
            + json.dumps(config.public_origin)
            + " then return 403, {error={code='origin_denied'}} end"
        )
        if mutating
        else (
            "if h.origin and h.origin ~= "
            + json.dumps(config.public_origin)
            + " then return 403, {error={code='origin_denied'}} end"
        )
        if api
        else "",
        json.dumps(authority),
        json.dumps(str(urlsplit(config.public_origin).port or 443)),
        "" if cookie_auth else "core.request.set_header(ctx, 'Cookie', nil)",
        (
            "\n core.request.set_header(ctx, 'X-Depositar-Edge-Key', "
            "os.getenv('DEPOSITAR_EDGE_KEY'))"
            if config.native_gateway_subnet and not cookie_auth
            else ""
        ),
        (
            "\n ctx.depositar_observe_turn = true"
            "\n core.request.set_header(ctx, 'X-Depositar-Observe-Turn', '1')"
            if turn
            else ""
        ),
    )


APISIX_START = """#!/bin/sh
set -eu
umask 077
DEPOSITAR_EDGE_KEY=$(cat /run/secrets/edge-key)
DEPOSITAR_REDIS_PASSWORD=$(cat /run/secrets/redis-password)
for secret in "$DEPOSITAR_EDGE_KEY" "$DEPOSITAR_REDIS_PASSWORD"; do
 case "$secret" in *[!0-9a-f]*|'') exit 1;; esac
 test "${#secret}" -eq 64
done
DEPOSITAR_GUEST_SESSION_SECRET=$(cat /run/secrets/guest-session-secret)
case "$DEPOSITAR_GUEST_SESSION_SECRET" in *[!0-9a-f]*|'') exit 1;; esac
test "${#DEPOSITAR_GUEST_SESSION_SECRET}" -eq 64
export DEPOSITAR_EDGE_KEY DEPOSITAR_REDIS_PASSWORD
export DEPOSITAR_GUEST_SESSION_SECRET
"""
APISIX_START_EXEC = (
    """export APISIX_STAND_ALONE=true
cp /usr/local/openresty/nginx/conf/mime.types /usr/local/apisix/conf/"""
    """mime.types
exec /docker-entrypoint.sh docker-start
"""
)


def _apisix_start(config):
    generation = ""
    if config.native_gateway_subnet:
        generation = (
            'digest=$(printf "%s" "$DEPOSITAR_EDGE_KEY" | sha256sum)\n'
            'export DEPOSITAR_EDGE_KEY_SHA256="${digest%% *}"\n'
        )
    return APISIX_START + generation + APISIX_START_EXEC


REDIS_START = (
    """#!/bin/sh
set -eu
umask 077
password=$(cat /run/secrets/redis-password)
case "$password" in *[!0-9a-f]*|'') exit 1;; esac
test "${#password}" -eq 64
digest=$(printf '%s' "$password" | sha256sum)
digest=${digest%% *}
printf 'user default off\\nuser gateway on #%s ~plugin-limit-count:"""
    """v1:/routes/turn:* ~plugin-limit-count:v1:/routes/session-create:* """
    """-@all +auth +ping +eval +evalsha +pttl +set +incrby\\n' "$digest" > /"""
    """tmp/users.acl
unset password digest
"""
    + START_GUARD
    + START_COMMAND
    + redis_retention.START_REWRITE
    + "exec redis-server /etc/redis/redis.conf\n"
)

REDIS_CONFIG = """bind 0.0.0.0
port 6379
protected-mode yes
aclfile /tmp/users.acl
dir /data
appendonly yes
appendfsync always
no-appendfsync-on-rewrite no
save ""
maxmemory 64mb
maxmemory-policy noeviction
maxclients 128
timeout 30
tcp-keepalive 30
loglevel warning
logfile ""
"""


def _mount(source, target, *, read_only=True):
    return {
        "type": "bind",
        "source": str(source),
        "target": target,
        "read_only": read_only,
        "bind": {"create_host_path": False},
    }


def _website_upstream(config):
    if config.native_gateway_subnet is not None:
        network = native_gateway_network(config.native_gateway_subnet)
        return f"{network[2]}:{composition.NATIVE_PUBLIC_TARGET}"
    return "public-frontend:8080"


def _render_apisix_routes(config):
    """Render the ordered routes from an already validated profile."""
    origin_host = urlsplit(config.public_origin).hostname
    upstream = {
        "type": "roundrobin",
        "nodes": {_website_upstream(config): 1},
        "pass_host": "rewrite",
        "upstream_host": urlsplit(config.public_origin).netloc,
        "timeout": {"connect": 3, "send": 5, "read": 130},
        # Retire idle connections before the frontend's 5s keepalive timeout.
        "keepalive_pool": {"idle_timeout": 4},
        "scheme": "https" if config.native_gateway_subnet else "http",
    }
    routes = []

    def route(
        identifier,
        uri,
        methods,
        *,
        api=False,
        authenticated=False,
        session=False,
        turn=False,
        versioned_assets=False,
    ):
        plugins = {
            "serverless-pre-function": {
                "phase": "rewrite",
                "functions": [
                    _sanitize(
                        config,
                        api=api,
                        mutating=api and methods != ["GET"],
                        cookie_auth=authenticated,
                        turn=turn,
                    )
                ],
            },
            "limit-req": {
                "rate": 3,
                "burst": 12,
                "key": "remote_addr",
                # Every address of an IPv6 /48 is one place to the quota, so
                # the guest-only API limits that place, not each address.
                **(
                    {**NETWORK_RATE, "key": "http_x_depositar_client_network"}
                    if authenticated
                    else {}
                ),
                "nodelay": True,
                "allow_degradation": False,
                "rejected_code": 429,
                "_meta": {
                    "error_response": {"error": {"code": "rate_limited"}}
                },
            },
            "response-rewrite": {
                "headers": {
                    "set": {
                        **(
                            {}
                            if versioned_assets
                            else {"Cache-Control": "no-store"}
                        ),
                        "Referrer-Policy": "no-referrer",
                        "X-Content-Type-Options": "nosniff",
                        "X-Frame-Options": "DENY",
                    }
                }
            },
        }
        if authenticated:
            identity = [render_identity(config)]
            if config.tightened_quotas:
                identity.append(
                    render_quota_selection(config, session=session, turn=turn)
                )
            plugins["serverless-post-function"] = {
                "phase": "rewrite",
                "functions": identity,
            }
        if turn or session:
            plugins["limit-count"] = render_counter(config, session=session)
        if turn or session:
            plugins["depositar-quota-response"] = {"translate": turn}
        if turn or session:
            plugins["depositar-quota-refund"] = render_refund(
                config, session=session
            )
        routes.append(
            {
                "id": identifier,
                "uri": uri,
                "methods": methods,
                "host": origin_host,
                "plugins": plugins,
                "upstream": upstream,
            }
        )

    route("public-home", "/", ["GET", "HEAD"])
    route("public-help", "/help", ["GET", "HEAD"])
    route("public-privacy", "/privacy", ["GET", "HEAD"])
    route("public-trace-policy", "/trace-policy.json", ["GET"], api=True)
    route("public-assets", "/assets/*", ["GET", "HEAD"], versioned_assets=True)
    route("public-favicon", "/favicon.ico", ["GET", "HEAD"])
    route("public-robots", "/robots.txt", ["GET", "HEAD"])
    route("public-security", "/.well-known/security.txt", ["GET", "HEAD"])
    route("public-social-preview", "/social-preview.png", ["GET", "HEAD"])
    route("public-health", "/healthz", ["GET"])
    route("access", "/api/access", ["GET"], api=True, authenticated=True)
    route(
        "session-create",
        "/api/session",
        ["POST"],
        api=True,
        authenticated=True,
        session=True,
    )
    route(
        "session-status", "/api/session", ["GET"], api=True, authenticated=True
    )
    route(
        "session-withdraw",
        "/api/session",
        ["PATCH"],
        api=True,
        authenticated=True,
    )
    route(
        "session-delete",
        "/api/session",
        ["DELETE"],
        api=True,
        authenticated=True,
    )
    route(
        "turn", "/api/turn", ["POST"], api=True, authenticated=True, turn=True
    )
    # The website allows one overview per committed turn, so the turn quota
    # also bounds overviews.
    route("overview", "/api/overview", ["POST"], api=True, authenticated=True)
    route(
        "interactions",
        "/api/interactions",
        ["POST"],
        api=True,
        authenticated=True,
    )
    # Preserve the gateway response for unknown API and infrastructure URLs.
    # Browser navigations can only be forwarded to the fixed 404 handler.
    route("public-not-found", "/*", ["GET", "HEAD"])
    fallback = routes[-1]
    fallback["priority"] = -1
    fallback["vars"] = [
        ["http_accept", "~~", "text/html"],
        ["uri", "~~", r"^/(?!(?:api|v1)(?:/|$)|[._])"],
    ]
    fallback["plugins"]["proxy-rewrite"] = {"uri": "/404"}
    return routes


def _entry_plan(config):
    plan = {
        "schema_version": 1,
        "status": "public_entry_prepared_requires_web_binding",
        "public_origin": config.public_origin,
        "runtime_verified": False,
        "upstream": _website_upstream(config),
        "external_https_proxy_required": True,
        "quota_counts": "admitted_requests_except_proven_busy",
        "anonymous_ai": True,
        "access_mode": config.access_mode,
        "antibot_enabled": config.antibot_enabled,
    }
    if config.native_gateway_subnet is not None:
        plan.update(
            status="public_entry_prepared",
            native_gateway={
                "version": NATIVE_PUBLIC_VERSION,
                "subnet": config.native_gateway_subnet,
            },
        )
    if config.tightened_quotas:
        plan["quota_modes"] = {
            "normal": {name: getattr(config, name) for name in CEILINGS},
            "tightened": config.tightened_quotas,
        }
    return plan


APISIX_TLS_PORT = 9443
APISIX_GENERATION_REQUEST = (
    "set -e; exec 3<>/dev/tcp/127.0.0.1/9081; "
    "printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3; cat <&3"
)

APISIX_AUDIT_HTTP = r"""
lua_shared_dict depositar_audit_keys 32k;
lua_shared_dict depositar_audit_samples 1m;
lua_shared_dict depositar_audit_budget 32k;
lua_shared_dict depositar_defense_counts 32k;
map $depositar_audit_sample $audit_keep {
    0 0;
    default 1;
}
map $depositar_audit_id $audit_id {
    default $depositar_audit_id;
    "" $request_id;
}
map "$depositar_audit_event:$status" $audit_event {
    default $depositar_audit_event;
    ~^:4 deny;
    ~^:5 unavailable;
    ~^: request;
}
map $uri $audit_route {
    default other;
    /api/turn turn;
    /api/overview overview;
    /api/session session;
    /api/access session;
    /healthz health;
    ~^/(?:$|assets/|favicon\.ico$|robots\.txt$) static;
}
map $upstream_status $audit_tls_rejection {
    "" 1;
    default 0;
}
map $status $audit_status {
    default null;
    ~^[1-9][0-9][0-9]$ $status;
}
map $request_time $audit_duration_ms {
    default 0;
    ~^([1-9][0-9]*)\.([0-9]+)$ $1$2;
    ~^0\.0*([1-9][0-9]*)$ $1;
}
map "$audit_id:$upstream_http_x_request_id" $audit_upstream_id {
    default "";
    "~^([0-9a-f]{32}):\1$" "";
    "~^[0-9a-f]{32}:([0-9a-f]{32})$" $1;
}
log_format depositar_abuse escape=json
    '{"event":"$audit_event","request_id":"$audit_id",'
    '"route":"$audit_route","source":"$depositar_audit_source",'
    '"status":$audit_status,"duration_ms":$audit_duration_ms,'
    '"upstream_request_id":"$audit_upstream_id",'
    '"sample_count":"$depositar_audit_sample"}';
"""
APISIX_AUDIT_SERVER = """
set $depositar_audit_id "";
set $depositar_audit_event "";
set $depositar_audit_source "";
set $depositar_audit_sample "";
access_log /dev/stdout depositar_abuse if=$audit_keep;
"""


def _native_apisix_tls(config, apisix):
    mount = tls.MOUNT_ROOT
    serial = tls.certificate_serial(
        config.native_gateway_tls / "public-edge.pem"
    )
    nginx = apisix["nginx_config"]
    apisix["apisix"]["node_listen"] = [{"ip": "127.0.0.1", "port": 9080}]
    nginx["envs"].append("DEPOSITAR_EDGE_KEY_SHA256")
    nginx["http"]["real_ip_from"].append("127.0.0.1")
    _, edge_peer = pinned_edge(config.network_subnets[NETWORK])
    # Keep TLS termination in a separate nginx server. The APISIX access
    # phase expects HTTPS requests to have matched an APISIX SSL object.
    nginx["http_configuration_snippet"] += f"""
geo $realip_remote_addr $audit_native_edge {{
    default 0;
    {edge_peer}/32 1;
}}
server {{
    listen 127.0.0.1:9081;
    location = / {{
        content_by_lua_block {{
            ngx.say(os.getenv("DEPOSITAR_EDGE_KEY_SHA256"))
        }}
    }}
}}
server {{
    listen {APISIX_TLS_PORT} ssl;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_certificate {mount}/public-entry.pem;
    ssl_certificate_key {mount}/public-entry.key;
    ssl_client_certificate {mount}/ca.pem;
    ssl_verify_client on;
    set $depositar_audit_sample "";
    access_log /dev/stdout depositar_abuse if=$audit_tls_rejection;
    if ($audit_native_edge = 0) {{ return 403; }}
    if ($ssl_client_serial != {serial}) {{ return 403; }}
    location / {{
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_connect_timeout 3s;
        proxy_send_timeout 5s;
        proxy_read_timeout 130s;
        proxy_buffering off;
        proxy_pass http://127.0.0.1:9080;
    }}
}}
"""
    nginx["http_server_location_configuration_snippet"] = f"""
proxy_ssl_certificate {mount}/public-entry.pem;
proxy_ssl_certificate_key {mount}/public-entry.key;
proxy_ssl_trusted_certificate {mount}/ca.pem;
proxy_ssl_name native-gateway;
proxy_ssl_server_name on;
proxy_ssl_verify on;
"""


def _attach_native_gateway(config, compose, apisix):
    if config.native_gateway_subnet is None:
        return
    network = native_gateway_network(config.native_gateway_subnet)
    compose["networks"]["native-gateway"] = {
        "external": True,
        "name": composition.GATEWAY_INGRESS,
    }
    entry = compose["services"]["public-entry"]
    entry["networks"] = {
        **dict.fromkeys(entry["networks"], {}),
        "native-gateway": {"ipv4_address": str(network[3])},
    }
    entry["labels"] = {
        composition.NATIVE_PUBLIC_LABEL: composition.NATIVE_ENTRY_VERSION,
        composition.NATIVE_PUBLIC_ORIGIN_LABEL: config.public_origin,
    }
    entry["volumes"].extend(
        _mount(config.native_gateway_tls / name, f"{tls.MOUNT_ROOT}/{name}")
        for name in tls.generation_files("public-entry")
    )
    _native_apisix_tls(config, apisix)


def _apisix_healthcheck(config):
    # The edge's own readiness is local. Once APISIX starts, this probe
    # follows both authenticated hops and waits for the routed BFF.
    address = (
        "public-edge/8080"
        if config.native_gateway_subnet
        else "127.0.0.1/9080"
    )
    authority = urlsplit(config.public_origin).netloc
    return {
        "test": [
            "CMD",
            "/bin/bash",
            "-c",
            f"exec 3<>/dev/tcp/{address}; printf "
            f"'GET /healthz HTTP/1.1\\r\\nHost: {authority}"
            "\\r\\nConnection: close\\r\\n\\r\\n' >&3;"
            " IFS=' ' read -r protocol status message "
            '<&3; test "$$status" = 200',
        ],
        "interval": "5s",
        "timeout": "3s",
        "retries": 12,
    }


def _attach_origin_link(config, compose):
    if config.edge_tls_subnet is None:
        return
    name = "edge-tls"
    network = edge_tls_config.link_network(config.edge_tls_subnet)
    compose["networks"][name] = {
        "external": True,
        "name": edge_tls_config.LINK,
    }
    entry = compose["services"]["public-edge"]
    if isinstance(entry["networks"], list):
        entry["networks"] = {peer: {} for peer in entry["networks"]}
    entry["networks"][name] = {"ipv4_address": str(network[3])}


def render_public_entry(config, *, uid=None, gid=None, sealed_ingress=None):
    """Return deployment assets without creating files or touching Docker.

    A standalone entry still needs its authenticated website image pair.
    Supply sealed_ingress when checking a previously prepared profile.
    """
    uid = os.geteuid() if uid is None else uid
    gid = os.getegid() if gid is None else gid
    _require(isinstance(config, PublicEntryConfig), "config_invalid")
    _require(
        all(type(v) is int and 1 <= v <= 2**31 - 1 for v in (uid, gid)),
        "operator_invalid",
    )
    config = validate_public_entry_config(config.to_dict(), uid=uid)
    root = config.state_root / "public-entry"
    startup = (
        "/etc/depositar" if config.native_gateway_subnet else "/run/entry"
    )
    routes = _render_apisix_routes(config)
    _, edge_peer = pinned_edge(config.network_subnets[NETWORK])
    apisix_config = {
        "apisix": {
            "node_listen": 9080,
            "enable_admin": False,
            "enable_control": False,
            "enable_server_tokens": False,
            "ssl": {"enable": False},
        },
        "deployment": {
            "role": "data_plane",
            "role_data_plane": {"config_provider": "yaml"},
        },
        "plugins": [
            "depositar-abuse",
            "serverless-pre-function",
            "serverless-post-function",
            "limit-count",
            "depositar-quota-response",
            "depositar-quota-refund",
            "limit-req",
            "proxy-rewrite",
            "response-rewrite",
        ],
        "nginx_config": {
            "worker_processes": 1,
            "error_log": "/dev/null",
            "error_log_level": "crit",
            ("http_configuration_snippet"): (
                "client_header_buffer_size 1k;\n"
                "large_client_header_buffers 2 8k;\n"
                "reset_timedout_connection on;\n"
                "client_body_temp_path /tmp/client_body;\n"
                "proxy_temp_path /tmp/proxy;\n"
                "fastcgi_temp_path /tmp/fastcgi;\n"
                "uwsgi_temp_path /tmp/uwsgi;\n"
                "scgi_temp_path /tmp/scgi;" + APISIX_AUDIT_HTTP
            ),
            "http_server_configuration_snippet": APISIX_AUDIT_SERVER,
            "envs": [
                "DEPOSITAR_EDGE_KEY",
                "DEPOSITAR_REDIS_PASSWORD",
                "DEPOSITAR_GUEST_SESSION_SECRET",
            ],
            "http": {
                "enable_access_log": False,
                "client_max_body_size": "4k",
                "client_header_timeout": "5s",
                "client_body_timeout": "5s",
                "keepalive_timeout": "5s",
                "send_timeout": "5s",
                "real_ip_header": "X-Real-IP",
                "real_ip_recursive": "off",
                "real_ip_from": list(config.trusted_proxy_cidrs),
            },
        },
    }
    routes_config = {
        "routes": routes,
        "global_rules": [
            {
                "id": "depositar-abuse",
                "plugins": {
                    "depositar-abuse": {
                        "peer": (
                            "127.0.0.1"
                            if config.native_gateway_subnet
                            else edge_peer
                        ),
                    },
                },
            },
        ],
    }
    assets = {
        "config.yaml": _json(apisix_config),
        "apisix.yaml": _json(routes_config) + "#END\n",
        "redis.conf": REDIS_CONFIG,
        "apisix-start.sh": _apisix_start(config),
        "redis-start.sh": REDIS_START,
        "depositar_identity.lua": identity_lua(),
        "depositar-quota-response.lua": lua_source("quota_response.lua"),
        "depositar-quota-refund.lua": lua_source("quota_refund.lua"),
        "depositar-abuse.lua": (
            ROOT / "deploy/config/public-entry/abuse.lua"
        ).read_text(encoding="utf-8"),
    }
    runtime = {
        "user": f"{uid}:{gid}",
        "runtime": "runc",
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "restart": "unless-stopped",
        "logging": logging_config(),
    }
    compose = {
        "name": PROJECT,
        "services": {
            "public-entry": {
                **runtime,
                "image": APISIX_IMAGE,
                "entrypoint": ["/bin/sh", startup + "/apisix-start.sh"],
                "cpus": 1,
                "mem_limit": "512m",
                "pids_limit": 64,
                "ports": [
                    {
                        "target": 9080,
                        "published": str(config.loopback_port),
                        "host_ip": "127.0.0.1",
                        "protocol": "tcp",
                    }
                ],
                "networks": ["website", "quota", "outbound"],
                "depends_on": {
                    "quota-redis": {"condition": "service_healthy"}
                },
                "healthcheck": _apisix_healthcheck(config),
                "tmpfs": [
                    f"/tmp:rw,noexec,nosuid,size=16m,uid={uid},gid={gid}",
                    f"/usr/local/apisix/conf:rw,noexec,nosuid,size=16m,uid={uid},gid={gid}",
                    f"/usr/local/apisix/logs:rw,noexec,nosuid,size=16m,uid={uid},gid={gid}",
                ],
                "volumes": [
                    _mount(
                        root / "config.yaml",
                        "/usr/local/apisix/conf/config.yaml",
                    ),
                    _mount(
                        root / "apisix.yaml",
                        "/usr/local/apisix/conf/apisix.yaml",
                    ),
                    _mount(
                        root / "apisix-start.sh",
                        startup + "/apisix-start.sh",
                    ),
                    _mount(
                        root / "depositar_identity.lua",
                        (
                            "/usr/local/apisix/deps/share/lua/5.1/"
                            "depositar_identity.lua"
                        ),
                    ),
                    _mount(
                        root / "depositar-quota-response.lua",
                        (
                            "/usr/local/apisix/apisix/plugins/"
                            "depositar-quota-response.lua"
                        ),
                    ),
                    _mount(
                        root / "depositar-quota-refund.lua",
                        (
                            "/usr/local/apisix/apisix/plugins/"
                            "depositar-quota-refund.lua"
                        ),
                    ),
                    _mount(
                        root / "depositar-abuse.lua",
                        "/usr/local/apisix/apisix/plugins/depositar-abuse.lua",
                    ),
                    _mount(config.edge_secret_file, "/run/secrets/edge-key"),
                    _mount(
                        config.redis_password_file,
                        "/run/secrets/redis-password",
                    ),
                ],
            },
            "quota-redis": {
                **runtime,
                "image": REDIS_IMAGE,
                "entrypoint": ["/bin/sh", startup + "/redis-start.sh"],
                "cpus": 0.5,
                "mem_limit": "128m",
                "pids_limit": 32,
                "networks": ["quota"],
                "tmpfs": [
                    f"/tmp:rw,noexec,nosuid,size=4m,uid={uid},gid={gid}"
                ],
                "volumes": [
                    _mount(
                        root / "redis-start.sh",
                        startup + "/redis-start.sh",
                    ),
                    _mount(root / "redis.conf", "/etc/redis/redis.conf"),
                    _mount(
                        config.redis_password_file,
                        "/run/secrets/redis-password",
                    ),
                    _mount(root / "redis-data", "/data", read_only=False),
                ],
                "healthcheck": {
                    "test": [
                        "CMD-SHELL",
                        (
                            'REDISCLI_AUTH="$(cat /run/secrets/'
                            'redis-password)" redis-cli '
                            "--no-auth-warning --user gateway ping | "
                            "grep -qx PONG && " + redis_retention.REWRITE_READY
                        ),
                    ],
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 6,
                },
            },
        },
        "networks": {
            "website": {"internal": True},
            "quota": {"internal": True},
            "outbound": {"internal": False},
        },
        "x-depositar-plan": _entry_plan(config),
    }
    entry = compose["services"]["public-entry"]
    entry["volumes"].append(
        _mount(
            config.guest_session_secret_file,
            "/run/secrets/guest-session-secret",
        )
    )
    protection = render_antibot(config, uid=uid, gid=gid)
    if config.tightened_quotas:
        entry["volumes"].append(
            _mount(config.state_root / modes.STATE_DIRECTORY, modes.MOUNT)
        )
    assets.update(protection["assets"])
    compose["services"].update(protection["services"])
    compose["networks"].update(protection["networks"])
    state_directories = ["redis-data", *protection["state_directories"]]
    overrides = protection["apisix_overrides"]
    entry["ports"] = overrides["ports"]
    entry["networks"] += overrides["add_networks"]
    entry["depends_on"].update(overrides["depends_on"])
    apisix_config["nginx_config"]["http"]["real_ip_from"] = overrides[
        "real_ip_from"
    ]
    for name, subnet in config.network_subnets.items():
        compose["networks"][name]["ipam"] = {"config": [{"subnet": subnet}]}
    compose["networks"][INGRESS]["ipam"] = {
        "config": [
            {"subnet": sealed_ingress or str(config.publishing_subnet())}
        ]
    }
    dynamic, _ = pinned_edge(config.network_subnets["antibot-gateway"])
    # Other containers draw from the lower half; the edge keeps its fixed
    # address in the upper half.
    compose["networks"]["antibot-gateway"]["ipam"]["config"][0]["ip_range"] = (
        dynamic
    )
    _attach_native_gateway(config, compose, apisix_config)
    assets["config.yaml"] = _json(apisix_config)
    _attach_origin_link(config, compose)
    return {
        "state_directories": state_directories,
        "compose": compose,
        "apisix_config": apisix_config,
        "apisix_routes": routes_config,
        "redis_config": REDIS_CONFIG,
        "assets": assets,
        "status": compose["x-depositar-plan"]["status"],
    }


def write_public_entry(config, *, uid=None, gid=None):
    """Stage a new private edge directory; refuse any existing destination."""
    plan = render_public_entry(config, uid=uid, gid=gid)
    if config.tightened_quotas and not os.path.lexists(
        config.state_root / "public-entry"
    ):
        modes.initialize(config.state_root)
    fd = private_io.open_directory(config.state_root)
    output = None
    try:
        output = private_io.open_child_directory(
            fd, "public-entry", create=True
        )
        for name, content in plan["assets"].items():
            private_io.write_file(
                output, name, content.encode("utf-8"), max_bytes=256 * 1024
            )
        private_io.write_json(
            output, "compose.json", plan["compose"], max_bytes=256 * 1024
        )
        for name in plan["state_directories"]:
            data = private_io.open_child_directory(output, name, create=True)
            os.close(data)
        private_io.verify_directory(fd, config.state_root)
    finally:
        if output is not None:
            os.close(output)
        os.close(fd)
    return plan
