"""Inventory certificate expiration without opening private keys."""

from datetime import datetime, timedelta, timezone

from search.operations.deployment import edge_tls, tls, tls_reload


def vm_paths(root, *, office_ca=None, client_ca=None):
    from search.operations.deployment.vm_tls import vm_materials

    try:
        path = vm_materials(root)
    except tls.TLS_ERRORS:
        return {"vm_tls_inventory": root / "unavailable"}
    return {
        "vm_server": path / "server.crt",
        "vm_client": path / "client.crt",
        "vm_origin_ca": path / "origin-ca.crt",
        "vm_office_ca": office_ca or path / "office-ca.crt",
        "vm_client_ca": client_ca or path / "vm-ca.crt",
    }


def _origin_paths(root, vm_dir):
    with edge_tls._directory(root) as fd:
        active = edge_tls._read_record(fd)
    if active is None or "container" not in active:
        return {}
    path = root / active["generation"]
    runtime = path / "runtime"
    if runtime.exists():
        path = tls_reload.current(runtime)
    origin_ca = path / "server-ca.crt"
    if not origin_ca.exists() and vm_dir is not None:
        origin_ca = vm_paths(vm_dir)["vm_origin_ca"]
    paths = {
        "origin_server": path / "server.crt",
        "origin_vm_client_ca": path / "vm-ca.crt",
    }
    if origin_ca.exists() or runtime.exists():
        paths["origin_server_ca"] = origin_ca
    return paths


def _native_role(role):
    return (
        role.replace("-", "_")
        if role.startswith("native-")
        else ("native_" + role.replace("-", "_"))
    )


def _native_paths(directory):
    if not tls.is_managed(directory):
        return {
            **{
                _native_role(role): directory / (role + ".pem")
                for role in tls.NATIVE_PEERS
            },
            "native_ca": directory / tls.CA_CERT,
        }
    paths = {}
    for role in tls.NATIVE_PEERS:
        label = _native_role(role)
        try:
            selected = tls_reload.current(directory / role)
        except tls.TLS_ERRORS:
            selected = directory / "unavailable"
        paths[label] = selected / (role + ".pem")
        paths[label + "_ca"] = selected / tls.CA_CERT
    return paths


def product_paths(config, vm_dir=None):
    entry = config.native_public_entry
    paths = {} if entry is None else _native_paths(entry.tls_directory)
    origin = config.state_root / edge_tls.STATE
    if origin.exists():
        try:
            paths.update(_origin_paths(origin, vm_dir))
        except tls.TLS_ERRORS:
            paths["origin_tls_inventory"] = origin / "unavailable"
    if vm_dir is not None:
        paths.update(vm_paths(vm_dir))
    elif entry is not None and entry.edge_tls_subnet is not None:
        paths["vm_tls_inventory"] = None
    return paths


def _expiry_status(remaining):
    if remaining <= timedelta(0):
        return "error", "tls_certificate_expired"
    if remaining <= timedelta(days=7):
        return "error", "tls_certificate_expiring"
    if remaining <= timedelta(days=21):
        return "warning", "tls_certificate_expiring"
    return "ok", "ok"


def _certificates(role, path, now):
    try:
        certs = tls.certificate_bundle(path)
        dates = [tls.certificate_expiry(pem) for pem in certs]
    except tls.TLS_ERRORS:
        return [
            {
                "role": role,
                "status": "error",
                "code": "tls_certificate_unreadable",
                "expires_at": None,
                "remaining_days": None,
                "message": f"{role} expiration unavailable",
            }
        ]
    rows = []
    for index, end in enumerate(dates, start=1):
        remaining = end - now
        status, code = _expiry_status(remaining)
        name = role if index == 1 else f"{role}_chain_{index}"
        date = end.isoformat()
        rows.append(
            {
                "role": name,
                "status": status,
                "code": code,
                "expires_at": date,
                "remaining_days": remaining.days,
                "message": f"{name} expires {date}",
            }
        )
    return rows


def expiry(paths, *, now=None):
    """Report UTC expiration and whole days remaining."""
    if now is None:
        now = datetime.now(timezone.utc)
    rows = []
    for role, path in paths.items():
        if path is None:
            rows.append(
                {
                    "role": role,
                    "status": "warning",
                    "code": "tls_vm_inventory_unavailable",
                    "expires_at": None,
                    "remaining_days": None,
                    "message": "Provide the VM certificate directory",
                }
            )
        else:
            rows.extend(_certificates(role, path, now))
    return rows


def product_expiry(config, vm_dir=None):
    try:
        paths = product_paths(config, vm_dir)
    except tls.TLS_ERRORS:
        return _certificates(
            "tls_inventory",
            config.state_root / "unavailable",
            datetime.now(timezone.utc),
        )
    return expiry(paths)
