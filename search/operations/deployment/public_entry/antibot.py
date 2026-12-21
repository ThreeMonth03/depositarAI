"""Browser challenges before the public gateway; no runtime mutation.

The HTTP entry rejects missing challenges as JSON on expensive APIs. Only GET
/verify renders HTML; successful verification returns home, never replays a
POST.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from urllib.parse import urlsplit

from search.operations.deployment import edge_tls_assets, tls
from search.operations.shared.paths import repository_root
from search.serialization import canonical_json, strict_json

from .policy import MAINTENANCE_CODE, MAINTENANCE_MARKER, MODE_OPEN_FILE
from .quota import REDIS

ASSET_ROOT = repository_root() / "deploy/config/public-entry/antibot"
NETWORK = "antibot-gateway"
INGRESS = "public-ingress"
POLICY = ASSET_ROOT / "policy.json"


def challenge_store_secret(password):
    """Build the private Secret data for the office edge's shared store."""
    if not re.fullmatch(r"[0-9a-f]{64}", password):
        raise ValueError("anubis_redis_password_invalid")
    policy = strict_json(POLICY.read_bytes())
    authority = f"{REDIS['redis_host']}:{REDIS['redis_port']}"
    policy["store"] = {
        "backend": "valkey",
        "parameters": {"url": f"redis://anubis:{password}@{authority}/0"},
    }
    return {
        "antibot-redis-password": password,
        "antibot-policy.yaml": canonical_json(policy).decode("utf-8"),
    }


def pinned_edge(subnet):
    """Return the dynamic range and the edge's fixed address in ``subnet``.

    The gateway trusts the edge's address, which nginx would otherwise
    resolve once at start and keep after the edge restarts elsewhere.
    Other containers draw from the lower half, so the last host address
    stays free for the edge.
    """
    network = ipaddress.ip_network(subnet, strict=True)
    lower = next(network.subnets(prefixlen_diff=1))
    return str(lower), str(network.broadcast_address - 1)


def _replace_directive(nginx, old, new, *, required=True):
    if required and nginx.count(old) != 1:
        raise ValueError("k3s_asset_contract_changed")
    return nginx.replace(old, new)


def _mtls_gateway(nginx, host, *, required):
    # Anubis listens within the edge sandbox.
    nginx = nginx.replace("http://antibot:8923", "http://127.0.0.1:8923")
    # Authenticate both ends of the hop to APISIX.
    mount = tls.MOUNT_ROOT
    nginx = _replace_directive(
        nginx,
        "set $gateway http://public-entry:9080;",
        f"""set $gateway https://{host}:9443;
        proxy_ssl_certificate {mount}/public-edge.pem;
        proxy_ssl_certificate_key {mount}/public-edge.key;
        proxy_ssl_trusted_certificate {mount}/ca.pem;
        proxy_ssl_name public-entry;
        proxy_ssl_server_name on;
        proxy_ssl_verify on;""",
        required=required,
    )
    return _replace_directive(
        nginx,
        "public-entry:9443 $http_authorization;",
        f"{host}:9443 $http_authorization;",
        required=required,
    )


def _abuse_assets(networks):
    base = (edge_tls_assets.ASSETS / edge_tls_assets.ABUSE_SCRIPT).read_text(
        encoding="utf-8"
    )
    policy = (ASSET_ROOT / "abuse-control.js").read_text(encoding="utf-8")
    source = (
        base.removesuffix("export default { source };\n")
        + policy
        + "\nexport default { source, blocked, record, sampled, subject, "
        "publishCounts };\n"
    )
    template = (ASSET_ROOT / "abuse-control.conf.template").read_text(
        encoding="utf-8"
    )
    for cidr in networks:
        if "%" in cidr:
            raise ValueError("public_entry_abuse_allowlist")
        ipaddress.ip_network(cidr, strict=True)
    allow = "\n".join(f"        {cidr} 1;" for cidr in networks)
    # Include the code digest in a route asset checked by gateway preflight.
    rendered = template.replace(
        "@@POLICY_DIGEST@@", hashlib.sha256(source.encode()).hexdigest()
    ).replace("@@ABUSE_ALLOWLIST@@", allow)
    return source, rendered


def render_challenge_assets(
    public_origin,
    proxy_sources,
    *,
    audit_peer=None,
    abuse_allowlist=(),
    observability_access=False,
    mode_enabled=False,
    mtls_gateway=None,
    dns_resolver=None,
):
    """Render Anubis and edge policy for the supplied ingress transport."""
    origin = urlsplit(public_origin)
    if audit_peer is not None:
        ipaddress.ip_network(audit_peer, strict=True)
    for cidr in proxy_sources:
        # Never interpolate unparsed configuration into nginx directives.
        ipaddress.ip_network(cidr, strict=True)
    trusted = "\n".join(
        "    set_real_ip_from " + cidr + ";" for cidr in proxy_sources
    )
    template = (ASSET_ROOT / "nginx.conf.template").read_text(encoding="utf-8")
    abuse_source, abuse_config = _abuse_assets(abuse_allowlist)
    for key, value in {
        "HOST": origin.hostname,
        "AUTHORITY": origin.netloc,
        "PORT": str(origin.port or 443),
        "TRUSTED_PROXIES": trusted,
        "AUDIT_PEER": f"        {audit_peer} 1;" if audit_peer else "",
        "ABUSE": (edge_tls_assets.ASSETS / "abuse.conf")
        .read_text(encoding="utf-8")
        .replace("@ABUSE_SCRIPT@", "/etc/nginx/abuse.js"),
        "ABUSE_CONTROL": abuse_config,
        "ACCESS_LOG": (
            "    access_log /dev/stdout abuse_traffic if=$abuse_keep;"
            if observability_access
            else ""
        ),
        "MODE_OPEN": MODE_OPEN_FILE if mode_enabled else "",
        "MAINTENANCE_CODE": MAINTENANCE_CODE,
        "MAINTENANCE_MARKER": MAINTENANCE_MARKER.decode("ascii"),
    }.items():
        template = template.replace("@@" + key + "@@", value)
    policy = POLICY.read_text(encoding="utf-8")
    # Older operators compare the rendered nginx config during prepare-gateway.
    # Bind the policy to that asset so they also detect policy-only changes.
    policy_hash = hashlib.sha256(policy.encode("utf-8")).hexdigest()
    template = f"# Anubis policy SHA-256: {policy_hash}\n{template}"
    if mtls_gateway is not None:
        template = _mtls_gateway(
            template, mtls_gateway, required=dns_resolver is not None
        )
    if dns_resolver is not None:
        template = _replace_directive(
            template, "resolver 127.0.0.11 ", f"resolver {dns_resolver} "
        )
    return {
        "antibot-nginx.conf": template,
        "antibot-errors.conf": (ASSET_ROOT / "errors.conf").read_text(
            encoding="utf-8"
        ),
        "antibot-request.js": (ASSET_ROOT / "request.js").read_text(
            encoding="utf-8"
        ),
        "antibot-policy.yaml": policy,
        "abuse.js": abuse_source,
    }
