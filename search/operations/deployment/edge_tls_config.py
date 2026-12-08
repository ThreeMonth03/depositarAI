"""Configuration shared by the public entry and its two TLS proxies."""

from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import re
from urllib.parse import urlsplit

from search.operations.config import native_gateway_network


ASSETS = Path(__file__).resolve().parents[3] / "deploy/edge-tls"
LINK = "depositar-edge-tls-link"
LINK_LABEL = "io.depositar.edge-tls.link"
PORT = 8443
DIRECTORY = "/run/edge-tls"
MATERIAL = ("server.crt", "server.key", "vm-ca.crt")
FINGERPRINT_SCRIPT = "client-fingerprint.js"
ABUSE_SCRIPT = "abuse.js"
FILES = ("nginx.conf", FINGERPRINT_SCRIPT, *MATERIAL)
ENTRYPOINT = "/usr/sbin/nginx"
ARGS = ("-c", DIRECTORY + "/nginx.conf", "-g", "daemon off;")
TMPFS = "rw,nosuid,nodev,noexec,size=16777216,mode=1777"
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
DIRECT = "direct"
SSH_REVERSE = "ssh-reverse"
TRANSPORTS = (DIRECT, SSH_REVERSE)
LOOPBACK = "127.0.0.1"


def link_network(value):
    return native_gateway_network(value)


def link_ipam(network):
    return {
        "Subnet": str(network),
        "Gateway": str(network[1]),
        "IPRange": str(IPv4Network((network[4], 30))),
    }


def dns_name(value):
    if (
        type(value) is not str
        or len(value) > 253
        or "." not in value
        or not all(DNS_LABEL.fullmatch(label) for label in value.split("."))
        or value.rsplit(".", 1)[-1].isdigit()
    ):
        raise ValueError("edge_tls_name_invalid")
    return value


def public_authority(value):
    if type(value) is not str:
        raise ValueError("edge_tls_origin_invalid")
    parsed = urlsplit(value)
    host = dns_name(parsed.hostname)
    port = parsed.port or 443
    authority = host if port == 443 else f"{host}:{port}"
    if parsed.port == 0 or value != "https://" + authority:
        raise ValueError("edge_tls_origin_invalid")
    return host, authority, port


def ipv4(value):
    if type(value) is not str:
        raise ValueError("edge_tls_address_invalid")
    address = IPv4Address(value)
    if address.is_unspecified or address.is_multicast or address.is_reserved:
        raise ValueError("edge_tls_address_invalid")
    return str(address)


def port_number(value):
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError("edge_tls_port_invalid")
    return value


def transport_address(transport, address):
    if transport not in TRANSPORTS:
        raise ValueError("edge_tls_transport_invalid")
    address = ipv4(address)
    if transport == SSH_REVERSE and address != LOOPBACK:
        raise ValueError("edge_tls_loopback_required")
    return address


def origin_source(transport, address, network):
    address = transport_address(transport, address)
    # The loopback publication reaches Nginx from the dedicated bridge gateway.
    return str(network[1]) if transport == SSH_REVERSE else address


def _render(
    template, public_origin, client_address, *, hsts=False, **variables
):
    host, authority, port = public_authority(public_origin)
    fragments = {
        name: (ASSETS / f"{name.lower()}.conf").read_text().rstrip()
        for name in ("COMMON", "HTTP", "PROXY", "ABUSE")
    }
    fragments["HTTP"] = fragments["HTTP"].replace(
        "@ABUSE@", fragments.pop("ABUSE")
    )
    fields = {
        **variables,
        **fragments,
        "HOST": host,
        "AUTHORITY": authority,
        "PUBLIC_PORT": str(port),
        "CLIENT_ADDRESS": client_address,
        "HSTS": "max-age=86400" if hsts else "",
        "ABUSE_SCRIPT": (
            f"{DIRECTORY}/{FINGERPRINT_SCRIPT}"
            if template == "origin"
            else f"/etc/nginx/{ABUSE_SCRIPT}"
        ),
    }
    source = (ASSETS / f"{template}.conf.template").read_text()
    source = re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source)
    return re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source).encode()


def origin_script():
    """Seal both handlers in the original, rollback-compatible asset set."""
    abuse = (ASSETS / ABUSE_SCRIPT).read_text(encoding="utf-8")
    fingerprint = (ASSETS / FINGERPRINT_SCRIPT).read_text(encoding="utf-8")
    return (
        abuse.removesuffix("export default { source };\n")
        + fingerprint.replace(
            "export default { sha256 };", "export default { sha256, source };"
        )
    ).encode()


def render_origin(
    public_origin, vm_address, fingerprints, entry_address, entry_port
):
    if (
        type(fingerprints) is not list
        or not 1 <= len(fingerprints) <= 2
        or not all(
            type(value) is str and FINGERPRINT.fullmatch(value)
            for value in fingerprints
        )
        or len(set(fingerprints)) != len(fingerprints)
    ):
        raise ValueError("edge_tls_client_fingerprint_invalid")
    return _render(
        "origin",
        public_origin,
        "$remote_addr",
        VM_SOURCE=ipv4(vm_address) + "/32",
        APPROVED_FINGERPRINTS="\n        ".join(
            f'"{value}" 1;' for value in fingerprints
        ),
        ENTRY=f"{ipv4(entry_address)}:{port_number(entry_port)}",
    )


def render_vm(
    public_origin,
    origin_name,
    origin_address,
    origin_port,
    *,
    transport=DIRECT,
    vm_bind_address=None,
    hsts=False,
    reloadable=False,
):
    origin_address = transport_address(transport, origin_address)
    if transport == SSH_REVERSE:
        _, _, port = public_authority(public_origin)
        listen = f"{ipv4(vm_bind_address)}:{port}"
    else:
        if vm_bind_address is not None:
            raise ValueError("edge_tls_vm_bind_requires_ssh_reverse")
        listen = str(PORT)
    config = _render(
        "vm",
        public_origin,
        "$proxy_protocol_addr",
        hsts=hsts,
        VM_LISTEN=listen,
        VM_TIMEOUT_STATUS="503" if transport == SSH_REVERSE else "504",
        VM_TIMEOUT_CODE=(
            "service_unavailable"
            if transport == SSH_REVERSE
            else "gateway_timeout"
        ),
        ORIGIN_NAME=dns_name(origin_name),
        ORIGIN=f"{origin_address}:{port_number(origin_port)}",
    )
    if reloadable:
        config = vm_managed_config(config)
    return config


def vm_managed_config(config):
    for name in (
        b"server.crt",
        b"server.key",
        b"client.crt",
        b"client.key",
        b"origin-ca.crt",
    ):
        config = config.replace(
            b"/run/edge-tls/" + name, b"/run/edge-tls/current/" + name
        )
    return config
