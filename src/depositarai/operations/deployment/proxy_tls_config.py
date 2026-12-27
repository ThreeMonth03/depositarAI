"""Render HTTPS proxy assets for the machine in front and the site host."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlsplit

from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import canonical_json

ASSETS = repository_root() / "deploy/edge-tls"
PORT = 8443
DIRECTORY = "/run/edge-tls"
FINGERPRINT_SCRIPT = "client-fingerprint.js"
ABUSE_SCRIPT = "abuse.js"
DIRECT = "direct"
SSH_REVERSE = "ssh-reverse"
TRANSPORTS = (DIRECT, SSH_REVERSE)
LOOPBACK = "127.0.0.1"
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
ORIGIN_SETTINGS = b"# origin settings "
# The website server accepts 32 concurrent connections. The HTTP entry waits
# up to 130 seconds for an upstream response.
GATEWAY_CONNECTIONS = 32
GATEWAY_READ_SECONDS = 130
# The 512 MiB edge limit budgets 96 KiB per connection and leaves 128 MiB
# for worker overhead and transient work. Four sockets per proxied visitor
# still leave 2048 worker connections available.
FIRST_HOP_CONNECTIONS = 4096
FIRST_HOP_WORKER_CONNECTIONS = 18432


class ConnectionBudgetError(ValueError):
    code = "edge_tls_connection_budget_invalid"

    def __init__(self):
        super().__init__(self.code)


@dataclass(frozen=True)
class ConnectionBudget:
    peer: int | None = 16
    total: int = FIRST_HOP_CONNECTIONS
    idle: int = 150
    upstream_read: int = 140

    @property
    def worker_connections(self):
        return 256 if self.peer is None else FIRST_HOP_WORKER_CONNECTIONS

    def verify(self):
        total_limit = 56 if self.peer is None else FIRST_HOP_CONNECTIONS
        if not (
            GATEWAY_CONNECTIONS <= self.total <= total_limit
            and (self.peer is None or 12 <= self.peer < self.total)
            and self.upstream_read >= GATEWAY_READ_SECONDS
            and self.upstream_read + 10 <= self.idle <= 300
        ):
            raise ConnectionBudgetError()


def _stream(
    role: str, listen: str, budget: ConnectionBudget, client_access: str
):
    budget.verify()
    source = (ASSETS / "stream.conf.template").read_text(encoding="utf-8")
    fields = {
        "ROLE": role,
        "LISTEN": listen,
        "CLIENT_ACCESS": client_access,
        "TOTAL": str(budget.total),
        "IDLE": str(budget.idle),
        "PEER_ZONE": (
            f"limit_conn_zone $binary_remote_addr zone={role}_peer:1m;"
        ),
        "PEER_LIMIT": f"limit_conn {role}_peer {budget.peer};",
    }
    if budget.peer is None:
        source = source.replace("    @PEER_ZONE@\n", "")
        source = source.replace("        @PEER_LIMIT@\n", "")
    return re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source).rstrip()


def html_value(value: str):
    """Escape text for HTML inside an nginx string and its placeholders."""
    return (
        escape(value)
        .replace("$", "&#36;")
        .replace("\\", "&#92;")
        .replace("@", "&#64;")
    )


# The entry is closed, and nobody can say until when.
UNAVAILABLE = {
    "zh_title": "搜尋服務暫時無法使用",
    "en_title": "Search is temporarily unavailable",
    "zh_message": "目前還不確定何時會恢復，請稍後再試。",
    "en_message": "We don’t know yet when it will be back. "
    "Please try again later.",
}


def status_page(
    *,
    zh_title: str,
    en_title: str,
    zh_message: str,
    en_message: str,
    marker: str = "",
    title: str = "depositar AI",
):
    """Return the page of an outage as text for a quoted string in nginx."""
    source = (ASSETS / "maintenance.html").read_text(encoding="utf-8")
    fields = {
        "SITE_TITLE": html_value(title),
        "ZH_TITLE": zh_title,
        "EN_TITLE": en_title,
        "ZH_MESSAGE": zh_message,
        "EN_MESSAGE": en_message,
        "MAIN_ATTRIBUTES": f" {marker}" if marker else "",
    }
    page = re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source.rstrip())
    return page.replace("'", "\\'")


def dns_name(value: str | None):
    if (
        type(value) is not str
        or len(value) > 253
        or "." not in value
        or not all(DNS_LABEL.fullmatch(label) for label in value.split("."))
        or value.rsplit(".", 1)[-1].isdigit()
    ):
        raise ValueError("edge_tls_name_invalid")
    return value


def public_authority(value: str):
    if type(value) is not str:
        raise ValueError("edge_tls_origin_invalid")
    parsed = urlsplit(value)
    host = dns_name(parsed.hostname)
    port = parsed.port or 443
    authority = host if port == 443 else f"{host}:{port}"
    if parsed.port == 0 or value != "https://" + authority:
        raise ValueError("edge_tls_origin_invalid")
    return host, authority, port


def ipv4(value: str | None, *, allow_unspecified: bool = False):
    if type(value) is not str:
        raise ValueError("edge_tls_address_invalid")
    address = IPv4Address(value)
    if (
        (address.is_unspecified and not allow_unspecified)
        or address.is_multicast
        or address.is_reserved
    ):
        raise ValueError("edge_tls_address_invalid")
    return str(address)


def client_fingerprints(values: list[str]):
    if (
        type(values) is not list
        or not 1 <= len(values) <= 2
        or not all(
            type(value) is str and FINGERPRINT.fullmatch(value)
            for value in values
        )
        or len(set(values)) != len(values)
    ):
        raise ValueError("edge_tls_client_fingerprint_invalid")
    return values


def port_number(value: int):
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError("edge_tls_port_invalid")
    return value


def transport_address(transport: str, address: str):
    if transport not in TRANSPORTS:
        raise ValueError("edge_tls_transport_invalid")
    address = ipv4(address)
    if transport == SSH_REVERSE and address != LOOPBACK:
        raise ValueError("edge_tls_loopback_required")
    return address


def with_audit_routes(template: str):
    """Embed the map that nginx in the cluster uses too."""
    routes = repository_root() / "deploy/config/web-nginx/audit-route.conf"
    return template.replace(
        "@AUDIT_ROUTES@", routes.read_text(encoding="utf-8").rstrip()
    )


def abuse_config():
    return with_audit_routes(
        (ASSETS / "abuse.conf").read_text(encoding="utf-8")
    )


def render_proxy(
    template: tuple[str, Path],
    authority_parts: tuple[str, str, int],
    client_address: str,
    listen: str,
    budget: ConnectionBudget,
    *,
    hsts: bool = False,
    proxy_request_id: str = "$audit_id",
    client_access: str = "",
    **variables: str,
):
    role, source_path = template
    host, authority, port = authority_parts
    fragments = {
        name: (ASSETS / f"{name.lower()}.conf").read_text().rstrip()
        for name in ("COMMON", "HTTP", "PROXY")
    }
    fragments["HTTP"] = fragments["HTTP"].replace(
        "@ABUSE@", abuse_config().rstrip()
    )
    fields = {
        **variables,
        **fragments,
        "HOST": host,
        "AUTHORITY": authority,
        "PUBLIC_PORT": str(port),
        "CLIENT_ADDRESS": client_address,
        "PROXY_REQUEST_ID": proxy_request_id,
        "WORKER_CONNECTIONS": str(budget.worker_connections),
        "STREAM": _stream(role, listen, budget, client_access),
        "UPSTREAM_READ": str(budget.upstream_read),
        "CLIENT_TIMEOUT": "5s" if role == "origin" else "10s",
        "LIFETIME_LIMITS": (
            ""
            if role == "origin"
            else "keepalive_time 2m;\nlingering_time 5s;\n"
        ),
        "HSTS": "max-age=86400" if hsts else "",
        "ABUSE_SCRIPT": (
            f"{DIRECTORY}/{FINGERPRINT_SCRIPT}"
            if role == "origin"
            else f"/etc/nginx/{ABUSE_SCRIPT}"
        ),
    }
    source = source_path.read_text(encoding="utf-8")
    source = re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source)
    return re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source).encode()


def origin_script():
    """Seal both handlers in the original, rollback-compatible asset set."""
    abuse = (ASSETS / ABUSE_SCRIPT).read_text(encoding="utf-8")
    fingerprint = (ASSETS / FINGERPRINT_SCRIPT).read_text(encoding="utf-8")
    return (
        abuse.removesuffix("export default { source };\n")
        + fingerprint.replace(
            "export default { sha256 };", "export default { sha256, source };"
        )
    ).encode()


def render_origin(
    public_origin: str,
    front_machine_address: str,
    fingerprints: list[str],
    entry_address: str,
    entry_port: int,
    *,
    entry_dns_resolver: str | None = None,
):
    client_fingerprints(fingerprints)
    settings = {
        "public_origin": public_origin,
        # Keep the source address under the key read from installed settings.
        "vm_address": front_machine_address,
        "fingerprints": fingerprints,
        "entry_address": entry_address,
        "entry_port": entry_port,
    }
    entry_proxy = _origin_upstream(
        entry_address, port_number(entry_port), entry_dns_resolver
    )
    return (
        ORIGIN_SETTINGS
        + canonical_json(settings)
        + render_proxy(
            ("origin", ASSETS / "origin.conf.template"),
            public_authority(public_origin),
            "$origin_client_address",
            str(PORT),
            ConnectionBudget(peer=None, total=48, upstream_read=135),
            VM_SOURCE=ipv4(front_machine_address) + "/32",
            APPROVED_FINGERPRINTS="\n        ".join(
                f'"{value}" 1;' for value in fingerprints
            ),
            ENTRY_PROXY=entry_proxy,
        )
    )


def _origin_upstream(address: str, port: int, resolver: str | None):
    if resolver is None:
        return f"proxy_pass http://{ipv4(address)}:{port};"
    # The listener uses $office_edge for the public-edge Service address.
    return f"""resolver {ipv4(resolver)} valid=10s ipv6=off;
            resolver_timeout 3s;
            set $office_edge {dns_name(address)}:{port};
            proxy_ssl_certificate /run/edge-tls/office-origin-hop.pem;
            proxy_ssl_certificate_key /run/edge-tls/office-origin-hop.key;
            proxy_ssl_trusted_certificate /run/edge-tls/office-hop-ca.pem;
            proxy_ssl_name public-edge-hop;
            proxy_ssl_server_name on;
            proxy_ssl_verify on;
            proxy_pass https://$office_edge;"""
