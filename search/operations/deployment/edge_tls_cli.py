"""Configure the office VM listener and operate the legacy TLS origin."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from search.operations.deployment import edge_tls_assets as tls
from search.operations.deployment import (
    edge_tls_ssh,
    office_edge_config,
)
from search.serialization import canonical_json


def _hsts_argument(command):
    command.add_argument(
        "--hsts",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="one-day HSTS by default; use --no-hsts for lab-only names",
    )


def _native_arguments(commands):
    defaults = tls.ConnectionBudget()
    for action in ("render-native", "verify-native"):
        native = commands.add_parser(action)
        native.add_argument("--public-origin", required=True)
        native.add_argument("--bind-address", required=True)
        native.add_argument("--listen-port", type=int)
        native.add_argument("--entry-port", type=int, default=18084)
        _hsts_argument(native)
        native.add_argument("--peer-connections", default=defaults.peer)
        native.add_argument("--total-connections", default=defaults.total)
        native.add_argument("--idle-seconds", default=defaults.idle)
        native.add_argument(
            "--upstream-read-seconds", default=defaults.upstream_read
        )
        if action == "verify-native":
            native.add_argument("--directory", type=Path, required=True)


def _vm_cutover_arguments(commands):
    switch = commands.add_parser(
        "vm-switch-gateway", help="switch behind the retained VM listener"
    )
    downtime = commands.add_parser("vm-downtime")
    for operation in (switch, downtime):
        operation.add_argument("--vm-dir", type=Path, required=True)
        operation.add_argument("command", nargs=argparse.REMAINDER)
    downtime.add_argument("--public-origin", required=True)
    downtime.add_argument("--ca-file", type=Path)
    downtime.add_argument("--restore-at", help="ISO 8601 time with offset")
    downtime.add_argument(
        "--rollback-to-legacy",
        action="store_true",
        help="require the pre-rotation VM listener policy before reopening",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    _native_arguments(commands)
    origin = commands.add_parser("prepare-origin")
    origin.add_argument(
        "--transport", choices=tls.TRANSPORTS, default=tls.DIRECT
    )
    origin.add_argument("--state-root", type=Path, required=True)
    origin.add_argument("--entry-config", type=Path, required=True)
    origin.add_argument("--materials", type=Path, required=True)
    origin.add_argument("--bind-address", required=True)
    origin.add_argument("--port", type=int, required=True)
    origin.add_argument("--vm-address", required=True)
    origin.add_argument("--client-sha256", action="append", required=True)
    for action in ("start-origin", "stop-origin"):
        operation = commands.add_parser(action)
        operation.add_argument("--state-root", type=Path, required=True)
        if action == "start-origin":
            operation.add_argument("--generation", required=True)
    vm = commands.add_parser("render-vm")
    vm.add_argument("--transport", choices=tls.TRANSPORTS, default=tls.DIRECT)
    vm.add_argument(
        "--vm-bind-address", help="office IPv4 in ssh-reverse mode"
    )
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
    _vm_cutover_arguments(commands)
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
        if options.action in ("vm-downtime", "vm-switch-gateway"):
            return _vm_cutover(options)
        return _operate(options)
    except (
        tls.ConnectionBudgetError,
        office_edge_config.VMClientAllowlistError,
    ) as exc:
        print(exc.code, file=sys.stderr)
        return 1
    except (
        ValueError,
        OSError,
        subprocess.SubprocessError,
        KeyError,
        TypeError,
    ):
        print("edge_tls_operation_failed", file=sys.stderr)
        return 1


def _vm_inventory(directory):
    from search.operations.deployment import tls_expiry

    rows = tls_expiry.vm_expiry(directory)
    sys.stdout.buffer.write(canonical_json({"tls_expiry": rows}) + b"\n")
    return int(tls_expiry.worst_result(rows)[0] == "error")


def _operate(options):
    if options.action == "run-reverse":
        command = edge_tls_ssh.reverse_command(options.settings)
        return os.execv(command[0], command)
    if options.action == "render-vm":
        sys.stdout.buffer.write(
            office_edge_config.render_vm(
                options.public_origin,
                options.origin_name,
                options.origin_address,
                options.origin_port,
                transport=options.transport,
                vm_bind_address=options.vm_bind_address,
                client_cidrs=options.allow_client_cidr,
                hsts=options.hsts,
            )
        )
        return 0
    from search.operations.deployment import edge_tls

    return edge_tls.operate(options)


def _vm_cutover(options):
    from search.operations.deployment import office_edge

    command = options.command
    if len(command) < 2 or command[0] != "--":
        raise ValueError("vm_cutover_command_required")
    try:
        if options.action == "vm-switch-gateway":
            office_edge.vm_switch_gateway(options.vm_dir, command[1:])
        else:
            office_edge.vm_downtime(
                options.vm_dir,
                options.public_origin,
                command[1:],
                restore_at=options.restore_at,
                ca_file=options.ca_file,
                rollback_to_legacy=options.rollback_to_legacy,
            )
    except office_edge.VmListenerError as error:
        print(error, file=sys.stderr)
        return 1
    return 0
