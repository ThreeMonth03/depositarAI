"""Read the admin password and CA that a k3s catalog build uses."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any


def materials(context: Mapping[str, Any]):
    """Read bounded sealed admin material into memory; never publish it."""
    service = context["service"]
    with Path(service["password"]).open("rb") as secret:
        admin = secret.read(66).decode("ascii").removesuffix("\n")
    with Path(service["ca"]).open("rb") as ca_file:
        return admin, ca_file.read(65537)
