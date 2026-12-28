"""Report machine in front certificate expiry and private key file metadata."""

from __future__ import annotations

import errno
import os
import re
import stat
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.operations.shared import openssl

_GENERATION = re.compile(r"generation-[0-9a-f]{32}")
# Inventory keys use vm for the front proxy even on a physical host.
_FILES = {
    # The proxy presents this certificate to browsers.
    "vm_server": "server.crt",
    # The proxy presents this certificate to the site listener.
    "vm_client": "client.crt",
    # The proxy trusts this CA to sign the listener certificate.
    "vm_origin_ca": "origin-ca.crt",
    # Browsers trust this CA to sign the proxy server certificate.
    "vm_office_ca": "office-ca.crt",
}
_KEY_FILES = {"vm_server": "server.key", "vm_client": "client.key"}
_KEY_SELECTION_CODES = {
    "tls_inventory_missing": "tls_key_inventory_missing",
    "tls_inventory_invalid": "tls_key_inventory_invalid",
    "tls_inventory_unreadable": "tls_key_unreadable",
}


def _certificate_directory(root: Path):
    """Read a flat proxy folder or its selected certificate generation."""
    directory = private_io.open_directory_path(root)
    try:
        try:
            name = os.readlink("current", dir_fd=directory)
        except FileNotFoundError:
            if any(_GENERATION.fullmatch(n) for n in os.listdir(directory)):
                raise
            return root
        except OSError as error:
            if error.errno == errno.EINVAL:
                raise ValueError("tls_inventory_invalid") from None
            raise
        if not _GENERATION.fullmatch(name):
            raise ValueError("tls_inventory_invalid")
        selected = root / name
        os.close(private_io.open_directory_path(selected))
        return selected
    finally:
        os.close(directory)


def _inventory_paths(root: Path):
    try:
        directory = _certificate_directory(root)
    except FileNotFoundError:
        return dict.fromkeys(_FILES, "tls_inventory_missing")
    except (ValueError, RecursionError):
        return dict.fromkeys(_FILES, "tls_inventory_invalid")
    except OSError:
        return dict.fromkeys(_FILES, "tls_inventory_unreadable")
    return {role: directory / name for role, name in _FILES.items()}


def _read_public_certificate(parent: int, name: str):
    descriptor = os.open(
        name,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
        dir_fd=parent,
    )
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("tls_certificate_unreadable")
        return stream.read(openssl.CERT_LIMIT + 1)


def _expiration_dates(parent: int, name: str):
    raw = _read_public_certificate(parent, name)
    return [openssl.expiry(pem) for pem in openssl.certificates(raw)]


def _expiry_status(remaining: timedelta):
    if remaining <= timedelta(0):
        return "error", "tls_certificate_expired"
    if remaining <= timedelta(days=7):
        return "error", "tls_certificate_expiring"
    if remaining <= timedelta(days=21):
        return "warning", "tls_certificate_expiring"
    return "ok", "ok"


def _diagnostic(role: str, code: str):
    return {
        "role": role,
        "status": "error",
        "code": code,
        "expires_at": None,
        "remaining_days": None,
    }


def _certificates(role: str, parent: int, name: str, now: datetime):
    try:
        dates = _expiration_dates(parent, name)
    except FileNotFoundError:
        return [_diagnostic(role, "tls_certificate_missing")]
    except OSError:
        return [_diagnostic(role, "tls_certificate_unreadable")]
    except (ValueError, OverflowError):
        return [_diagnostic(role, "tls_certificate_invalid")]
    rows = []
    for index, end in enumerate(dates, start=1):
        remaining = end - now
        status, code = _expiry_status(remaining)
        rows.append(
            {
                "role": role if index == 1 else f"{role}_chain_{index}",
                "status": status,
                "code": code,
                "expires_at": end.isoformat(),
                "remaining_days": remaining.days,
            }
        )
    return rows


def _key_code(parent: int, name: str):
    # The certificate and key share the same selected directory descriptor.
    # lstat inspects the key entry without opening it or following a link.
    try:
        info = os.lstat(name, dir_fd=parent)
    except FileNotFoundError:
        return "tls_key_missing"
    except OSError:
        return "tls_key_unreadable"
    if not stat.S_ISREG(info.st_mode):
        return "tls_key_unsafe_path"
    if info.st_nlink != 1:
        return "tls_key_generation_mismatch"
    if info.st_uid != os.geteuid():
        return "tls_key_wrong_owner"
    if stat.S_IMODE(info.st_mode) & ~0o600:
        return "tls_key_unsafe_mode"
    return "ok"


def _read_role(
    role: str, path: Path | str, now: datetime, key_name: str | None
):
    if isinstance(path, str):
        return [_diagnostic(role, path)], _KEY_SELECTION_CODES.get(path)
    try:
        parent = private_io.open_directory_path(path.parent)
    except (OSError, ValueError):
        row = _diagnostic(role, "tls_certificate_unreadable")
        return [row], "tls_key_unreadable"
    try:
        key_code = _key_code(parent, key_name) if key_name else None
        return _certificates(role, parent, path.name, now), key_code
    finally:
        os.close(parent)


def _role_rows(role: str, path: Path | str, now: datetime):
    key_name = _KEY_FILES.get(role)
    rows, code = _read_role(role, path, now, key_name)
    if key_name is not None:
        status = "ok" if code == "ok" else "error"
        rows[0].update(key_code=code, key_status=status)
    return rows


def worst_result(rows: Sequence[Mapping[str, Any]]):
    """Return the highest severity and its diagnostic code."""
    severity = {"ok": 0, "warning": 1, "error": 2}
    certificates = [(row["status"], row["code"]) for row in rows]
    keys = [
        (row["key_status"], row["key_code"])
        for row in rows
        if "key_code" in row
    ]
    return max(certificates + keys, key=lambda result: severity[result[0]])


def website_check(front_dir: str):
    """Report the earliest certificate problem without inspecting keys."""
    if not Path(front_dir).is_absolute():
        return "tls_inventory_missing"
    now = datetime.now(timezone.utc)
    paths = _inventory_paths(Path(front_dir))
    rows = [
        row
        for role, path in paths.items()
        for row in _read_role(role, path, now, None)[0]
        if role != "vm_office_ca" or row["code"] != "tls_certificate_missing"
    ]
    status, _ = worst_result(rows)
    if status == "ok":
        return "ok"
    first = min(
        (row for row in rows if row["status"] == status),
        key=lambda row: row["expires_at"] or "",
    )
    prefix = "warning:" if status == "warning" else ""
    return f"{prefix}{first['code']}:{first['role']}"


def front_proxy_expiry(front_dir: Path | str):
    """Read the certificates in use on the machine in front."""
    now = datetime.now(timezone.utc)
    return [
        row
        for role, path in _inventory_paths(Path(front_dir).absolute()).items()
        for row in _role_rows(role, path, now)
    ]
