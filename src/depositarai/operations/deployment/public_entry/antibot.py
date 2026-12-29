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
    *,
    dns_resolver: str,
    abuse_allowlist: Sequence[str] = (),
    observability_access: bool = False,
    title: str = "depositar AI",
):
    """Render Anubis and edge policy for the supplied ingress transport."""
    origin = urlsplit(public_origin)
    template = (ASSET_ROOT / "nginx.conf.template").read_text(encoding="utf-8")
    abuse_source, abuse_config = _abuse_assets(abuse_allowlist)
    for key, value in {
        "HOST": origin.hostname,
        "AUTHORITY": origin.netloc,
        "PORT": str(origin.port or 443),
        "FILE_RATE": str(FILE_LIMIT["rate"]),
        "FILE_BURST": str(FILE_LIMIT["burst"]),
        "POST_ONLY": "|".join(POST_ONLY_APIS),
        "DNS": str(ipaddress.IPv4Address(dns_resolver)),
        "TLS": tls.MOUNT_ROOT,
        "ABUSE": proxy_tls_config.abuse_config().replace(
            "@ABUSE_SCRIPT@", "/etc/nginx/abuse.js"
        ),
        "ABUSE_CONTROL": abuse_config,
        "ACCESS_LOG": (
            "    access_log /dev/stdout abuse_traffic if=$abuse_keep;"
            if observability_access
            else ""
        ),
        "MODE_OPEN": MODE_OPEN_FILE,
        "MAINTENANCE_CODE": MAINTENANCE_CODE,
        "MAINTENANCE_HTML": proxy_tls_config.status_page(
            title=title,
            marker=MAINTENANCE_MARKER.decode("ascii"),
            **proxy_tls_config.UNAVAILABLE,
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
