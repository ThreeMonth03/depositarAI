"""Image pins for the public-entry acceptance fixtures."""

import json

from depositarai.operations.image_recipes import PYTHON_BASE
from depositarai.operations.shared.paths import repository_root

PROBE_IMAGE = "mirror.gcr.io/library/python@" + PYTHON_BASE.split("@", 1)[1]
OLD_ANUBIS_IMAGE = (
    "ghcr.io/techarohq/anubis:v1.28.1@sha256:"
    "1744c03a918160a28b0d2e8c1656de6585f4071b30b4c3b0d51d02282c9b7c25"
)


def front_proxy_service():
    """Read the listener and the pinned Nginx image of the front proxy."""
    compose = repository_root() / "deploy/edge-tls/vm.compose.json"
    return json.loads(compose.read_bytes())["services"]["edge"]


WEB_COMMAND = next(
    json.loads(line.removeprefix("CMD "))
    for line in (repository_root() / "deploy/docker/web/Dockerfile")
    .read_text()
    .splitlines()
    if line.startswith("CMD ")
)
