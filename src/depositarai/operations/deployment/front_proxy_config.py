"""Render the machine in front HTTPS listener and its maintenance responses."""

from __future__ import annotations

from collections.abc import Sequence
from ipaddress import IPv4Network

from depositarai.operations.deployment import proxy_tls_config as tls
from depositarai.operations.deployment.public_entry import policy

# The front proxy serves its maintenance page while this file exists.
# The nginx template and the maintenance header keep the VM names.
VM_MAINTENANCE_FILE = "maintenance"
VM_MAINTENANCE_HEADER = "X-DepositAR-Maintenance"


class OptionError(ValueError):
    """An option of the command that the operator has to correct."""


class ClientAllowlistError(OptionError):
    def __init__(self):
        super().__init__(
            "--allow-client-cidr: expected the first address and the prefix "
            "of an IPv4 network from /1 to /32, such as 192.0.2.0/24"
        )


def _client_access(cidrs: Sequence[str]):
    if not isinstance(cidrs, (list, tuple)) or not cidrs:
        raise ClientAllowlistError()
    rules = []
    for cidr in cidrs:
        if not isinstance(cidr, str):
            raise ClientAllowlistError()
        try:
            network = IPv4Network(cidr)
        except ValueError:
            raise ClientAllowlistError() from None
        if network.prefixlen == 0 or str(network) != cidr:
            raise ClientAllowlistError()
        rules.append(f"\n        allow {network};")
    return "".join(rules) + "\n        deny all;"


def render_front_proxy(
    public_origin: str,
    origin_name: str,
    origin_address: str,
    origin_port: int,
    *,
    transport: str = tls.DIRECT,
    front_bind_address: str | None = None,
    client_cidrs: Sequence[str] = (),
    hsts: bool = True,
    title: str = "depositar AI",
):
    origin_address = tls.transport_address(transport, origin_address)
    authority_parts = tls.public_authority(public_origin)
    if transport == tls.SSH_REVERSE:
        _, _, port = authority_parts
        listen = f"{tls.ipv4(front_bind_address)}:{port}"
    else:
        if front_bind_address is not None:
            raise OptionError(
                "--front-machine-bind-address: use it only with "
                "--transport ssh-reverse"
            )
        listen = str(tls.PORT)
    return tls.render_proxy(
        ("vm", tls.ASSETS / "vm.conf.template"),
        authority_parts,
        "$proxy_protocol_addr",
        listen,
        tls.ConnectionBudget(),
        client_access=_client_access(client_cidrs),
        hsts=hsts,
        VM_MAINTENANCE_PATH=f"{tls.DIRECTORY}/{VM_MAINTENANCE_FILE}",
        VM_MAINTENANCE_HEADER=VM_MAINTENANCE_HEADER,
        VM_MAINTENANCE_CODE=policy.MAINTENANCE_CODE,
        **{
            f"UNAVAILABLE_{name.upper()}": text
            for name, text in tls.UNAVAILABLE.items()
        },
        VM_MAINTENANCE_HTML=tls.status_page(
            title=title,
            zh_title="$vm_maintenance_zh_title",
            en_title="$vm_maintenance_en_title",
            zh_message="$vm_maintenance_zh",
            en_message="$vm_maintenance_en",
            marker=policy.MAINTENANCE_MARKER.decode("ascii"),
        ),
        VM_OUTAGE_HTML=tls.status_page(
            title=title,
            zh_title="服務暫時無法使用",
            en_title="Service temporarily unavailable",
            zh_message="請稍後再試。",
            en_message="Please try again shortly.",
        ),
        ORIGIN_NAME=tls.dns_name(origin_name),
        ORIGIN=f"{origin_address}:{tls.port_number(origin_port)}",
    )
