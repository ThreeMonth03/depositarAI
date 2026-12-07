"""The gateway's two binding directories.

``gateway/`` always holds the binding the gateway routes. Every gateway
compose file mounts its ``routes`` directory, so that directory is never
renamed while a gateway container runs. ``gateway-standby/`` holds a binding
prepared for a release that runs beside the routed one; ``prepare-gateway``
writes it with the same files as a first preparation. A switch exchanges
the two directory names while no gateway runs.
"""

from __future__ import annotations

import os

from search.operations.deployment import composition
from search.operations.deployment.images import build as image_build
from search.operations.shared import private_io


ROUTED = "gateway"
STANDBY = "gateway-standby"
# Open while a switch runs; its presence blocks every other gateway or
# release command until stop-gateway retires it.
JOURNAL = "gateway-switch"
# In a standby binding that the gateway routed before the last switch.
PREVIOUS = "previous.json"


def standby_is_previous(store):
    """Whether the standby binding is the one routed before the last switch."""
    descriptor = private_io.open_child_directory(store.fd, STANDBY)
    try:
        return PREVIOUS in os.listdir(descriptor)
    finally:
        os.close(descriptor)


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


def switch_profile(store, binding):
    """The fixed listener settings a switch must keep across both bindings."""
    descriptor = private_io.open_child_directory(store.fd, binding)
    try:
        gateway = image_build._record(descriptor, "compose.json")
    finally:
        os.close(descriptor)
    owned = composition.owned_gateway_networks(gateway)
    service = gateway["services"]["web-nginx"]
    return {
        "networks": {
            role: spec
            for role, spec in gateway["networks"].items()
            if spec["name"] in owned
        },
        "ports": service["ports"],
        "volumes": service["volumes"],
    }
