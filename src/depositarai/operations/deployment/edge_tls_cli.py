"""Configure and verify the office VM TLS listener."""

import argparse
import os
import sys
from pathlib import Path

from depositarai.operations.deployment import (
    edge_tls_ssh,
    office_proxy_config,
    page,
)
from depositarai.operations.deployment import proxy_tls_config as tls
from depositarai.serialization import canonical_json


def _hsts_argument(command: argparse.ArgumentParser):
    command.add_argument(
        "--hsts",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="one-day HSTS by default; use --no-hsts for lab-only names",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    vm = commands.add_parser("render-vm")
    vm.add_argument("--transport", choices=tls.TRANSPORTS, default=tls.DIRECT)
    vm.add_argument(
        "--vm-bind-address", help="office IPv4 in ssh-reverse mode"
    )
    vm.add_argument("--site", type=Path)
    vm.add_argument("--public-origin", required=True)
    vm.add_argument(
        "--allow-client-cidr",
        action="append",
        required=True,
        help="approved client IPv4 CIDR, repeat for each range",
    )
    _hsts_argument(vm)
    vm.add_argument("--origin-name", required=True)
    vm.add_argument("--origin-address", required=True)
    vm.add_argument("--origin-port", type=int, required=True)
    inventory = commands.add_parser(
        "inventory-vm", help="report VM certificate expiry and key metadata"
    )
    inventory.add_argument("--vm-dir", type=Path, required=True)
    reverse = commands.add_parser("run-reverse")
    reverse.add_argument("--settings", type=Path, required=True)
    options = parser.parse_args()
    try:
        if options.action == "inventory-vm":
            return _vm_inventory(options.vm_dir)
        return _operate(options)
    except (
        tls.ConnectionBudgetError,
        office_proxy_config.VMClientAllowlistError,
    ) as exc:
        print(exc.code, file=sys.stderr)
        return 1
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
    ):
        print("edge_tls_operation_failed", file=sys.stderr)
        return 1


def _vm_inventory(directory: Path):
    from depositarai.operations.deployment import office_vm_certificates

    rows = office_vm_certificates.vm_expiry(directory)
    sys.stdout.buffer.write(canonical_json({"tls_expiry": rows}) + b"\n")
    return int(office_vm_certificates.worst_result(rows)[0] == "error")


def _operate(options: argparse.Namespace):
    if options.action == "run-reverse":
        command = edge_tls_ssh.reverse_command(options.settings)
        return os.execv(command[0], command)
    values = {}
    if options.site:
        import yaml

        values = yaml.safe_load(options.site.read_text())
    sys.stdout.buffer.write(
        office_proxy_config.render_vm(
            options.public_origin,
            options.origin_name,
            options.origin_address,
            options.origin_port,
            title=page.read_page(values)["title"],
            transport=options.transport,
            vm_bind_address=options.vm_bind_address,
            client_cidrs=options.allow_client_cidr,
            hsts=options.hsts,
        )
    )
    return 0
