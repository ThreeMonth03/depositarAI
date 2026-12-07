"""
Prepare an isolated public edge; never activate it or change the private trial.

APISIX owns browser OIDC and synchronous Redis admission counters. The small
rewrite adapter transfers verified issuer/subject identity to the website while
preserving the website's independent search-session Authorization header.
Credentials are file references, never rendered configuration values.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

from search.operations.config import native_gateway_network
from search.operations.deployment import composition, edge_tls_config, tls
from search.operations.deployment.session_store import (
    REDIS_IMAGE as REDIS_IMAGE,
)
from search.operations.shared import private_io
from search.serialization import strict_json
from search.web.origin import NATIVE_PUBLIC_VERSION
from .identity import identity_lua, render_identity
from .quota import lua_source, render_counter, render_refund


APISIX_IMAGE = (
    "apache/apisix:3.19.0-debian@sha256:"
    "9a7e45dc943fbf10ec916d1232bae4cda9302ae28a4696cfb83c2da01d261141"
)
PROJECT = "depositar-ai-public-entry"
MAX_CONFIG_BYTES = 16384
HEX = re.compile(r"[0-9a-f]{64}\Z")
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
# Required by the login modes; the anonymous mode has no login at all.
OIDC_FIELDS = frozenset(
    {
        "oidc_issuer",
        "oidc_discovery",
        "oidc_client_id",
        "oidc_client_secret_file",
        "oidc_session_secret_file",
    }
)
OPTIONAL_FIELDS = frozenset(
    {
        "loopback_port",
        "quota_per_account",
        "quota_global",
        "quota_window_seconds",
        "session_limit",
        "session_per_network",
        "session_global",
        "session_window_seconds",
        "trusted_proxy_cidrs",
        "oidc_ca_file",
        "network_subnets",
        "native_gateway_subnet",
        "native_gateway_tls",
        "edge_tls_subnet",
        "access_mode",
        "quota_per_guest",
        "quota_per_network",
        "quota_guest_pool",
        "quota_user_pool",
        "quota_individual_window_seconds",
        "quota_network_window_seconds",
        "quota_pool_window_seconds",
        "quota_global_window_seconds",
        "guest_session_secret_file",
        "antibot_enabled",
        "antibot_signing_key_file",
    }
)
ACCESS_MODES = ("login_required", "mixed", "anonymous")
# Settings for rules a mode does not have are rejected, not ignored.
ANONYMOUS_ONLY_FIELDS = frozenset(
    {
        "quota_per_network",
        "quota_network_window_seconds",
        "session_per_network",
        "session_global",
    }
)
LOGIN_ONLY_FIELDS = OIDC_FIELDS | {
    "oidc_ca_file",
    "quota_per_account",
    "quota_guest_pool",
    "quota_user_pool",
    "quota_pool_window_seconds",
}
LIMIT_BOUNDS = {
    "loopback_port": (1024, 65535),
    "quota_per_account": (1, 10000),
    "quota_global": (1, 100000),
    "quota_per_guest": (1, 10000),
    "quota_per_network": (1, 100000),
    "quota_guest_pool": (1, 100000),
    "quota_user_pool": (1, 100000),
    "quota_window_seconds": (60, 604800),
    "quota_individual_window_seconds": (60, 604800),
    "quota_network_window_seconds": (60, 604800),
    "quota_pool_window_seconds": (60, 604800),
    "quota_global_window_seconds": (60, 604800),
    "session_limit": (1, 1000),
    "session_per_network": (1, 10000),
    "session_global": (1, 100000),
    "session_window_seconds": (60, 86400),
}
# The login modes keep their earlier defaults; the anonymous mode starts
# from short windows so an exhausted allowance recovers within the hour.
DEFAULT_LIMITS = {
    "loopback_port": 18084,
    "quota_per_account": 10,
    "quota_global": 100,
    "quota_per_guest": 3,
    "quota_guest_pool": 20,
    "quota_user_pool": 80,
    "quota_window_seconds": 86400,
}
# A new session costs one cheap challenge, so the guest-only mode bounds
# session creation per source network too, below a site-wide budget sized
# for the website's session capacity.
ANONYMOUS_LIMITS = {
    "quota_per_guest": 20,
    "quota_per_network": 60,
    "quota_global": 300,
    "quota_window_seconds": 3600,
    "session_per_network": 40,
    "session_global": 1000,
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
    oidc_issuer: str | None = None
    oidc_discovery: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret_file: Path | None = None
    oidc_session_secret_file: Path | None = None
    access_mode: str = "login_required"
    quota_per_guest: int = 3
    quota_per_network: int | None = None
    # None in the anonymous mode, which has no accounts or pools.
    quota_guest_pool: int | None = 20
    quota_user_pool: int | None = 80
    guest_session_secret_file: Path | None = None
    antibot_enabled: bool = False
    antibot_signing_key_file: Path | None = None
    loopback_port: int = 18084
    quota_per_account: int | None = 10
    quota_global: int = 100
    quota_window_seconds: int = 86400
    # Each turn rule may count in its own window; None uses
    # quota_window_seconds.
    quota_individual_window_seconds: int | None = None
    quota_network_window_seconds: int | None = None
    quota_pool_window_seconds: int | None = None
    quota_global_window_seconds: int | None = None
    session_limit: int = 10
    # Only the anonymous mode sets these; the login modes keep a site-wide
    # budget of quota.SESSION_GLOBAL creations.
    session_per_network: int | None = None
    session_global: int | None = None
    session_window_seconds: int = 3600
    trusted_proxy_cidrs: tuple[str, ...] = ()
    oidc_ca_file: Path | None = None
    network_subnets: dict[str, str] | None = None
    native_gateway_subnet: str | None = None
    native_gateway_tls: Path | None = None
    edge_tls_subnet: str | None = None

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
        # Unset optional fields stay absent, so earlier configurations keep
        # the same canonical form.
        return {
            key: value for key, value in result.items() if value is not None
        }


def _require(condition, code):
    if not condition:
        raise PublicEntryError("public_entry_" + code)


def _path(raw, repo_root):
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
        all(not item.is_symlink() for item in (path, *path.parents)),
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


def _url(raw, *, origin=False):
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
    _require(
        raw == value.geturl() and value.netloc == value.netloc.lower(),
        "url_invalid",
    )
    if origin:
        _require(value.path == "" and value.port != 443, "origin_invalid")
    return raw


def _fits(narrow, wide):
    """Tell whether a narrower limit can bind before the wider one.

    Each limit is ``(count, window_seconds)``. Within one narrow window the
    wider scope admits at most its count once per wider window that the
    narrow window spans, so equal windows reduce to comparing counts.
    """
    (count, window), (wide_count, wide_window) = narrow, wide
    return count <= wide_count * -(-window // wide_window)


def _validate_quota_limits(value, access_mode):
    """Validate admission limits, their windows and their nesting."""
    for name, (low, high) in LIMIT_BOUNDS.items():
        if name in value:
            _require(
                type(value[name]) is int and low <= value[name] <= high,
                "limits_invalid",
            )
    limits = {
        **DEFAULT_LIMITS,
        **(ANONYMOUS_LIMITS if access_mode == "anonymous" else {}),
    }
    limits.update(
        (name, value[name]) for name in LIMIT_BOUNDS if name in value
    )
    _require(limits["loopback_port"] != 18083, "private_port_reserved")

    def limit(count, rule):
        window = limits.get("quota_" + rule + "_window_seconds")
        return limits[count], window or limits["quota_window_seconds"]

    total = limit("quota_global", "global")
    if access_mode == "anonymous":
        guest = limit("quota_per_guest", "individual")
        network = limit("quota_per_network", "network")
        share = (network[0] * NETWORK_SHARE, network[1])
        _require(
            _fits(guest, network)
            and _fits(share, total)
            and _fits(guest, total),
            "network_limits_invalid",
        )
        sessions = [
            limits.get(name, PublicEntryConfig.session_limit)
            for name in ("session_limit", "session_per_network")
        ] + [limits["session_global"]]
        _require(
            sessions == sorted(sessions)
            and sessions[1] * NETWORK_SHARE <= sessions[2],
            "session_limits_invalid",
        )
        return
    account = limit("quota_per_account", "individual")
    _require(_fits(account, total), "limits_invalid")
    if access_mode == "mixed":
        guest = limit("quota_per_guest", "individual")
        pools = (
            limit("quota_guest_pool", "pool"),
            limit("quota_user_pool", "pool"),
        )
        _require(
            guest[0] < account[0]
            and _fits(guest, pools[0])
            and _fits(account, pools[1])
            and _fits((pools[0][0] + pools[1][0], pools[0][1]), total),
            "pool_limits_invalid",
        )


def _validate_access_mode(value):
    """Return the access mode after checking its login, guest and challenge
    requirements.
    """
    access_mode = value.get("access_mode", "login_required")
    _require(
        type(access_mode) is str and access_mode in ACCESS_MODES,
        "access_mode_invalid",
    )
    anonymous = access_mode == "anonymous"
    if anonymous:
        _require(
            not set(value) & (OIDC_FIELDS | {"oidc_ca_file"}), "anonymous_oidc"
        )
    _require(
        OIDC_FIELDS <= set(value) or anonymous,
        "fields",
    )
    _require(
        not set(value)
        & (LOGIN_ONLY_FIELDS if anonymous else ANONYMOUS_ONLY_FIELDS),
        "mode_fields",
    )
    _require(
        type(value.get("antibot_enabled", False)) is bool,
        "antibot_invalid",
    )
    _require(
        access_mode == "login_required"
        or "guest_session_secret_file" in value,
        "guest_secret_required",
    )
    # A guest identity is bound to a passed challenge, so a mode with only
    # guests cannot run without the challenge service.
    _require(
        not anonymous or value.get("antibot_enabled", False),
        "anonymous_antibot_required",
    )
    _require(
        not value.get("antibot_enabled", False)
        or "antibot_signing_key_file" in value,
        "antibot_secret_required",
    )
    return access_mode


def _read_secrets(value, parsed, *, repo_root, uid):
    """Check every configured secret file's format; return their fields."""
    fields = [
        field
        for field in (
            "oidc_client_secret_file",
            "oidc_session_secret_file",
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
        if field == "oidc_client_secret_file":
            _require(
                1 <= len(encoded) <= 4096
                and all(33 <= c <= 126 for c in encoded),
                "client_secret_invalid",
            )
        else:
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
    private_ranges = [
        ipaddress.ip_network(item)
        for item in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ]
    for name, raw in subnets.items():
        _require(type(raw) is str, "network_subnets_invalid")
        network = ipaddress.ip_network(raw, strict=True)
        _require(
            network.version == 4
            and 24 <= network.prefixlen <= 28
            and any(network.subnet_of(private) for private in private_ranges),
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


def _native_config(value, parsed, repo_root, uid):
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
    directory = _path(value["native_gateway_tls"], repo_root)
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


def validate_public_entry_config(value, *, repo_root=None, uid=None):
    """Validate existing private inputs, including bounded secret-file
    formats.
    """
    repo_root = ROOT if repo_root is None else Path(repo_root).resolve()
    uid = os.geteuid() if uid is None else uid
    try:
        _require(
            type(value) is dict
            and REQUIRED_FIELDS <= set(value)
            and not set(value)
            - REQUIRED_FIELDS
            - OIDC_FIELDS
            - OPTIONAL_FIELDS,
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
        access_mode = _validate_access_mode(value)
        parsed["public_origin"] = _url(value["public_origin"], origin=True)
        _native_config(value, parsed, repo_root, uid)
        if access_mode != "anonymous":
            for field in ("oidc_issuer", "oidc_discovery"):
                parsed[field] = _url(value[field])
            _require(
                type(value["oidc_client_id"]) is str
                and 1 <= len(value["oidc_client_id"]) <= 255
                and value["oidc_client_id"].isascii()
                and not any(
                    ord(c) < 33 or ord(c) > 126
                    for c in value["oidc_client_id"]
                ),
                "client_id_invalid",
            )
        _read_secrets(value, parsed, repo_root=repo_root, uid=uid)
        _validate_quota_limits(value, access_mode)
        if access_mode == "anonymous":
            # Account and pool limits do not exist without login.
            parsed.update(
                dict.fromkeys(LOGIN_ONLY_FIELDS & set(DEFAULT_LIMITS))
            )
            for name, default in ANONYMOUS_LIMITS.items():
                parsed.setdefault(name, default)
        parsed["trusted_proxy_cidrs"] = _normalize_trusted_proxy_cidrs(
            value.get("trusted_proxy_cidrs", []),
            narrow=access_mode == "anonymous"
            and "edge_tls_subnet" not in value,
        )
        if "network_subnets" in value:
            parsed["network_subnets"] = _parse_network_subnets(value)
        if "edge_tls_subnet" in value:
            parsed["edge_tls_subnet"] = _parse_edge_tls(value, parsed)
        # The guest-only mode pins the edge's address in a known subnet, so
        # the gateway trusts that one address and knows its own networks.
        _require(
            access_mode != "anonymous"
            or "antibot-gateway" in parsed.get("network_subnets", {}),
            "network_subnets_required",
        )
        if "oidc_ca_file" in value:
            parsed["oidc_ca_file"] = _path(value["oidc_ca_file"], repo_root)
            certificate = _read_private(
                parsed["oidc_ca_file"], uid=uid, maximum=256 * 1024
            )
            _require(
                b"-----BEGIN CERTIFICATE-----" in certificate
                and b"PRIVATE KEY" not in certificate,
                "ca_invalid",
            )
        return PublicEntryConfig(**parsed)
    except PublicEntryError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, OverflowError):
        raise PublicEntryError("public_entry_configuration_invalid") from None


def load_public_entry_config(path, *, repo_root=None, uid=None):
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
            value, repo_root=repo_root, uid=uid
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


def _sanitize(config, *, api=False, mutating=False, cookie_auth=False):
    """Runs before OIDC: reject bad boundary inputs and stash the BFF token."""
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
 ctx.depositar_had_login_cookie = false
 if type(h.cookie) == 'string' then
  for name in string.gmatch(h.cookie, '([^;= ]+)=') do
   if name == '__Host-depositar-login' then """
        """ctx.depositar_had_login_cookie = true end
  end
 elseif h.cookie ~= nil then return 400, """
        """{error={code='invalid_request'}} end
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
 %s%s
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
    )


def _oidc(config, *, login=False):
    return {
        "client_id": config.oidc_client_id,
        "client_secret": "$ENV://DEPOSITAR_OIDC_CLIENT_SECRET",
        "discovery": config.oidc_discovery,
        "redirect_uri": config.public_origin + "/auth/callback",
        "logout_path": "/auth/logout",
        "post_logout_redirect_uri": config.public_origin + "/",
        "scope": "openid",
        "bearer_only": False,
        "use_jwks": False,
        "ssl_verify": True,
        "timeout": 5,
        "use_pkce": True,
        "use_nonce": True,
        "accept_none_alg": False,
        "accept_unsupported_alg": False,
        "unauth_action": "auth"
        if login
        else "pass"
        if config.access_mode == "mixed"
        else "deny",
        "set_access_token_header": False,
        "set_id_token_header": True,
        "set_userinfo_header": False,
        "set_refresh_token_header": False,
        "set_raw_id_token_header": False,
        "session_contents": {
            "id_token": True,
            "access_token": True,
            "enc_id_token": True,
        },
        "session": {
            "secret": "$ENV://DEPOSITAR_OIDC_SESSION_SECRET",
            "cookie_name": "__Host-depositar-login",
            "cookie_path": "/",
            "cookie_secure": True,
            "cookie_http_only": True,
            "cookie_same_site": "Lax",
            "absolute_timeout": 86400,
            "idling_timeout": 1800,
            "rolling_timeout": 3600,
        },
        "claim_validator": {
            "issuer": {"valid_issuers": [config.oidc_issuer]},
            "audience": {"required": True, "match_with_client_id": True},
        },
        "claim_schema": {
            "type": "object",
            "required": ["id_token"],
            "properties": {
                "id_token": {
                    "type": "object",
                    "required": ["iss", "sub"],
                    "properties": {
                        "iss": {
                            "type": "string",
                            "enum": [config.oidc_issuer],
                        },
                        "sub": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 255,
                        },
                    },
                }
            },
        },
        "_meta": {
            "error_response": {"error": {"code": "authentication_required"}}
        },
    }


APISIX_START = """#!/bin/sh
set -eu
umask 077
DEPOSITAR_EDGE_KEY=$(cat /run/secrets/edge-key)
DEPOSITAR_REDIS_PASSWORD=$(cat /run/secrets/redis-password)
for secret in "$DEPOSITAR_EDGE_KEY" "$DEPOSITAR_REDIS_PASSWORD"; do
 case "$secret" in *[!0-9a-f]*|'') exit 1;; esac
 test "${#secret}" -eq 64
done
if test -f /run/secrets/guest-session-secret; then
 DEPOSITAR_GUEST_SESSION_SECRET=$(cat /run/secrets/guest-session-secret)
 case "$DEPOSITAR_GUEST_SESSION_SECRET" in *[!0-9a-f]*|'') exit 1;; esac
 test "${#DEPOSITAR_GUEST_SESSION_SECRET}" -eq 64
 export DEPOSITAR_GUEST_SESSION_SECRET
fi
export DEPOSITAR_EDGE_KEY DEPOSITAR_REDIS_PASSWORD
"""
# Only the login modes mount and require the OIDC credentials.
APISIX_START_OIDC = (
    "DEPOSITAR_OIDC_CLIENT_SECRET=$(cat /run/secrets/oidc-client-secret)\n"
    "DEPOSITAR_OIDC_SESSION_SECRET=$(cat /run/secrets/oidc-session-secret)\n"
    """case "$DEPOSITAR_OIDC_SESSION_SECRET" in *[!0-9a-f]*|'') exit 1;; esac
test "${#DEPOSITAR_OIDC_SESSION_SECRET}" -eq 64
test -n "$DEPOSITAR_OIDC_CLIENT_SECRET"
test "${#DEPOSITAR_OIDC_CLIENT_SECRET}" -le 4096
export DEPOSITAR_OIDC_CLIENT_SECRET DEPOSITAR_OIDC_SESSION_SECRET
"""
)
APISIX_START_EXEC = (
    """export APISIX_STAND_ALONE=true
cp /usr/local/openresty/nginx/conf/mime.types /usr/local/apisix/conf/"""
    """mime.types
exec /docker-entrypoint.sh docker-start
"""
)


def _apisix_start(config):
    login = APISIX_START_OIDC if config.access_mode != "anonymous" else ""
    generation = ""
    if config.native_gateway_subnet:
        generation = (
            'digest=$(printf "%s" "$DEPOSITAR_EDGE_KEY" | sha256sum)\n'
            'export DEPOSITAR_EDGE_KEY_SHA256="${digest%% *}"\n'
        )
    return APISIX_START + login + generation + APISIX_START_EXEC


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
exec redis-server /etc/redis/redis.conf
"""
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
        login=False,
        session=False,
        turn=False,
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
                    if authenticated and config.access_mode == "anonymous"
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
                        "Cache-Control": "no-store",
                        "Referrer-Policy": "no-referrer",
                        "X-Content-Type-Options": "nosniff",
                        "X-Frame-Options": "DENY",
                    }
                }
            },
        }
        if authenticated and config.access_mode != "anonymous":
            plugins["openid-connect"] = _oidc(config, login=login)
        if authenticated:
            plugins["serverless-post-function"] = {
                "phase": "rewrite",
                "functions": [render_identity(config, redirect=login)],
            }
        if turn or session:
            plugins["limit-count"] = render_counter(config, session=session)
        if turn or session:
            # Every counted route hides shared counts; only the turns of
            # guest modes rename a native quota failure.
            plugins["depositar-quota-response"] = {
                "translate": turn and config.access_mode != "login_required"
            }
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
    route("public-assets", "/assets/*", ["GET", "HEAD"])
    route("public-favicon", "/favicon.ico", ["GET", "HEAD"])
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
    if config.access_mode == "anonymous":
        # Nothing to log in to: /auth/* has no route and answers 404.
        return routes
    route("login", "/auth/login", ["GET"], authenticated=True, login=True)
    route(
        "callback", "/auth/callback", ["GET"], authenticated=True, login=True
    )
    route("logout", "/auth/logout", ["GET"], authenticated=True, login=True)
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
        "anonymous_ai": config.access_mode != "login_required",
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
    return plan


APISIX_TLS_PORT = 9443
APISIX_GENERATION_REQUEST = (
    "set -e; exec 3<>/dev/tcp/127.0.0.1/9081; "
    "printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3; cat <&3"
)


def _native_apisix_tls(config, apisix):
    mount = tls.MOUNT_ROOT
    serial = tls.certificate_serial(
        config.native_gateway_tls / "public-edge.pem"
    )
    nginx = apisix["nginx_config"]
    apisix["apisix"]["node_listen"] = [{"ip": "127.0.0.1", "port": 9080}]
    nginx["envs"].append("DEPOSITAR_EDGE_KEY_SHA256")
    nginx["http"]["real_ip_from"].append("127.0.0.1")
    # Keep TLS termination in a separate nginx server. The APISIX access
    # phase expects HTTPS requests to have matched an APISIX SSL object.
    nginx["http_configuration_snippet"] += f"""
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


def render_public_entry(config, *, uid=None, gid=None):
    """Return deployment assets without creating files or touching Docker.

    A standalone entry still needs its authenticated website image pair.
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
            "serverless-pre-function",
            "openid-connect",
            "serverless-post-function",
            "limit-count",
            "depositar-quota-response",
            "depositar-quota-refund",
            "limit-req",
            "response-rewrite",
        ],
        "nginx_config": {
            "worker_processes": 1,
            "error_log": "/dev/stderr",
            "error_log_level": "crit",
            ("http_configuration_snippet"): (
                "client_body_temp_path /tmp/client_body;\n"
                "proxy_temp_path /tmp/proxy;\n"
                "fastcgi_temp_path /tmp/fastcgi;\n"
                "uwsgi_temp_path /tmp/uwsgi;\n"
                "scgi_temp_path /tmp/scgi;"
            ),
            "envs": [
                "DEPOSITAR_OIDC_CLIENT_SECRET",
                "DEPOSITAR_OIDC_SESSION_SECRET",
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
                "real_ip_header": "X-Real-IP",
                "real_ip_recursive": "off",
                "real_ip_from": list(config.trusted_proxy_cidrs),
            },
        },
    }
    if config.oidc_ca_file is not None:
        apisix_config["apisix"]["ssl"]["ssl_trusted_certificate"] = (
            "/run/secrets/oidc-ca.pem"
        )
    if config.access_mode == "anonymous":
        # Without login, the OIDC plugin and its secrets are not loaded.
        apisix_config["plugins"].remove("openid-connect")
        for name in (
            "DEPOSITAR_OIDC_CLIENT_SECRET",
            "DEPOSITAR_OIDC_SESSION_SECRET",
        ):
            apisix_config["nginx_config"]["envs"].remove(name)
    routes_config = {"routes": routes}
    assets = {
        "config.yaml": _json(apisix_config),
        "apisix.yaml": _json(routes_config) + "#END\n",
        "redis.conf": REDIS_CONFIG,
        "apisix-start.sh": _apisix_start(config),
        "redis-start.sh": REDIS_START,
        "depositar_identity.lua": identity_lua(),
        "depositar-quota-response.lua": lua_source("quota_response.lua"),
        "depositar-quota-refund.lua": lua_source("quota_refund.lua"),
    }
    runtime = {
        "user": f"{uid}:{gid}",
        "runtime": "runc",
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "restart": "unless-stopped",
        "logging": {
            "driver": "json-file",
            "options": {"max-size": "5m", "max-file": "2"},
        },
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
                            "grep -qx PONG"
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
    # The anonymous mode has no OIDC files; the login-only mode no guest one.
    for source, target in (
        (config.oidc_client_secret_file, "oidc-client-secret"),
        (config.oidc_session_secret_file, "oidc-session-secret"),
        (config.guest_session_secret_file, "guest-session-secret"),
        (config.oidc_ca_file, "oidc-ca.pem"),
    ):
        if source is not None:
            compose["services"]["public-entry"]["volumes"].append(
                _mount(source, "/run/secrets/" + target)
            )
    state_directories = ["redis-data"]
    if config.antibot_enabled:
        from .antibot import render_antibot

        protection = render_antibot(config, uid=uid, gid=gid)
        assets.update(protection["assets"])
        compose["services"].update(protection["services"])
        compose["networks"].update(protection["networks"])
        state_directories.extend(protection["state_directories"])
        entry = compose["services"]["public-entry"]
        overrides = protection["apisix_overrides"]
        entry["ports"] = overrides["ports"]
        entry["networks"] += overrides["add_networks"]
        entry["depends_on"].update(overrides["depends_on"])
        apisix_config["nginx_config"]["http"]["real_ip_from"] = overrides[
            "real_ip_from"
        ]
    if config.network_subnets is not None:
        for name, subnet in config.network_subnets.items():
            compose["networks"][name]["ipam"] = {
                "config": [{"subnet": subnet}]
            }
        if config.access_mode == "anonymous":
            from .antibot import pinned_edge

            dynamic, _ = pinned_edge(config.network_subnets["antibot-gateway"])
            # Other containers draw from the lower half; the edge keeps its
            # fixed address in the upper half.
            compose["networks"]["antibot-gateway"]["ipam"]["config"][0][
                "ip_range"
            ] = dynamic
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
