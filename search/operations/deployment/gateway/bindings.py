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

from search.operations.deployment import composition, session_store
from search.operations.deployment.images import build as image_build
from search.operations.shared import native_traces, private_io

ROUTED = "gateway"
STANDBY = "gateway-standby"
PREPARATION_FILES = {"intent.json", "compose.json", "prepared.json", "routes"}
MAX_ROUTE_BYTES = 16 * 1024
# Open while a switch runs; its presence blocks every other gateway or
# release command until stop-gateway retires it.
JOURNAL = "gateway-switch"
# In a standby binding that the gateway routed before the last switch.
PREVIOUS = "previous.json"
EDGE_SUBNET = "edge_tls_subnet"
# These releases support the office origin but predate the release seal for
# its bridge. Earlier releases cannot inherit an enabled office origin.
_LEGACY_OFFICE_ORIGIN = frozenset(
    {
        "440a97e201cd4f78600bddb61c2641e20be54ebc",
        "634aab1eec4e3e861d6a60ef6448aaed748b9fe3",
        "6516f8a1708ab7030140efad5334b33aa065001c",
    }
)


def routed_release_projects(store):
    """Return release projects protected by the pointer or routed binding."""
    projects = set()
    try:
        active = store.read("active.json")
    except FileNotFoundError:
        active = None
    if type(active) is dict:
        projects.add(active.get("release_project"))
    if ROUTED in os.listdir(store.fd):
        gateway = private_io.open_child_directory(store.fd, ROUTED)
        try:
            if "intent.json" in os.listdir(gateway):
                intent = image_build._record(gateway, "intent.json")
                projects.add(intent.get("release_project"))
        finally:
            os.close(gateway)
    return projects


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


def public_entry_receipt(config):
    """Seal the office bridge in the receipt, outside the Compose contract."""
    entry = config.native_public_entry
    return {} if entry is None else {EDGE_SUBNET: entry.edge_tls_subnet}


def edge_subnet(config, profile, receipt):
    """Resolve the dedicated bridge for the sealed native entry contract."""
    if EDGE_SUBNET in receipt:
        return receipt[EDGE_SUBNET]
    entry = config.native_public_entry
    if (
        entry is not None
        and profile is not None
        and receipt.get("revision") in _LEGACY_OFFICE_ORIGIN
        and profile.get("version") == composition.NATIVE_PUBLIC_VERSION
        and profile.get("subnet") == entry.subnet
        and profile.get("origin") == entry.origin
        and profile.get("edge_secret_file") == str(entry.edge_secret_file)
        and profile.get("tls_directory") == str(entry.tls_directory)
    ):
        return entry.edge_tls_subnet
    return None


def compatible_public_entry(config, left, right):
    """Compare native plans and their effective office bridge settings."""
    left_plan, left_receipt = left
    right_plan, right_receipt = right
    return private_io.canonical(left_plan) == private_io.canonical(
        right_plan
    ) and edge_subnet(config, left_plan, left_receipt) == edge_subnet(
        config, right_plan, right_receipt
    )
