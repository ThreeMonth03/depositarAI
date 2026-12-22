"""Minimal Docker network metadata and allocation fixtures."""

import json
from hashlib import sha256
from unittest.mock import patch

from search.operations.shared import network_pool


class NetworkCommands:
    def __init__(self, defaults=None):
        self.defaults = defaults
        self.rows = {}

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
            return "\n".join(json.dumps(self.rows[key]) for key in args[4:])
        return None
