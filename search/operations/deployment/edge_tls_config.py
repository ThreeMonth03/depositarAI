"""Configuration shared by the public entry and its TLS proxies."""

import re
from ipaddress import IPv4Network

from search.operations.config import native_gateway_network
from search.operations.deployment import edge_tls_assets
from search.operations.deployment.public_entry import modes
from search.serialization import strict_json

ABUSE_SCRIPT = edge_tls_assets.ABUSE_SCRIPT
ASSETS = edge_tls_assets.ASSETS
DIRECTORY = edge_tls_assets.DIRECTORY
FINGERPRINT_SCRIPT = edge_tls_assets.FINGERPRINT_SCRIPT
FIRST_HOP_CONNECTIONS = edge_tls_assets.FIRST_HOP_CONNECTIONS
GATEWAY_CONNECTIONS = edge_tls_assets.GATEWAY_CONNECTIONS
GATEWAY_READ_SECONDS = edge_tls_assets.GATEWAY_READ_SECONDS
ORIGIN_SETTINGS = edge_tls_assets.ORIGIN_SETTINGS
PORT = edge_tls_assets.PORT
ConnectionBudget = edge_tls_assets.ConnectionBudget
ConnectionBudgetError = edge_tls_assets.ConnectionBudgetError
dns_name = edge_tls_assets.dns_name
ipv4 = edge_tls_assets.ipv4
origin_script = edge_tls_assets.origin_script
port_number = edge_tls_assets.port_number
public_authority = edge_tls_assets.public_authority
render_origin = edge_tls_assets.render_origin

LINK = "depositar-edge-tls-link"
LINK_LABEL = "io.depositar.edge-tls.link"
MATERIAL = ("server.crt", "server.key", "vm-ca.crt")
VM_MAINTENANCE_FILE = "maintenance"
VM_MAINTENANCE_HEADER = "X-DepositAR-Maintenance"
DIRECT = "direct"
SSH_REVERSE = "ssh-reverse"
TRANSPORTS = (DIRECT, SSH_REVERSE)
LOOPBACK = "127.0.0.1"
FILES = ("nginx.conf", FINGERPRINT_SCRIPT, *MATERIAL)
ENTRYPOINT = "/usr/sbin/nginx"
ARGS = ("-c", DIRECTORY + "/nginx.conf", "-g", "daemon off;")
TMPFS = "rw,nosuid,nodev,noexec,size=16777216,mode=1777"


class NativeEndpointConflictError(ValueError):
    code = "edge_tls_native_endpoint_conflict"

    def __init__(self):
        super().__init__(self.code)


class VMClientAllowlistError(ValueError):
    code = "edge_tls_vm_client_allowlist_invalid"

    def __init__(self):
        super().__init__(self.code)


def link_network(value):
    return native_gateway_network(value)


def link_ipam(network):
    return {
        "Subnet": str(network),
        "Gateway": str(network[1]),
        "IPRange": str(IPv4Network((network[4], 30))),
    }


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
    return edge_tls_assets.render_proxy(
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
    return edge_tls_assets.render_proxy(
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
