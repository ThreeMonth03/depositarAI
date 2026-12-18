"""Render private ConfigMap data for k3s ingress and sessions."""

import re
from dataclasses import dataclass, replace
from ipaddress import IPv4Address, ip_network
from pathlib import Path
from typing import Protocol

from search.operations.deployment import (
    edge_assets,
    edge_tls_assets,
    redis_session_assets,
    tls,
)
from search.operations.deployment.public_entry.antibot import (
    render_challenge_assets,
)
from search.operations.deployment.public_entry.policy import (
    EntryQuotas,
    normalize_trusted_proxies,
)

ORIGIN = "https://depositarai.test"
CPU_ORIGIN = f"{ORIGIN}:30443"
LOOPBACK = "127.0.0.1"


@dataclass(frozen=True)
class K3sEntryPolicy:
    """Ingress inputs for the cluster, with validated public-entry quotas."""

    public_origin: str
    tls_directory: Path
    trusted_proxy_cidrs: tuple[str, ...] = ()
    quotas: EntryQuotas = EntryQuotas()
    abuse_allowlist: tuple[str, ...] = ()
    observability_access: bool = False


class K3sEntryPolicySource(Protocol):
    def to_k3s_policy(self) -> K3sEntryPolicy: ...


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


def _entry_settings(policy, internal_cidrs, dns, *, office):
    routes = edge_assets.render_policy_routes(
        policy.quotas,
        public_origin=policy.public_origin,
        trusted_networks=(*policy.trusted_proxy_cidrs, *internal_cidrs),
        website=f"web-nginx:{edge_assets.PUBLIC_GATEWAY_PORT}",
        gateway_tls=True,
    )
    assets, _, _ = edge_assets.render_apisix_config(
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
            policy.trusted_proxy_cidrs,
            abuse_allowlist=policy.abuse_allowlist,
            observability_access=policy.observability_access,
            mode_enabled=bool(policy.quotas.tightened_quotas),
            mtls_gateway=LOOPBACK,
            dns_resolver=dns,
            listen_address=LOOPBACK if office else None,
        )
    )
    return assets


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
    config: K3sEntryPolicy | K3sEntryPolicySource,
    *,
    dns_service_ip,
    internal_cidrs,
    office_peer=None,
    client_fingerprints=None,
    country_collector=None,
):
    """Render ConfigMap data from a k3s ingress policy and cluster inputs."""
    policy = (
        config
        if isinstance(config, K3sEntryPolicy)
        else config.to_k3s_policy()
    )
    if (
        (
            office_peer is None
            and policy.public_origin not in (ORIGIN, CPU_ORIGIN)
        )
        or (office_peer is None and not policy.trusted_proxy_cidrs)
        or (office_peer is None and client_fingerprints is not None)
        or not internal_cidrs
    ):
        raise ValueError("k3s_native_shadow_profile_required")
    dns = str(IPv4Address(dns_service_ip))
    networks = tuple(str(ip_network(cidr)) for cidr in internal_cidrs)
    office = {}
    if office_peer is not None:
        if policy.public_origin == CPU_ORIGIN:
            raise ValueError("k3s_office_requires_product_profile")
        origin = edge_tls_assets.render_origin(
            policy.public_origin,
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
        proxies = (f"{LOOPBACK}/32",)
    else:
        proxies = normalize_trusted_proxies(
            list(policy.trusted_proxy_cidrs), narrow=True
        )
    policy = replace(policy, trusted_proxy_cidrs=proxies)
    entry = _entry_settings(policy, networks, dns, office=bool(office))
    if office:
        entry["antibot-nginx.conf"] = _replace(
            entry["antibot-nginx.conf"],
            "geo $realip_remote_addr $entry_audit_peer {\n"
            "        default 0;\n",
            "geo $realip_remote_addr $entry_audit_peer {\n"
            f"        default 0;\n        {LOOPBACK}/32 1;\n",
        )
    if country_collector is not None:
        entry["antibot-nginx.conf"] = enable_country_observations(
            entry["antibot-nginx.conf"], country_collector
        )
    cpu = policy.public_origin == CPU_ORIGIN
    gateway = edge_assets.render_cluster_gateway(
        tls.certificate_serial(policy.tls_directory / "public-entry.pem"),
        cpu_fixture=cpu,
    )
    return {
        **office,
        "entrySettings": entry,
        "gatewaySettings": {"active.conf": gateway},
        "sessionsSettings": {
            "start.sh": _fixture_session_start()
            if cpu
            else redis_session_assets.START,
            "redis.conf": redis_session_assets.CONFIG,
        },
    }
