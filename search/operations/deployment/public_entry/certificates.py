"""Reload the three native TLS peers within their deployment locks."""

from pathlib import Path

from search.operations.config import load_config, native_gateway_network
from search.operations.deployment import composition, runtime_docker, tls
from search.operations.deployment import tls_reload
from search.operations.deployment.public_entry import (
    preflight,
    profile,
    updates,
)
from search.operations.state import locked_state


def _mounted_service(call, project, role, directory):
    rows = preflight._running_services(call, role, project=project)
    if len(rows) != 1 or preflight._bind_sources(rows[0], tls.MOUNT_ROOT) != [
        str(directory)
    ]:
        raise tls.RotationError("tls_reload_migration_required")
    return rows[0]["Id"]


def _native_containers(config, call, directory):
    gateway = preflight._verify_gateway_listener(
        native_gateway_network(config.native_gateway_subnet), call
    )
    bound = _mounted_service(
        call,
        composition.GATEWAY_PROJECT,
        "web-nginx",
        directory / "native-gateway",
    )
    if gateway != bound:
        raise tls.RotationError("tls_runtime_identity_invalid")
    return {
        "native-gateway": gateway,
        **{
            role: _mounted_service(
                call, profile.PROJECT, role, directory / role
            )
            for role in ("public-entry", "public-edge")
        },
    }


def rotate(config_path, candidate):
    """Switch the TLS material of the running, sealed native ingress."""
    product = load_config(config_path, inspect_models=False)
    entry = product.native_public_entry
    if entry is None or not tls.is_managed(entry.tls_directory):
        raise tls.RotationError("tls_reload_migration_required")
    config = profile.load_public_entry_config(entry.config_file)
    directory = Path(entry.tls_directory)
    docker = runtime_docker.Docker("/proc/self/fd", None)
    with (
        locked_state(product, inspect_models=False),
        updates._lock(config.state_root) as root,
    ):
        _, snapshot = updates._active(root)
        updates._verify_seal(config, root, snapshot)
        containers = _native_containers(config, docker.call, directory)

        tls_reload.rotate_native(
            directory,
            candidate,
            lambda: reload_containers(docker.call, containers),
            lambda: updates._smoke(config, snapshot),
        )


def reload_containers(call, containers):
    """Gracefully reload the verified native TLS peers."""
    tls_reload.nginx_reload(
        call,
        containers["native-gateway"],
        config="/etc/nginx/routes/active.conf",
    )
    tls_reload.nginx_reload(call, containers["public-entry"], apisix=True)
    tls_reload.nginx_reload(
        call,
        containers["public-edge"],
        config="/etc/nginx/nginx.conf",
    )
