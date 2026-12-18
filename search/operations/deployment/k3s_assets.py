"""Render private ConfigMap data from the existing native-entry plans."""

import re
from dataclasses import replace
from ipaddress import IPv4Address, ip_network

from search.operations.config import native_gateway_network
from search.operations.deployment import (
    edge_assets,
    edge_tls_assets,
    redis_session_assets,
    tls,
)
from search.operations.deployment.public_entry.antibot import (
    NETWORK,
    pinned_edge,
    render_antibot_assets,
)

ORIGIN = "https://depositarai.test"
CPU_ORIGIN = f"{ORIGIN}:30443"
LOOPBACK = "127.0.0.1"


def _replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError("k3s_asset_contract_changed")
    return text.replace(old, new, 1)


def enable_country_observations(nginx, collector):
    """Send sampled addresses to the in-memory country counter."""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if not re.fullmatch(rf"{label}\.{label}\.svc", collector):
        raise ValueError("k3s_country_collector_service_invalid")
    if "access_log /dev/stdout abuse_traffic" in nginx:
        raise ValueError("k3s_country_observations_require_raw_access_off")

    # Map private and shared networks before sending the observation.
    directives = """    geo $remote_addr $country_nonpublic {
        default 0;
        0.0.0.0/8 1;
        10.0.0.0/8 1;
        100.64.0.0/10 1;
        127.0.0.0/8 1;
        169.254.0.0/16 1;
        172.16.0.0/12 1;
        192.168.0.0/16 1;
        ::/127 1;
        fc00::/7 1;
        fe80::/10 1;
    }
    map $country_nonpublic $country_address {
        default $remote_addr;
        1 "-";
    }
    map "$audit_route:$abuse_keep" $country_keep {
        default 0;
        ~^health: 0;
        ~:1$ 1;
    }
    log_format country_observation '$country_address';
"""
    destination = f"syslog:server={collector}:1514,tag=country"
    observation_log = (
        f"    access_log {destination} country_observation if=$country_keep;\n"
    )
    sampled_log = "    access_log /dev/stdout abuse_sampled if=$abuse_keep;\n"
    return _replace(
        nginx, sampled_log, directives + observation_log + sampled_log
    )


def _edge_assets(config, internal_cidrs, dns):
    _, edge_peer = pinned_edge(config.network_subnets[NETWORK])
    assets, apisix, routes = edge_assets.render_apisix_assets(config)
    assets.update(render_antibot_assets(config))
    http = apisix["nginx_config"]
    http["http"]["real_ip_from"] = [LOOPBACK]
    http["http_configuration_snippet"] = _replace(
        http["http_configuration_snippet"],
        f"{edge_peer}/32 1;",
        f"{LOOPBACK}/32 1;",
    )
    http["http_configuration_snippet"] = _replace(
        http["http_configuration_snippet"],
        f"listen {edge_assets.APISIX_TLS_PORT} ssl;",
        f"listen {LOOPBACK}:{edge_assets.APISIX_TLS_PORT} ssl;",
    )
    apisix["apisix"]["dns_resolver"] = [dns]
    assets["config.yaml"] = edge_assets.asset_json(apisix)
    edge_nginx = _replace(
        assets["antibot-nginx.conf"],
        "resolver 127.0.0.11 ",
        f"resolver {dns} ",
    )
    # Keep the authenticated TLS hop inside the entry pod.
    edge_nginx = _replace(
        edge_nginx,
        f"https://public-entry:{edge_assets.APISIX_TLS_PORT};",
        f"https://{LOOPBACK}:{edge_assets.APISIX_TLS_PORT};",
    )
    assets["antibot-nginx.conf"] = _replace(
        edge_nginx,
        f"public-entry:{edge_assets.APISIX_TLS_PORT} $http_authorization;",
        f"{LOOPBACK}:{edge_assets.APISIX_TLS_PORT} $http_authorization;",
    )
    # Supply the actual cluster networks to the fail-closed identity adapter.
    # The native profile still supplies its TLS and quota settings.
    identity_config = replace(
        config,
        network_subnets={
            str(i): cidr for i, cidr in enumerate(internal_cidrs)
        },
    )
    routes["routes"] = edge_assets.render_apisix_routes(identity_config)
    for route in routes["routes"]:
        route["upstream"]["nodes"] = {"web-nginx:8081": 1}
    assets["apisix.yaml"] = edge_assets.asset_json(routes) + "#END\n"
    return assets


def _gateway_settings(config):
    network = native_gateway_network(config.native_gateway_subnet)
    serial = tls.certificate_serial(
        config.native_gateway_tls / "public-entry.pem"
    )
    active = edge_assets.gateway_routes(
        "web", native_public={"subnet": str(network), "apisix_serial": serial}
    )
    active = _replace(
        active, f"listen {network[2]}:8081 ssl;", "listen 8081 ssl;"
    )
    active = _replace(
        active,
        f"        listen {edge_assets.PRIVATE_LISTENER_ALIAS}:8080;\n",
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
    aof = redis_session_assets.AOF_DIR
    manifest = redis_session_assets.AOF_MANIFEST
    initial_log = redis_session_assets.AOF_INITIAL_LOG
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
    return redis_session_assets.START.replace(
        "umask 077\n", "umask 077\n" + bootstrap, 1
    )


def render(
    config,
    *,
    dns_service_ip,
    internal_cidrs,
    office_peer=None,
    client_fingerprints=None,
    country_collector=None,
):
    """Render settings from a validated profile, with optional office mTLS."""
    if (
        (
            office_peer is None
            and config.public_origin not in (ORIGIN, CPU_ORIGIN)
        )
        or not config.native_gateway_subnet
        or config.edge_tls_subnet
        or not config.antibot_enabled
        or (office_peer is None and not config.trusted_proxy_cidrs)
        or (office_peer is None and client_fingerprints is not None)
        or not internal_cidrs
    ):
        raise ValueError("k3s_native_shadow_profile_required")
    dns = str(IPv4Address(dns_service_ip))
    networks = tuple(str(ip_network(cidr)) for cidr in internal_cidrs)
    office = {}
    if office_peer is not None:
        if config.public_origin == CPU_ORIGIN:
            raise ValueError("k3s_office_requires_product_profile")
        origin = edge_tls_assets.render_origin(
            config.public_origin,
            office_peer,
            client_fingerprints,
            LOOPBACK,
            8080,
        )
        office["officeOriginSettings"] = {
            "nginx.conf": origin.decode("utf-8"),
            "client-fingerprint.js": edge_tls_assets.origin_script().decode(
                "utf-8"
            ),
        }
        config = replace(config, trusted_proxy_cidrs=(f"{LOOPBACK}/32",))
    entry = _edge_assets(config, networks, dns)
    if office:
        nginx = _replace(
            entry["antibot-nginx.conf"],
            "listen 8080;",
            f"listen {LOOPBACK}:8080;",
        )
        entry["antibot-nginx.conf"] = _replace(
            nginx,
            "geo $realip_remote_addr $entry_audit_peer {\n"
            "        default 0;\n",
            "geo $realip_remote_addr $entry_audit_peer {\n"
            f"        default 0;\n        {LOOPBACK}/32 1;\n",
        )
    if country_collector is not None:
        entry["antibot-nginx.conf"] = enable_country_observations(
            entry["antibot-nginx.conf"], country_collector
        )
    return {
        **office,
        "entrySettings": entry,
        "gatewaySettings": _gateway_settings(config),
        "sessionsSettings": {
            "start.sh": (
                _fixture_session_start()
                if config.public_origin == CPU_ORIGIN
                else redis_session_assets.START
            ),
            "redis.conf": redis_session_assets.CONFIG,
        },
    }
