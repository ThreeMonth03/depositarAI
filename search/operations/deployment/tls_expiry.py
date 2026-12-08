"""Report ingress certificate expiry and private key file metadata."""

from datetime import datetime, timedelta, timezone
import errno
import os
from pathlib import Path
import re
import ssl
import stat

from search.operations.deployment import edge_tls, tls
from search.operations.shared import private_io


_CERT_LIMIT = 256 * 1024
_CERTIFICATE = re.compile(
    rb"-----BEGIN CERTIFICATE-----[\r\nA-Za-z0-9+/=]+"
    rb"-----END CERTIFICATE-----"
)
_VM_GENERATION = re.compile(r"generation-[0-9a-f]{32}")
_VM_DEPLOYED_FILES = {
    "vm_server": "server.crt",
    "vm_client": "client.crt",
    "vm_origin_ca": "origin-ca.crt",
}
_VM_FILES = {
    **_VM_DEPLOYED_FILES,
    "vm_office_ca": "office-ca.crt",
    "vm_client_ca": "vm-ca.crt",
}
_ORIGIN_FILES = {
    "origin_server": "server.crt",
    "origin_vm_client_ca": "vm-ca.crt",
}
_NATIVE_FILES = {
    "native_public_edge": "public-edge.pem",
    "native_public_entry": "public-entry.pem",
    "native_gateway": "native-gateway.pem",
    "native_ca": tls.CA_CERT,
}
_KEY_FILES = {
    "native_public_edge": "public-edge.key",
    "native_public_entry": "public-entry.key",
    "native_gateway": "native-gateway.key",
    "origin_server": "server.key",
    "vm_server": "server.key",
    "vm_client": "client.key",
}
_VM_UNAVAILABLE = "tls_vm_inventory_unavailable"
_VM_KEY_UNAVAILABLE = "tls_key_vm_unavailable"
_KEY_SELECTION_CODES = {
    "tls_inventory_missing": "tls_key_inventory_missing",
    "tls_inventory_invalid": "tls_key_inventory_invalid",
    "tls_inventory_unreadable": "tls_key_unreadable",
}


def _vm_directory(root):
    """Accept a flat VM snapshot or a local selector to a copied generation."""
    directory = private_io.open_directory_path(root)
    try:
        try:
            name = os.readlink("current", dir_fd=directory)
        except FileNotFoundError:
            if any(_VM_GENERATION.fullmatch(n) for n in os.listdir(directory)):
                raise
            return root
        except OSError as error:
            if error.errno == errno.EINVAL:
                raise ValueError("tls_inventory_invalid") from None
            raise
        if not _VM_GENERATION.fullmatch(name):
            raise ValueError("tls_inventory_invalid")
        selected = root / name
        os.close(private_io.open_directory_path(selected))
        return selected
    finally:
        os.close(directory)


def _origin_directory(root):
    with edge_tls._directory(root) as descriptor:
        active = edge_tls._read_record(descriptor)
    if active is None or "container" not in active:
        raise FileNotFoundError("tls_inventory_missing")
    return root / active["generation"]


def _has_origin_record(root):
    try:
        (root / edge_tls.ACTIVE).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        # Let the inventory report the unreadable selection for each role.
        return True
    return True


def _inventory_paths(select_directory, root, files):
    try:
        directory = select_directory(root)
    except FileNotFoundError:
        return dict.fromkeys(files, "tls_inventory_missing")
    except (ValueError, RecursionError):
        return dict.fromkeys(files, "tls_inventory_invalid")
    except OSError:
        return dict.fromkeys(files, "tls_inventory_unreadable")
    return {role: directory / filename for role, filename in files.items()}


def _read_public_certificate(parent, name):
    descriptor = os.open(
        name,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
        dir_fd=parent,
    )
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("tls_certificate_unreadable")
        return stream.read(_CERT_LIMIT + 1)


def _expiration_dates(parent, name):
    raw = _read_public_certificate(parent, name)
    certs = _CERTIFICATE.findall(raw)
    if (
        len(raw) > _CERT_LIMIT
        or not certs
        or _CERTIFICATE.sub(b"", raw).strip()
    ):
        raise ValueError("tls_certificate_invalid")
    return [_certificate_expiry(pem) for pem in certs]


def _certificate_expiry(pem):
    end = tls._openssl("x509", "-noout", "-enddate", data=pem)
    seconds = ssl.cert_time_to_seconds(
        end.decode("ascii").strip().removeprefix("notAfter=")
    )
    return datetime.fromtimestamp(seconds, timezone.utc)


def _expiry_status(remaining):
    if remaining <= timedelta(0):
        return "error", "tls_certificate_expired"
    if remaining <= timedelta(days=7):
        return "error", "tls_certificate_expiring"
    if remaining <= timedelta(days=21):
        return "warning", "tls_certificate_expiring"
    return "ok", "ok"


def _diagnostic(role, code):
    return {
        "role": role,
        "status": "warning" if code == _VM_UNAVAILABLE else "error",
        "code": code,
        "expires_at": None,
        "remaining_days": None,
    }


def _certificates(role, parent, name, now):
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


def _key_code(parent, name):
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


def _directory_error(error):
    if isinstance(error, ValueError):
        return "tls_certificate_invalid", "tls_key_unsafe_path"
    if isinstance(error, FileNotFoundError):
        return "tls_certificate_missing", "tls_key_missing"
    key_code = (
        "tls_key_unsafe_path"
        if error.errno in {errno.ENOTDIR, errno.ELOOP}
        else "tls_key_unreadable"
    )
    return "tls_certificate_unreadable", key_code


def _read_role(role, path, now, key_name):
    if isinstance(path, str):
        return [_diagnostic(role, path)], _KEY_SELECTION_CODES.get(path)
    try:
        parent = private_io.open_directory_path(path.parent)
    except (OSError, ValueError) as error:
        certificate_code, key_code = _directory_error(error)
        return [_diagnostic(role, certificate_code)], key_code
    try:
        key_code = _key_code(parent, key_name) if key_name else None
        return _certificates(role, parent, path.name, now), key_code
    finally:
        os.close(parent)


def _role_rows(role, path, now, *, public_vm):
    key_name = _KEY_FILES.get(role)
    rows, code = _read_role(role, path, now, None if public_vm else key_name)
    if key_name is not None:
        if public_vm:
            code, status = _VM_KEY_UNAVAILABLE, "warning"
        else:
            status = "ok" if code == "ok" else "error"
        rows[0].update(key_code=code, key_status=status)
    return rows


def _vm_paths(vm_dir, files):
    if vm_dir is None:
        return dict.fromkeys(files, _VM_UNAVAILABLE)
    return _inventory_paths(_vm_directory, Path(vm_dir).absolute(), files)


def _vm_inventory_paths(public_dir, local_dir):
    paths = _vm_paths(public_dir, _VM_FILES)
    if local_dir is not None:
        paths.update(_vm_paths(local_dir, _VM_DEPLOYED_FILES))
    return paths


def _rows(paths, now, *, public_vm):
    return [
        row
        for role, path in paths.items()
        for row in _role_rows(
            role, path, now, public_vm=public_vm and role in _VM_FILES
        )
    ]


def worst_result(rows):
    """Return the highest severity and its diagnostic code."""
    severity = {"ok": 0, "warning": 1, "error": 2}
    certificates = [(row["status"], row["code"]) for row in rows]
    keys = [
        (row["key_status"], row["key_code"])
        for row in rows
        if "key_code" in row
    ]
    return max(certificates + keys, key=lambda result: severity[result[0]])


def vm_expiry(vm_dir):
    """Inspect the actual VM generation on the VM operator's host."""
    return _rows(
        _vm_paths(vm_dir, _VM_DEPLOYED_FILES),
        datetime.now(timezone.utc),
        public_vm=False,
    )


def product_expiry(config, vm_dir=None, *, vm_local_dir=None, now=None):
    """Return sanitized TLS diagnostics for the configured roles."""
    now = datetime.now(timezone.utc) if now is None else now
    entry = config.native_public_entry
    office = entry is not None and entry.edge_tls_subnet is not None
    origin = config.state_root / edge_tls.STATE
    office = office or _has_origin_record(origin)
    paths = {}
    if entry is not None:
        paths.update(
            (role, entry.tls_directory / name)
            for role, name in _NATIVE_FILES.items()
        )
    vm = _vm_inventory_paths(vm_dir, vm_local_dir)
    if office:
        paths.update(
            _inventory_paths(
                _origin_directory,
                origin,
                _ORIGIN_FILES,
            )
        )
        # The VM is the relying party for the origin's server certificate.
        paths["origin_server_ca"] = vm["vm_origin_ca"]
    if office or vm_dir is not None or vm_local_dir is not None:
        paths.update(vm)
    return _rows(paths, now, public_vm=vm_local_dir is None)
