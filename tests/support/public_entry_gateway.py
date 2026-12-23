"""Render the website gateway that the disposable public entry uses."""

from depositarai.operations.deployment import edge_assets
from depositarai.operations.deployment.public_entry.profile import (
    native_gateway_network,
)

PRIVATE_LISTENER_ALIAS = "depositar-private-listener"


def gateway_routes(alias, *, native_public):
    """Share the k3s mTLS listener, bound to the fixture's own network."""
    network = native_gateway_network(native_public["subnet"])
    public = edge_assets._mtls_gateway_server(
        f"{network[2]}:{edge_assets.PUBLIC_GATEWAY_PORT}",
        native_public["apisix_serial"],
    )
    private = f"""    server {{
        listen 127.0.0.1:8080;
        listen {PRIVATE_LISTENER_ALIAS}:8080;
        include /etc/nginx/website-private.conf;
    }}"""
    return edge_assets._gateway_config(
        f"{alias}:8000 resolve", private, public
    )
