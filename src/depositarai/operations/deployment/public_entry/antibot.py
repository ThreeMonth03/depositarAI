"""Browser challenges before the public gateway; no runtime mutation.

The HTTP entry rejects missing challenges as JSON on expensive APIs. Only GET
/verify renders HTML; successful verification returns home, never replays a
POST.
"""

from __future__ import annotations

import hashlib
import ipaddress
from collections.abc import Sequence
from urllib.parse import urlsplit

from depositarai.operations.deployment import proxy_tls_config, tls
from depositarai.operations.shared.paths import repository_root

from .policy import (
    FILE_LIMIT,
    MAINTENANCE_CODE,
    MAINTENANCE_MARKER,
    MODE_OPEN_FILE,
    POST_ONLY_APIS,
)

ASSET_ROOT = repository_root() / "deploy/config/public-entry/antibot"
POLICY = ASSET_ROOT / "policy.json"


def _replace_directive(
    nginx: str, old: str, new: str, *, required: bool = True
):
    if required and nginx.count(old) != 1:
        raise ValueError("k3s_asset_contract_changed")
    return nginx.replace(old, new)


def _mtls_gateway(nginx: str, host: str, *, required: bool):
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


def _abuse_assets(networks: Sequence[str]):
    base = (proxy_tls_config.ASSETS / proxy_tls_config.ABUSE_SCRIPT).read_text(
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
    public_origin: str,
    proxy_sources: Sequence[str],
    *,
    mode_enabled: bool,
    audit_peer: str | None = None,
    abuse_allowlist: Sequence[str] = (),
    observability_access: bool = False,
    mtls_gateway: str | None = None,
    dns_resolver: str | None = None,
    title: str = "depositar AI",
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
        "FILE_RATE": str(FILE_LIMIT["rate"]),
        "FILE_BURST": str(FILE_LIMIT["burst"]),
        "POST_ONLY": "|".join(POST_ONLY_APIS),
        "TRUSTED_PROXIES": trusted,
        "AUDIT_PEER": f"        {audit_peer} 1;" if audit_peer else "",
        "ABUSE": proxy_tls_config.abuse_config().replace(
            "@ABUSE_SCRIPT@", "/etc/nginx/abuse.js"
        ),
        "ABUSE_CONTROL": abuse_config,
        "ACCESS_LOG": (
            "    access_log /dev/stdout abuse_traffic if=$abuse_keep;"
            if observability_access
            else ""
        ),
        "MODE_OPEN": MODE_OPEN_FILE if mode_enabled else "",
        "MAINTENANCE_CODE": MAINTENANCE_CODE,
        "MAINTENANCE_HTML": proxy_tls_config.status_page(
            title=title,
            zh_title="搜尋服務維護中",
            en_title="Search is down for maintenance",
            zh_message="請稍後重新載入此頁。",
            en_message="Please reload this page later.",
            marker=MAINTENANCE_MARKER.decode("ascii"),
        ),
        "VERIFICATION_HTML": proxy_tls_config.status_page(
            title=title,
            zh_title="目前無法驗證瀏覽器",
            en_title="We can’t verify your browser at the moment",
            zh_message="搜尋前必須先驗證瀏覽器，但驗證服務目前無法使用。"
            "請過幾分鐘再重新載入此頁。",
            en_message="You need this check before you can search. "
            "Please reload this page in a few minutes.",
        ),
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
