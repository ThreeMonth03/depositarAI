"""Prepare private Redis inputs for disposable website test containers."""

import os
import secrets
import sys
from pathlib import Path

from depositarai import private_io
from depositarai.operations import image_recipes
from depositarai.operations.deployment import session_redis_config as redis
from depositarai.operations.shared.container_logging import logging_config
from depositarai.website_backend.session_limits import REDIS_CONTAINER_MEMORY
from scripts.ci.images.registry import pull_images


def bind_mount(source, target, *, read_only=True):
    return {
        "type": "bind",
        "source": str(source),
        "target": target,
        "read_only": read_only,
        "bind": {"create_host_path": False},
    }


def password_mount(root):
    return bind_mount(root / "sessions/password", redis.SECRET_TARGET)


def _service(root):
    directory = root / "sessions"
    return {
        "init": True,
        "runtime": "runc",
        "user": f"{os.geteuid()}:{os.getegid()}",
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "cpus": 0.5,
        "mem_limit": REDIS_CONTAINER_MEMORY,
        "memswap_limit": REDIS_CONTAINER_MEMORY,
        "pids_limit": 32,
        "logging": logging_config(),
        "tmpfs": ["/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"],
        "image": image_recipes.REDIS_BASE,
        "entrypoint": redis.ENTRYPOINT,
        "command": [],
        "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
        "networks": ["private"],
        "volumes": [
            password_mount(root),
            bind_mount(directory / "start.sh", redis.ENTRYPOINT[1]),
            bind_mount(
                directory / "redis.conf", "/run/session-store/redis.conf"
            ),
            bind_mount(directory / "data", "/data", read_only=False),
        ],
        "healthcheck": {
            "test": redis.HEALTH,
            "interval": "5s",
            "timeout": "3s",
            "retries": 6,
        },
    }


def provision(root):
    """Create an empty store and return its service configuration."""
    directory = root / "sessions"
    directory.mkdir(mode=0o700)
    fd = private_io.open_directory(directory)
    try:
        for name, data in {
            "password": secrets.token_hex(32).encode(),
            "start.sh": redis.START.encode(),
            "redis.conf": redis.CONFIG.encode(),
        }.items():
            private_io.write_file(fd, name, data, max_bytes=16384)
        os.close(private_io.open_child_directory(fd, "data", create=True))
    finally:
        os.close(fd)
    return _service(root)


def prepare(root, project):
    client = root / "docker-client"
    client.mkdir(mode=0o700)
    command = [
        "docker",
        "--host",
        "unix:///var/run/docker.sock",
        "--config",
        str(client),
    ]
    environment = dict(os.environ)
    environment.pop("DOCKER_CONTEXT", None)
    environment.pop("DOCKER_HOST", None)
    status = pull_images(
        (image_recipes.REDIS_BASE,),
        docker_command=command,
        environment=environment,
    )
    if status:
        raise SystemExit(status)
    compose = {
        "name": project,
        "services": {redis.SERVICE: provision(root)},
        "networks": {
            "private": {
                "name": project + "_private",
                "internal": True,
                "attachable": False,
            },
        },
    }
    fd = private_io.open_directory(root)
    try:
        private_io.write_json(fd, "compose.json", compose, max_bytes=16384)
    finally:
        os.close(fd)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), sys.argv[2])
