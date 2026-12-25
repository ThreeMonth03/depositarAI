"""Render the website gateway that the disposable public entry uses."""

from ipaddress import IPv4Network

from depositarai.operations.deployment import gateway_config

PRIVATE_LISTENER_ALIAS = "depositar-private-listener"


def gateway_routes(alias, *, native_public):
    """Share the k3s mTLS listener, bound to the fixture's own network."""
    network = IPv4Network(native_public["subnet"])
    public = gateway_config._mtls_gateway_server(
        f"{network[2]}:{gateway_config.PUBLIC_GATEWAY_PORT}",
        native_public["apisix_serial"],
    )
    private = f"""    server {{
        listen 127.0.0.1:8080;
        listen {PRIVATE_LISTENER_ALIAS}:8080;
        include /etc/nginx/website-private.conf;
    }}"""
    return gateway_config._gateway_config(
        f"{alias}:8000 resolve", private, public
    )
