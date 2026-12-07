"""Minimal Docker network metadata and allocation fixtures."""

from hashlib import sha256
from ipaddress import ip_network
import json
from unittest.mock import patch

from search.operations.shared import network_pool


class NetworkCommands:
    def __init__(self, defaults=None):
        self.defaults = defaults
        self.rows = {}
        self.fail_create = None

    def mock_routes(self, case):
        routes = patch.object(network_pool, "_host_routes", return_value=[])
        case.addCleanup(routes.stop)
        return routes.start()

    def add(self, name, subnet):
        identifier = sha256(name.encode()).hexdigest()
        self.rows[identifier] = {
            "id": identifier,
            "name": name,
            "ipam": [{"Subnet": subnet}],
        }
        return identifier

    def call(self, args):
        if args[:2] == ["context", "inspect"]:
            return "unix:///var/run/docker.sock"
        if args == ["info", "--format", "{{json .DefaultAddressPools}}"]:
            return json.dumps(self.defaults)
        if args == ["network", "ls", "--quiet", "--no-trunc"]:
            return "\n".join(self.rows)
        if args[:4] == [
            "network",
            "inspect",
            "--format",
            network_pool._INSPECT_FORMAT,
        ]:
            by_name = {row["name"]: row for row in self.rows.values()}
            return "\n".join(
                json.dumps(
                    self.rows[key] if key in self.rows else by_name[key]
                )
                for key in args[4:]
            )
        if args[:2] == ["network", "create"]:
            subnet = args[args.index("--subnet") + 1]
            if self.fail_create is not None:
                self.fail_create(args[-1], subnet)
            if any(
                ip_network(subnet).overlaps(
                    ip_network(row["ipam"][0]["Subnet"])
                )
                for row in self.rows.values()
            ):
                raise ValueError("PRIVATE fixture overlap")
            return self.add(args[-1], subnet)
        if args[:2] == ["network", "rm"] and args[-1] in self.rows:
            del self.rows[args[-1]]
            return ""
        return None
