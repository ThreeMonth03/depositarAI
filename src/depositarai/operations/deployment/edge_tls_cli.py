"""Configure and verify the machine in front TLS listener."""

import argparse
import os
import sys
from pathlib import Path

from depositarai.operations.deployment import (
    edge_tls_ssh,
    front_proxy_config,
    page,
    site_yaml,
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
    # Remove after 2027-03-31: runbooks call the front proxy a VM.
    front = commands.add_parser("render-front-machine", aliases=["render-vm"])
    front.add_argument(
        "--transport",
        choices=tls.TRANSPORTS,
        default=tls.DIRECT,
        help="how to reach the origin server",
    )
    front.add_argument(
        "--front-machine-bind-address",
        "--vm-bind-address",
        help="IPv4 address of the machine in front in ssh-reverse mode",
    )
    front.add_argument(
        "--site", type=Path, help="site settings for the page title"
    )
    front.add_argument(
        "--public-origin",
        required=True,
        help="public HTTPS origin of the site",
    )
    front.add_argument(
        "--allow-client-cidr",
        action="append",
        required=True,
        help="approved client IPv4 CIDR, repeat for each range",
    )
    _hsts_argument(front)
    front.add_argument(
        "--origin-name",
        required=True,
        help="name to verify in the origin certificate",
    )
    front.add_argument(
        "--origin-address", required=True, help="address of the origin server"
    )
    front.add_argument(
        "--origin-port",
        type=int,
        required=True,
        help="HTTPS port of the origin server",
    )
    inventory = commands.add_parser(
        "inventory-front-machine",
        aliases=["inventory-vm"],
        help="check certificates and keys on the machine in front",
    )
    inventory.set_defaults(action="inventory-front-machine")
    inventory.add_argument(
        "--front-machine-dir",
        "--vm-dir",
        type=Path,
        required=True,
        help="folder of certificates and keys on the front machine",
    )
    reverse = commands.add_parser("run-reverse")
    reverse.add_argument(
        "--settings",
        type=Path,
        required=True,
        help="settings file for the reverse SSH tunnel",
    )
    options = parser.parse_args()
    try:
        if options.action == "inventory-front-machine":
            return _front_inventory(options.front_machine_dir)
        return _operate(options)
    except site_yaml.SiteYamlError as error:
        print(error, file=sys.stderr)
        return 1
    except (
        tls.ConnectionBudgetError,
        front_proxy_config.ClientAllowlistError,
    ) as exc:
        print(exc, file=sys.stderr)
        return 1
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
    ):
        print("edge_tls_operation_failed", file=sys.stderr)
        return 1


def _front_inventory(directory: Path):
    from depositarai.operations.deployment import front_certificates

    rows = front_certificates.front_proxy_expiry(directory)
    sys.stdout.buffer.write(canonical_json({"tls_expiry": rows}) + b"\n")
    return int(front_certificates.worst_result(rows)[0] == "error")


def _operate(options: argparse.Namespace):
    if options.action == "run-reverse":
        command = edge_tls_ssh.reverse_command(options.settings)
        return os.execv(command[0], command)
    values = {}
    if options.site:
        import yaml

        values = yaml.safe_load(site_yaml.checked_yaml(options.site))
    sys.stdout.buffer.write(
        front_proxy_config.render_front_proxy(
            options.public_origin,
            options.origin_name,
            options.origin_address,
            options.origin_port,
            title=page.read_page(values)["title"],
            transport=options.transport,
            front_bind_address=options.front_machine_bind_address,
            client_cidrs=options.allow_client_cidr,
            hsts=options.hsts,
        )
    )
    return 0
