"""Render private ConfigMap data for k3s ingress and sessions."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from ipaddress import IPv4Address, ip_network
from pathlib import Path

from depositarai.operations.deployment import (
    gateway_config,
    proxy_tls_config,
    session_redis_config,
    tls,
)
from depositarai.operations.deployment.public_entry.antibot import (
    render_challenge_assets,
)
from depositarai.operations.deployment.public_entry.policy import EntryQuotas

LOOPBACK = "127.0.0.1"
# The listener (office-origin) forwards to public-edge over mutual TLS.
ENTRY_HOP_PORT = 9444


@dataclass(frozen=True)
class K3sEntryPolicy:
    """Ingress inputs for the cluster, with validated public-entry quotas."""

    public_origin: str
    tls_directory: Path
    quotas: EntryQuotas = EntryQuotas()
    abuse_allowlist: tuple[str, ...] = ()
    observability_access: bool = False
    title: str = "depositar AI"


def _replace(text: str, old: str, new: str):
    if text.count(old) != 1:
        raise ValueError("k3s_asset_contract_changed")
    return text.replace(old, new, 1)


def enable_country_observations(nginx: str, collector: str):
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


def _entry_settings(
    policy: K3sEntryPolicy, internal_cidrs: Sequence[str], dns: str
):
    routes = gateway_config.render_policy_routes(
        policy.quotas,
        public_origin=policy.public_origin,
        trusted_networks=(f"{LOOPBACK}/32", *internal_cidrs),
        website=f"web-nginx:{gateway_config.PUBLIC_GATEWAY_PORT}",
        gateway_tls=True,
    )
    assets = gateway_config.render_apisix_config(
        routes,
        edge_peer=LOOPBACK,
        tls_client_serial=tls.certificate_serial(
            policy.tls_directory / "public-edge.pem"
        ),
        tls_address=LOOPBACK,
        dns=dns,
    )
    assets.update(
        render_challenge_assets(
            policy.public_origin,
            (),
            abuse_allowlist=policy.abuse_allowlist,
            observability_access=policy.observability_access,
            # The chart always mounts the switch, even with one set of quotas.
            mode_enabled=True,
            mtls_gateway=LOOPBACK,
            dns_resolver=dns,
            title=policy.title,
        )
    )
    audit_peers = "".join(f"        {cidr} 1;\n" for cidr in internal_cidrs)
    assets["antibot-nginx.conf"] = _replace(
        _entry_hop_listener(assets["antibot-nginx.conf"], internal_cidrs),
        "geo $realip_remote_addr $entry_audit_peer {\n        default 0;\n",
        "geo $realip_remote_addr $entry_audit_peer {\n        default 0;\n"
        + audit_peers,
    )
    return assets


def _entry_hop_listener(nginx: str, networks: Sequence[str]):
    first = "    server {\n        listen 8080;\n"
    _, server, body = nginx.rpartition(first)
    if not server or not body.endswith("    }\n}\n"):
        raise ValueError("k3s_asset_contract_changed")
    mount = tls.MOUNT_ROOT
    trust = "".join(f"        set_real_ip_from {cidr};\n" for cidr in networks)
    listener = f"""    server {{
        listen {ENTRY_HOP_PORT} ssl;
        ssl_certificate {mount}/public-edge-hop.pem;
        ssl_certificate_key {mount}/public-edge-hop.key;
        ssl_client_certificate {mount}/office-hop-ca.pem;
        ssl_verify_client on;
{trust}"""
    return nginx.removesuffix("}\n") + listener + body


def render(
    policy: K3sEntryPolicy,
    *,
    dns_service_ip: str,
    internal_cidrs: Sequence[str],
    front_machine_peer: str,
    client_fingerprints: list[str],
    country_collector: str | None = None,
    namespace: str = "depositarai",
):
    """Render ConfigMap data for the machine in front using the Pod CIDRs."""
    if not internal_cidrs:
        raise ValueError("k3s_pod_network_required")
    dns = str(IPv4Address(dns_service_ip))
    networks = tuple(sorted(str(ip_network(cidr)) for cidr in internal_cidrs))
    origin = proxy_tls_config.render_origin(
        policy.public_origin,
        front_machine_peer,
        client_fingerprints,
        f"public-edge.{namespace}.svc.cluster.local",
        ENTRY_HOP_PORT,
        entry_dns_resolver=dns,
    )
    entry = _entry_settings(policy, networks, dns)
    if country_collector is not None:
        entry["antibot-nginx.conf"] = enable_country_observations(
            entry["antibot-nginx.conf"], country_collector
        )
    return {
        "officeOriginSettings": {
            "nginx.conf": origin.decode("utf-8"),
            "client-fingerprint.js": proxy_tls_config.origin_script().decode(
                "utf-8"
            ),
        },
        "entrySettings": entry,
        **render_inner(policy.tls_directory / "public-entry.pem"),
    }


def render_inner(certificate: Path | str):
    """Render what a site without a machine in front needs too."""
    serial = tls.certificate_serial(certificate)
    return {
        "gatewaySettings": {
            "active.conf": gateway_config.render_cluster_gateway(serial)
        },
        "sessionsSettings": {
            "start.sh": session_redis_config.START,
            "redis.conf": session_redis_config.CONFIG,
        },
    }
