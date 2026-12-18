"""Configure the legacy native HTTPS endpoint and Docker origin."""

from ipaddress import IPv4Network

from search.operations.config import native_gateway_network
from search.operations.deployment import edge_tls_assets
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
DIRECT = edge_tls_assets.DIRECT
SSH_REVERSE = edge_tls_assets.SSH_REVERSE
LOOPBACK = edge_tls_assets.LOOPBACK
transport_address = edge_tls_assets.transport_address
FILES = ("nginx.conf", FINGERPRINT_SCRIPT, *MATERIAL)
ENTRYPOINT = "/usr/sbin/nginx"
ARGS = ("-c", DIRECTORY + "/nginx.conf", "-g", "daemon off;")
TMPFS = "rw,nosuid,nodev,noexec,size=16777216,mode=1777"


class NativeEndpointConflictError(ValueError):
    code = "edge_tls_native_endpoint_conflict"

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


def origin_source(transport, address, network):
    address = transport_address(transport, address)
    # The loopback publication reaches Nginx from the dedicated bridge gateway.
    return str(network[1]) if transport == SSH_REVERSE else address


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
