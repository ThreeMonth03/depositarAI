"""Report expiration for the public certificates used by the entryways."""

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
_VM_FILES = {
    "vm_server": "server.crt",
    "vm_client": "client.crt",
    "vm_origin_ca": "origin-ca.crt",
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
_VM_UNAVAILABLE = "tls_vm_inventory_unavailable"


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


def _read_public_certificate(path):
    parent = private_io.open_directory_path(path.parent)
    try:
        descriptor = os.open(
            path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=parent,
        )
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("tls_certificate_unreadable")
            return stream.read(_CERT_LIMIT + 1)
    finally:
        os.close(parent)


def _expiration_dates(path):
    raw = _read_public_certificate(path)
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


def _certificates(role, path, now):
    if isinstance(path, str):
        return [_diagnostic(role, path)]
    try:
        dates = _expiration_dates(path)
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


def product_expiry(config, vm_dir=None, *, now=None):
    """Return one or more sanitized expiry rows for every configured role."""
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
    vm = dict.fromkeys(_VM_FILES, _VM_UNAVAILABLE)
    if vm_dir is not None:
        vm = _inventory_paths(
            _vm_directory, Path(vm_dir).absolute(), _VM_FILES
        )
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
    if office or vm_dir is not None:
        paths.update(vm)
    return [
        row
        for role, path in paths.items()
        for row in _certificates(role, path, now)
    ]
