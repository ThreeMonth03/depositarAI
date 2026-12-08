"""Rotate the office VM's browser and mTLS client certificates."""

from hashlib import sha256
from http.client import HTTPSConnection
import os
import ssl

from search.operations.deployment import edge_tls_config, tls, tls_reload
from search.operations.deployment.frontend.health import health_ok
from search.operations.deployment.public_entry import preflight
from search.operations.deployment.source_bundle import NGINX_BASE
from search.operations.shared import private_io


_LEAVES = ("server.crt", "server.key", "client.crt", "client.key")
PROJECT = "depositar-office-edge"
_INSPECT = (
    '{"Id":{{json .Id}},"Image":{{json .Image}},'
    '"State":{"Running":{{json .State.Running}}},"Mounts":{{json .Mounts}}}'
)


def vm_materials(root):
    try:
        (root / tls_reload.CURRENT).lstat()
    except FileNotFoundError:
        return root
    return tls_reload.current(root)


def _vm_container(call, root):
    rows = preflight._running_services(
        call, "edge", project=PROJECT, inspect_format=_INSPECT
    )
    image = call(["image", "inspect", "--format", "{{.Id}}", NGINX_BASE])
    if (
        len(rows) != 1
        or rows[0]["Image"] != image.decode("ascii").strip()
        or preflight._bind_sources(rows[0], edge_tls_config.DIRECTORY)
        != [str(root)]
    ):
        raise tls.RotationError("tls_runtime_identity_invalid")
    return rows[0]["Id"]


def _validate(old, new, name):
    for ca in ("origin-ca.crt", "office-ca.crt", "vm-ca.crt"):
        if (old / ca).exists():
            tls.require_same_ca(old / ca, new / ca)
    for usage, peer, ca, hostname in (
        ("sslserver", "server", "office-ca.crt", name),
        ("sslclient", "client", "vm-ca.crt", None),
    ):
        if not (old / ca).exists():
            tls.verify_leaf_trust(
                old / (peer + ".crt"), new / ca, usage, hostname=hostname
            )
        tls.validate_leaf(
            new / (peer + ".crt"),
            new / (peer + ".key"),
            new / ca,
            usage,
            hostname=hostname,
        )


class _VMConnection(HTTPSConnection):
    def __init__(self, hostname, address, port, ctx):
        super().__init__(hostname, port, timeout=5, context=ctx)
        connect = self._create_connection
        self._create_connection = lambda _, *args: connect(
            (address, port), *args
        )


def _probe(name, authority, address, port, generation, ca):
    ctx = ssl.create_default_context(cafile=str(ca))
    expected = tls.certificate_bundle(generation / "server.crt")[0]
    expected = ssl.PEM_cert_to_DER_cert(expected.decode("ascii"))
    conn = _VMConnection(name, address, port, ctx)
    try:
        conn.connect()
        if (
            sha256(conn.sock.getpeercert(binary_form=True)).digest()
            != sha256(expected).digest()
        ):
            raise tls.RotationError("tls_served_certificate_changed")
        conn.request("GET", "/healthz", headers={"Host": authority})
        response = conn.getresponse()
        if response.status != 200 or not health_ok(response.read(4097)):
            raise tls.RotationError("tls_health_probe_failed")
    finally:
        conn.close()


def _stage(root, options):
    files = {
        name: options.materials / name for name in (*_LEAVES, "origin-ca.crt")
    }
    for name, path in (
        ("office-ca.crt", options.office_ca),
        ("vm-ca.crt", options.client_ca),
    ):
        files[name] = b"\n".join(tls.certificate_bundle(path)) + b"\n"
    return tls_reload.stage(root, files)


def _publish(root, generation, config):
    if generation != root:
        tls_reload.select(root, generation)
    else:
        with tls_reload.directory_fd(root) as fd:
            try:
                (root / tls_reload.CURRENT).unlink()
            except FileNotFoundError:
                pass
            os.fsync(fd)
    tls_reload.write(root, "nginx.conf", config)


def rotate(options, call):
    """Load the VM leaf set with a verified HTTPS health check and rollback."""
    root = options.vm_dir
    name, authority, port = edge_tls_config.public_authority(
        options.public_origin
    )
    address = edge_tls_config.ipv4(options.probe_address)
    with tls_reload.lock(root):
        identifier = _vm_container(call, root)
        old = vm_materials(root)
        new = _stage(root, options)
        _validate(old, new, name)
        with tls_reload.directory_fd(root) as fd:
            config = private_io.read_file(
                fd, "nginx.conf", mode=0o600, max_bytes=tls.CERT_LIMIT
            )
        _activate(
            call,
            identifier,
            root,
            old,
            new,
            config,
            (name, authority, address, port),
        )


def _activate(call, identifier, root, old, new, config, endpoint):
    active = old

    def apply(generation, text):
        nonlocal active
        _publish(root, generation, text)
        active = generation

    tls_reload.activate(
        lambda: apply(new, edge_tls_config.vm_managed_config(config)),
        lambda: apply(old, config),
        lambda: tls_reload.nginx_reload(
            call, identifier, config=f"{edge_tls_config.DIRECTORY}/nginx.conf"
        ),
        lambda: _probe(*endpoint, active, new / "office-ca.crt"),
    )


def doctor(options):
    """Report public certificate lifetime from the VM filesystem."""
    from search.operations.deployment import tls_expiry
    from search.serialization import canonical_json

    rows = tls_expiry.expiry(
        tls_expiry.vm_paths(
            options.vm_dir,
            office_ca=options.office_ca,
            client_ca=options.client_ca,
        )
    )
    print(canonical_json({"tls": rows}).decode("ascii"))
    return int(any(row["status"] == "error" for row in rows))
