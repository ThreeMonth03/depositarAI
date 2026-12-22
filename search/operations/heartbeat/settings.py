"""Validate public heartbeat settings and private delivery URLs separately."""

from __future__ import annotations

import os
import re
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

from search.operations.shared import private_io
from search.serialization import strict_json

CHECKS = ("host", "office_vm")
HOST_CHECK_NAME = "depositar-host"
OFFICE_CHECK_NAME = "depositar-office-vm"
URL_LIMIT = 8192
_DEFAULT_HOSTS = ("hc-ping.com",)
_CHECK_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,62}[A-Za-z0-9])?")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PING_PATH = re.compile(r"/[A-Za-z0-9_~-][A-Za-z0-9._~/-]*")
_PING_ACTIONS = {"fail", "start", "log", "success"}
ERROR_CODES = frozenset(
    {
        "heartbeat_settings_invalid",
        "heartbeat_schedule_invalid",
        "heartbeat_urls_path_invalid",
        "heartbeat_hosts_invalid",
        "heartbeat_checker_invalid",
        "heartbeat_urls_missing",
        "heartbeat_urls_unsafe",
        "heartbeat_urls_invalid",
        "heartbeat_url_invalid",
        "heartbeat_url_host_denied",
        "heartbeat_office_origin_invalid",
        "refresh_config",
    }
)


class HeartbeatSettingsError(ValueError):
    """A fixed diagnostic for invalid settings or unavailable secrets."""


@dataclass(frozen=True)
class Schedule:
    name: str
    interval_seconds: int = 300
    timeout_seconds: int = 20


@dataclass(frozen=True)
class Heartbeat:
    enabled: bool
    urls_file: Path
    allowed_hosts: tuple[str, ...]
    host: Schedule
    office_vm: Schedule
    host_check: str
    refresh_check: bool = False
    refresh_status_file: Path | None = None

    def to_dict(self):
        result = {
            "enabled": self.enabled,
            "urls_file": str(self.urls_file),
            "allowed_hosts": list(self.allowed_hosts),
            "host": asdict(self.host),
            "office_vm": asdict(self.office_vm),
            "host_check": self.host_check,
        }
        if self.refresh_check:
            result["refresh_check"] = True
        if self.refresh_status_file is not None:
            result["refresh_status_file"] = str(self.refresh_status_file)
        return result


def _object(value, fields, code):
    if type(value) is not dict or value.keys() - fields:
        raise HeartbeatSettingsError(code)
    return value


def schedule(raw, default_name):
    code = "heartbeat_schedule_invalid"
    raw = _object(raw, {"name", "interval_seconds", "timeout_seconds"}, code)
    value = Schedule(**{"name": default_name, **raw})
    interval, timeout = value.interval_seconds, value.timeout_seconds
    if (
        type(interval) is not int
        or type(timeout) is not int
        or not 5 <= timeout < interval <= 86400
        or type(value.name) is not str
        or not _CHECK_NAME.fullmatch(value.name)
    ):
        raise HeartbeatSettingsError(code)
    return value


def _dns_name(value):
    return (
        type(value) is str
        and len(value) <= 253
        and "." in value
        and not value.rsplit(".", 1)[1].isdigit()
        and all(_LABEL.fullmatch(label) for label in value.split("."))
    )


def allowed_hosts(raw):
    if type(raw) is not list or not 1 <= len(raw) <= 16:
        raise HeartbeatSettingsError("heartbeat_hosts_invalid")
    if not all(_dns_name(name) for name in raw) or len(set(raw)) != len(raw):
        raise HeartbeatSettingsError("heartbeat_hosts_invalid")
    return tuple(raw)


def _path(raw, home, code):
    if type(raw) is not str or any(ord(char) < 32 for char in raw):
        raise HeartbeatSettingsError(code)
    path = home / raw[2:] if raw.startswith("~/") else Path(raw)
    if not path.is_absolute() or not path.name or ".." in path.parts:
        raise HeartbeatSettingsError(code)
    return path


def parse(raw, home):
    raw = _object(
        raw,
        {
            "enabled",
            "urls_file",
            "allowed_hosts",
            "host",
            "office_vm",
            "host_check",
            "refresh_check",
            "refresh_status_file",
        },
        "heartbeat_settings_invalid",
    )
    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        raise HeartbeatSettingsError("heartbeat_settings_invalid")
    checker = raw.get("host_check", "frontend")
    if checker not in ("frontend", "healthz"):
        raise HeartbeatSettingsError("heartbeat_checker_invalid")
    refresh_check = raw.get("refresh_check", False)
    if type(refresh_check) is not bool:
        raise HeartbeatSettingsError("refresh_config")
    status_path = raw.get("refresh_status_file")
    return Heartbeat(
        enabled,
        _path(
            raw.get("urls_file", "~/.config/depositarai/heartbeat-urls"),
            home,
            "heartbeat_urls_path_invalid",
        ),
        allowed_hosts(raw.get("allowed_hosts", list(_DEFAULT_HOSTS))),
        schedule(raw.get("host", {}), HOST_CHECK_NAME),
        schedule(raw.get("office_vm", {}), OFFICE_CHECK_NAME),
        checker,
        refresh_check,
        None
        if status_path is None
        else _path(status_path, home, "refresh_config"),
    )


def ping_url(raw, hosts):
    code = "heartbeat_url_invalid"
    if type(raw) is not str or not raw.isascii() or len(raw) > 2048:
        raise HeartbeatSettingsError(code)
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname
        authority = host if parsed.port is None else f"{host}:{parsed.port}"
    except ValueError:
        raise HeartbeatSettingsError(code) from None
    parts = parsed.path[1:].split("/")
    if (
        parsed.scheme != "https"
        or parsed.port == 0
        or not _PING_PATH.fullmatch(parsed.path)
        or raw != f"https://{authority}{parsed.path}"
        or any(part in {"", ".", ".."} for part in parts)
        or (len(parts) > 1 and parts[-1] in _PING_ACTIONS)
    ):
        raise HeartbeatSettingsError(code)
    if host not in hosts:
        raise HeartbeatSettingsError("heartbeat_url_host_denied")
    return f"https://{host}{parsed.path}" if parsed.port == 443 else raw


def office_origin(raw: object) -> str:
    code = "heartbeat_office_origin_invalid"
    if not isinstance(raw, str):
        raise HeartbeatSettingsError(code)
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except (ValueError, TypeError, AttributeError):
        raise HeartbeatSettingsError(code) from None
    host = parsed.hostname
    authority = host if port in (None, 443) else f"{host}:{port}"
    if not (_dns_name(host) and port != 0 and raw == f"https://{authority}"):
        raise HeartbeatSettingsError(code)
    return raw


def read_urls(path, hosts, names=CHECKS):
    """Read one owned 0600 file and return only validated delivery URLs."""
    try:
        parent = private_io.open_directory_path(path.parent)
        try:
            raw = private_io.read_file(
                parent, path.name, mode=0o600, max_bytes=URL_LIMIT
            )
        finally:
            os.close(parent)
    except FileNotFoundError:
        raise HeartbeatSettingsError("heartbeat_urls_missing") from None
    except (OSError, ValueError):
        raise HeartbeatSettingsError("heartbeat_urls_unsafe") from None
    return decode_urls(raw, hosts, names, optional_refresh=True)


def decode_urls(raw, hosts, names, *, marker=None, optional_refresh=False):
    try:
        value = strict_json(raw)
    except (ValueError, RecursionError):
        raise HeartbeatSettingsError("heartbeat_urls_invalid") from None
    if type(value) is not dict:
        raise HeartbeatSettingsError("heartbeat_urls_invalid")
    if marker and value.pop("managed_by", None) != marker:
        raise HeartbeatSettingsError("heartbeat_urls_invalid")
    refresh = value.pop("refresh", None) if optional_refresh else None
    if value.keys() != set(names):
        raise HeartbeatSettingsError("heartbeat_urls_invalid")
    urls = {name: ping_url(value[name], hosts) for name in names}
    if len(set(urls.values())) != len(names):
        raise HeartbeatSettingsError("heartbeat_urls_invalid")
    with suppress(HeartbeatSettingsError):
        url = ping_url(refresh, hosts)
        if url not in urls.values():
            urls["refresh"] = url
    return urls
