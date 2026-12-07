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
FILES = ("nginx.conf", FINGERPRINT_SCRIPT, *MATERIAL)
ENTRYPOINT = "/usr/sbin/nginx"
ARGS = ("-c", DIRECTORY + "/nginx.conf", "-g", "daemon off;")
TMPFS = "rw,nosuid,nodev,noexec,size=16777216,mode=1777"
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")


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


def _render(template, public_origin, client_address, **variables):
    host, authority, port = public_authority(public_origin)
    fragments = {
        name: (ASSETS / f"{name.lower()}.conf").read_text().rstrip()
        for name in ("COMMON", "HTTP", "PROXY")
    }
    fields = {
        **variables,
        **fragments,
        "HOST": host,
        "AUTHORITY": authority,
        "PUBLIC_PORT": str(port),
        "CLIENT_ADDRESS": client_address,
    }
    source = (ASSETS / f"{template}.conf.template").read_text()
    source = re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source)
    return re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source).encode()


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
        "$http_x_real_ip",
        VM_SOURCE=ipv4(vm_address) + "/32",
        APPROVED_FINGERPRINTS="\n        ".join(
            f'"{value}" 1;' for value in fingerprints
        ),
        ENTRY=f"{ipv4(entry_address)}:{port_number(entry_port)}",
    )


def render_vm(public_origin, origin_name, origin_address, origin_port):
    return _render(
        "vm",
        public_origin,
        "$remote_addr",
        ORIGIN_NAME=dns_name(origin_name),
        ORIGIN=f"{ipv4(origin_address)}:{port_number(origin_port)}",
    )
