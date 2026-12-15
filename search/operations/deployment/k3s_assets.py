"""Render private ConfigMap data from the existing native-entry plans."""

from dataclasses import replace
from ipaddress import IPv4Address, ip_network

from search.operations.config import native_gateway_network
from search.operations.deployment import composition, session_store
from search.operations.deployment.public_entry import profile
from search.operations.deployment.public_entry.antibot import (
    NETWORK,
    pinned_edge,
)


ORIGIN = "https://depositarai.test"
CPU_ORIGIN = f"{ORIGIN}:30443"
LOOPBACK = "127.0.0.1"


def _replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError("k3s_asset_contract_changed")
    return text.replace(old, new, 1)


def _edge_assets(config, plan, internal_cidrs, dns):
    _, edge_peer = pinned_edge(config.network_subnets[NETWORK])
    assets = dict(plan["assets"])
    apisix = plan["apisix_config"]
    http = apisix["nginx_config"]
    http["http"]["real_ip_from"] = [LOOPBACK]
    http["http_configuration_snippet"] = _replace(
        http["http_configuration_snippet"],
        f"{edge_peer}/32 1;",
        f"{LOOPBACK}/32 1;",
    )
    http["http_configuration_snippet"] = _replace(
        http["http_configuration_snippet"],
        f"listen {profile.APISIX_TLS_PORT} ssl;",
        f"listen {LOOPBACK}:{profile.APISIX_TLS_PORT} ssl;",
    )
    apisix["apisix"]["dns_resolver"] = [dns]
    assets["config.yaml"] = profile._json(apisix)
    edge_nginx = _replace(
        assets["antibot-nginx.conf"],
        "resolver 127.0.0.11 ",
        f"resolver {dns} ",
    )
    # Keep the authenticated TLS hop inside the entry pod.
    edge_nginx = _replace(
        edge_nginx,
        f"https://public-entry:{profile.APISIX_TLS_PORT};",
        f"https://{LOOPBACK}:{profile.APISIX_TLS_PORT};",
    )
    assets["antibot-nginx.conf"] = _replace(
        edge_nginx,
        f"public-entry:{profile.APISIX_TLS_PORT} $http_authorization;",
        f"{LOOPBACK}:{profile.APISIX_TLS_PORT} $http_authorization;",
    )
    # Supply the actual cluster networks to the fail-closed identity adapter.
    # The native profile still supplies its TLS and quota settings.
    identity_config = replace(
        config,
        network_subnets={
            str(i): cidr for i, cidr in enumerate(internal_cidrs)
        },
    )
    routes = plan["apisix_routes"]
    routes["routes"] = profile._render_apisix_routes(identity_config)
    for route in routes["routes"]:
        route["upstream"]["nodes"] = {"web-nginx:8081": 1}
    assets["apisix.yaml"] = profile._json(routes) + "#END\n"
    return assets


def _gateway_settings(config):
    network = native_gateway_network(config.native_gateway_subnet)
    serial = profile.tls.certificate_serial(
        config.native_gateway_tls / "public-entry.pem"
    )
    active = composition._route_text(
        "web", native_public={"subnet": str(network), "apisix_serial": serial}
    )
    active = _replace(
        active, f"listen {network[2]}:8081 ssl;", "listen 8081 ssl;"
    )
    active = _replace(
        active,
        f"        listen {composition.PRIVATE_LISTENER_ALIAS}:8080;\n",
        "",
    )
    active = _replace(active, "server web:8000 resolve;", "server web:8000;")
    if config.public_origin == CPU_ORIGIN:
        # Use the existing private UI listener for the loopback port-forward.
        return {"active.conf": active}
    active = _replace(
        active,
        "    server {\n        listen 8081 ssl;",
        "    server {\n"
        "        listen 127.0.0.1:8080;\n"
        "        access_log off;\n"
        "        location = /healthz { return 200; }\n"
        "        location / { return 404; }\n"
        "    }\n"
        "    server {\n        listen 8081 ssl;",
    )
    return {"active.conf": active}


def _fixture_session_start():
    aof = session_store.AOF_DIR
    manifest = session_store.AOF_MANIFEST
    initial_log = session_store.AOF_INITIAL_LOG
    bootstrap = f"""# Seed a new fixture volume before Redis starts.
aof=/data/{aof}
if [ ! -e "$aof" ] && [ ! -L "$aof" ]; then
    test -z "$(ls -A /data)"
    pending=$(mktemp -d /data/.session-aof.XXXXXX)
    trap 'rm -f "$pending/{initial_log}" "$pending/{manifest}"
          rmdir "$pending"' EXIT
    : > "$pending/{initial_log}"
    printf '%s\n' 'file {initial_log} seq 1 type i' > "$pending/{manifest}"
    mv -nT "$pending" "$aof"
    test ! -e "$pending"
    trap - EXIT
fi
"""
    return session_store.START.replace(
        "umask 077\n", "umask 077\n" + bootstrap, 1
    )


def render(config, *, dns_service_ip, internal_cidrs):
    """Return data for the three ConfigMaps. TLS and secrets stay separate."""
    if (
        config.public_origin not in (ORIGIN, CPU_ORIGIN)
        or not config.native_gateway_subnet
        or config.edge_tls_subnet
        or not config.antibot_enabled
        or not config.trusted_proxy_cidrs
        or not internal_cidrs
    ):
        raise ValueError("k3s_native_shadow_profile_required")
    dns = str(IPv4Address(dns_service_ip))
    networks = tuple(str(ip_network(cidr)) for cidr in internal_cidrs)
    plan = profile.render_public_entry(config)
    return {
        "entrySettings": _edge_assets(config, plan, networks, dns),
        "gatewaySettings": _gateway_settings(config),
        "sessionsSettings": {
            "start.sh": (
                _fixture_session_start()
                if config.public_origin == CPU_ORIGIN
                else session_store.START
            ),
            "redis.conf": session_store.CONFIG,
        },
    }
