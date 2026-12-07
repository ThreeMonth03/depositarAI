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
from search.operations.deployment import session_store
from search.operations.shared import native_traces, private_io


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


def switch_profile(gateway, release):
    """Project the shared settings from the two sealed Compose plans."""
    owned = composition.owned_gateway_networks(gateway)
    service = gateway["services"]["web-nginx"]
    plan = release["x-depositar-plan"]
    web = release["services"]["web"]
    shared_environment = set(session_store.web_environment()) | {
        "WEB_ORIGIN",
        "WEB_NATIVE_PUBLIC_ORIGIN",
        "WEB_EDGE_SECRET_FILE",
        "WEB_TRACE_ROOT",
    }
    shared_mounts = {
        "/run/secrets/public_edge_key",
        native_traces.TARGET,
        session_store.SECRET_TARGET,
    }
    return {
        "networks": {
            role: spec
            for role, spec in gateway["networks"].items()
            if spec["name"] in owned
        },
        "attachments": service["networks"],
        "ports": service["ports"],
        "volumes": service["volumes"],
        "native_public": plan.get("native_public"),
        "web_environment": {
            key: value
            for key, value in web["environment"].items()
            if key in shared_environment
        },
        "web_mounts": [
            mount
            for mount in web["volumes"]
            if mount["target"] in shared_mounts
        ],
        "trace_directory": plan.get(native_traces.FIELD),
        "trace_protected_inputs": sorted(plan.get(native_traces.INPUTS, [])),
        "session_network": release["networks"].get("sessions"),
        "model_mounts": release["services"]["filtered-embedding"]["volumes"],
        "model_volumes": release.get("volumes", {}),
        "inference_networks": {
            role: release["networks"][role]
            for role in ("existing-inference", "ranking")
        },
    }
