"""The gateway's two binding directories.

``gateway/`` always holds the binding the gateway routes. Every gateway
compose file mounts its ``routes`` directory, so that directory is never
renamed while a gateway container runs. ``gateway-standby/`` holds a binding
prepared for a release that runs beside the routed one; ``prepare-gateway``
writes it with the same files as a first preparation.
"""

from __future__ import annotations

import os

from search.operations.deployment.images import build as image_build
from search.operations.shared import private_io


ROUTED = "gateway"
STANDBY = "gateway-standby"


def standby_release(store):
    """Return the standby binding's release project and revision, or None."""
    if STANDBY not in os.listdir(store.fd):
        return None
    descriptor = private_io.open_child_directory(store.fd, STANDBY)
    try:
        intent = image_build._record(descriptor, "intent.json")
    finally:
        os.close(descriptor)
    if (
        type(intent) is not dict
        or type(intent.get("release_project")) is not str
        or type(intent.get("revision")) is not str
    ):
        raise ValueError("gateway_standby_invalid")
    return {
        "release_project": intent["release_project"],
        "revision": intent["revision"],
    }
