"""Configuration shared by the public entry and its TLS proxies."""

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import re
from urllib.parse import urlsplit

from search.operations.config import native_gateway_network
from search.operations.deployment.public_entry import modes
from search.serialization import canonical_json, strict_json


ASSETS = Path(__file__).resolve().parents[3] / "deploy/edge-tls"
LINK = "depositar-edge-tls-link"
LINK_LABEL = "io.depositar.edge-tls.link"
PORT = 8443
DIRECTORY = "/run/edge-tls"
MATERIAL = ("server.crt", "server.key", "vm-ca.crt")
FINGERPRINT_SCRIPT = "client-fingerprint.js"
ABUSE_SCRIPT = "abuse.js"
VM_MAINTENANCE_FILE = "maintenance"
VM_MAINTENANCE_HEADER = "X-DepositAR-Maintenance"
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
ORIGIN_SETTINGS = b"# origin settings "
# The native BFF accepts 32 concurrent connections. Its gateway and the HTTP
# entry wait up to 130 seconds for an upstream response.
GATEWAY_CONNECTIONS = 32
GATEWAY_READ_SECONDS = 130
# The 512 MiB edge limit budgets 96 KiB per connection and leaves 128 MiB
# for worker overhead and transient work. Four sockets per proxied visitor
# still leave 2048 worker connections available.
FIRST_HOP_CONNECTIONS = 4096
FIRST_HOP_WORKER_CONNECTIONS = 18432


class ConnectionBudgetError(ValueError):
    code = "edge_tls_connection_budget_invalid"

    def __init__(self):
        super().__init__(self.code)


class NativeEndpointConflictError(ValueError):
    code = "edge_tls_native_endpoint_conflict"

    def __init__(self):
        super().__init__(self.code)


class VMClientAllowlistError(ValueError):
    code = "edge_tls_vm_client_allowlist_invalid"

    def __init__(self):
        super().__init__(self.code)


@dataclass(frozen=True)
class ConnectionBudget:
    peer: int | None = 16
    total: int = FIRST_HOP_CONNECTIONS
    idle: int = 150
    upstream_read: int = 140

    @property
    def worker_connections(self):
        return 256 if self.peer is None else FIRST_HOP_WORKER_CONNECTIONS

    def verify(self):
        total_limit = 56 if self.peer is None else FIRST_HOP_CONNECTIONS
        if not (
            GATEWAY_CONNECTIONS <= self.total <= total_limit
            and (self.peer is None or 12 <= self.peer < self.total)
            and GATEWAY_READ_SECONDS <= self.upstream_read
            and self.upstream_read + 10 <= self.idle <= 300
        ):
            raise ConnectionBudgetError()


def _stream(role, listen, budget, client_access):
    budget.verify()
    source = (ASSETS / "stream.conf.template").read_text(encoding="utf-8")
    fields = {
        "ROLE": role,
        "LISTEN": listen,
        "CLIENT_ACCESS": client_access,
        "TOTAL": str(budget.total),
        "IDLE": str(budget.idle),
        "PEER_ZONE": (
            f"limit_conn_zone $binary_remote_addr zone={role}_peer:1m;"
        ),
        "PEER_LIMIT": f"limit_conn {role}_peer {budget.peer};",
    }
    if budget.peer is None:
        source = source.replace("    @PEER_ZONE@\n", "")
        source = source.replace("        @PEER_LIMIT@\n", "")
    return re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source).rstrip()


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


def ipv4(value, *, allow_unspecified=False):
    if type(value) is not str:
        raise ValueError("edge_tls_address_invalid")
    address = IPv4Address(value)
    if (
        (address.is_unspecified and not allow_unspecified)
        or address.is_multicast
        or address.is_reserved
    ):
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


def _vm_client_access(cidrs):
    if not isinstance(cidrs, (list, tuple)) or not cidrs:
        raise VMClientAllowlistError()
    rules = []
    for cidr in cidrs:
        if not isinstance(cidr, str):
            raise VMClientAllowlistError()
        try:
            network = IPv4Network(cidr)
        except ValueError:
            raise VMClientAllowlistError() from None
        if network.prefixlen == 0 or str(network) != cidr:
            raise VMClientAllowlistError()
        rules.append(f"\n        allow {network};")
    return "".join(rules) + "\n        deny all;"


def _render(
    template,
    authority_parts,
    client_address,
    listen,
    budget,
    *,
    hsts=False,
    proxy_request_id="$audit_id",
    client_access="",
    **variables,
):
    host, authority, port = authority_parts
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
        "PROXY_REQUEST_ID": proxy_request_id,
        "WORKER_CONNECTIONS": str(budget.worker_connections),
        "STREAM": _stream(template, listen, budget, client_access),
        "UPSTREAM_READ": str(budget.upstream_read),
        "CLIENT_TIMEOUT": "5s" if template == "origin" else "10s",
        "LIFETIME_LIMITS": (
            ""
            if template == "origin"
            else "keepalive_time 2m;\nlingering_time 5s;\n"
        ),
        "HSTS": "max-age=86400" if hsts else "",
        "ABUSE_SCRIPT": (
            f"{DIRECTORY}/{FINGERPRINT_SCRIPT}"
            if template == "origin"
            else f"/etc/nginx/{ABUSE_SCRIPT}"
        ),
    }
    source = (ASSETS / f"{template}.conf.template").read_text(encoding="utf-8")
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
    settings = {
        "public_origin": public_origin,
        "vm_address": vm_address,
        "fingerprints": fingerprints,
        "entry_address": entry_address,
        "entry_port": entry_port,
    }
    return (
        ORIGIN_SETTINGS
        + canonical_json(settings)
        + _render(
            "origin",
            public_authority(public_origin),
            "$origin_client_address",
            str(PORT),
            ConnectionBudget(peer=None, total=48),
            VM_SOURCE=ipv4(vm_address) + "/32",
            APPROVED_FINGERPRINTS="\n        ".join(
                f'"{value}" 1;' for value in fingerprints
            ),
            ENTRY=f"{ipv4(entry_address)}:{port_number(entry_port)}",
        )
    )


def verify_origin_budget(config):
    """Require the complete managed configuration before starting an origin."""
    settings = config.partition(b"\n")[0]
    if not settings.startswith(ORIGIN_SETTINGS):
        raise ConnectionBudgetError()
    try:
        expected = render_origin(
            **strict_json(settings.removeprefix(ORIGIN_SETTINGS))
        )
    except (ValueError, TypeError):
        raise ConnectionBudgetError() from None
    if config != expected:
        raise ConnectionBudgetError()


def render_native(
    public_origin, bind_address, entry_port, *, listen_port, budget, hsts=True
):
    """Render the same-host HTTPS endpoint for native public ingress."""
    from search.operations.deployment.public_entry.profile import (
        validate_public_origin,
    )

    if budget.peer is None:
        raise ConnectionBudgetError()
    origin = validate_public_origin(public_origin)
    public_port = origin.port or 443
    port = public_port if listen_port is None else port_number(listen_port)
    bind = ipv4(bind_address, allow_unspecified=True)
    entry_port = port_number(entry_port)
    if port == entry_port and bind in (LOOPBACK, "0.0.0.0"):
        raise NativeEndpointConflictError()
    return _render(
        "native",
        (origin.hostname, origin.netloc, public_port),
        "$proxy_protocol_addr",
        f"{bind}:{port}",
        budget,
        ENTRY=f"{LOOPBACK}:{entry_port}",
        hsts=hsts,
        proxy_request_id="$request_id",
    )


def _vm_status_page(
    source, *, zh_title, en_title, zh_message, en_message, marker=""
):
    fields = {
        "ZH_TITLE": zh_title,
        "EN_TITLE": en_title,
        "ZH_MESSAGE": zh_message,
        "EN_MESSAGE": en_message,
        "MAIN_ATTRIBUTES": f" {marker}" if marker else "",
    }
    return re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source).replace(
        "'", "\\'"
    )


def render_vm(
    public_origin,
    origin_name,
    origin_address,
    origin_port,
    *,
    transport=DIRECT,
    vm_bind_address=None,
    client_cidrs=(),
    hsts=True,
):
    origin_address = transport_address(transport, origin_address)
    authority_parts = public_authority(public_origin)
    if transport == SSH_REVERSE:
        _, _, port = authority_parts
        listen = f"{ipv4(vm_bind_address)}:{port}"
    else:
        if vm_bind_address is not None:
            raise ValueError("edge_tls_vm_bind_requires_ssh_reverse")
        listen = str(PORT)
    page = (ASSETS / "maintenance.html").read_text(encoding="utf-8").rstrip()
    return _render(
        "vm",
        authority_parts,
        "$proxy_protocol_addr",
        listen,
        ConnectionBudget(),
        client_access=_vm_client_access(client_cidrs),
        hsts=hsts,
        VM_MAINTENANCE_PATH=f"{DIRECTORY}/{VM_MAINTENANCE_FILE}",
        VM_MAINTENANCE_HEADER=VM_MAINTENANCE_HEADER,
        VM_MAINTENANCE_CODE=modes.MAINTENANCE_CODE,
        VM_MAINTENANCE_HTML=_vm_status_page(
            page,
            zh_title="服務維護中",
            en_title="Service maintenance",
            zh_message="$vm_maintenance_zh",
            en_message="$vm_maintenance_en",
            marker=modes.MAINTENANCE_MARKER.decode("ascii"),
        ),
        VM_OUTAGE_HTML=_vm_status_page(
            page,
            zh_title="服務暫時無法使用",
            en_title="Service temporarily unavailable",
            zh_message="請稍後再試。",
            en_message="Please try again shortly.",
        ),
        ORIGIN_NAME=dns_name(origin_name),
        ORIGIN=f"{origin_address}:{port_number(origin_port)}",
    )
