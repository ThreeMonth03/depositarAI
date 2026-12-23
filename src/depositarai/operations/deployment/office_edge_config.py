"""Render the office VM HTTPS listener and its maintenance responses."""

import re
from ipaddress import IPv4Network

from depositarai.operations.deployment import edge_tls_assets as tls
from depositarai.operations.deployment.public_entry import modes

VM_MAINTENANCE_FILE = "maintenance"
VM_MAINTENANCE_HEADER = "X-DepositAR-Maintenance"


class VMClientAllowlistError(ValueError):
    code = "edge_tls_vm_client_allowlist_invalid"

    def __init__(self):
        super().__init__(self.code)


def _vm_client_access(cidrs):
    if not isinstance(cidrs, (list, tuple)) or not cidrs:
        raise VMClientAllowlistError()
    rules = []
    for cidr in cidrs:
        if not isinstance(cidr, str):
            raise VMClientAllowlistError()
        try:
            network = IPv4Network(cidr)
        except ValueError:
            raise VMClientAllowlistError() from None
        if network.prefixlen == 0 or str(network) != cidr:
            raise VMClientAllowlistError()
        rules.append(f"\n        allow {network};")
    return "".join(rules) + "\n        deny all;"


def _vm_status_page(
    source, *, zh_title, en_title, zh_message, en_message, marker=""
):
    fields = {
        "ZH_TITLE": zh_title,
        "EN_TITLE": en_title,
        "ZH_MESSAGE": zh_message,
        "EN_MESSAGE": en_message,
        "MAIN_ATTRIBUTES": f" {marker}" if marker else "",
    }
    return re.sub(r"@([A-Z_]+)@", lambda m: fields[m[1]], source).replace(
        "'", "\\'"
    )


def render_vm(
    public_origin,
    origin_name,
    origin_address,
    origin_port,
    *,
    transport=tls.DIRECT,
    vm_bind_address=None,
    client_cidrs=(),
    hsts=True,
):
    origin_address = tls.transport_address(transport, origin_address)
    authority_parts = tls.public_authority(public_origin)
    if transport == tls.SSH_REVERSE:
        _, _, port = authority_parts
        listen = f"{tls.ipv4(vm_bind_address)}:{port}"
    else:
        if vm_bind_address is not None:
            raise ValueError("edge_tls_vm_bind_requires_ssh_reverse")
        listen = str(tls.PORT)
    page = (
        (tls.ASSETS / "maintenance.html").read_text(encoding="utf-8").rstrip()
    )
    return tls.render_proxy(
        ("vm", tls.ASSETS / "vm.conf.template"),
        authority_parts,
        "$proxy_protocol_addr",
        listen,
        tls.ConnectionBudget(),
        client_access=_vm_client_access(client_cidrs),
        hsts=hsts,
        VM_MAINTENANCE_PATH=f"{tls.DIRECTORY}/{VM_MAINTENANCE_FILE}",
        VM_MAINTENANCE_HEADER=VM_MAINTENANCE_HEADER,
        VM_MAINTENANCE_CODE=modes.MAINTENANCE_CODE,
        VM_MAINTENANCE_HTML=_vm_status_page(
            page,
            zh_title="服務維護中",
            en_title="Service maintenance",
            zh_message="$vm_maintenance_zh",
            en_message="$vm_maintenance_en",
            marker=modes.MAINTENANCE_MARKER.decode("ascii"),
        ),
        VM_OUTAGE_HTML=_vm_status_page(
            page,
            zh_title="服務暫時無法使用",
            en_title="Service temporarily unavailable",
            zh_message="請稍後再試。",
            en_message="Please try again shortly.",
        ),
        ORIGIN_NAME=tls.dns_name(origin_name),
        ORIGIN=f"{origin_address}:{tls.port_number(origin_port)}",
    )
