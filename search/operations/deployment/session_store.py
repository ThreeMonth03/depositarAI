"""Product-owned Redis for private release BFFs on one Docker host."""

import os
import re
from pathlib import Path

from search.operations.config import (
    DEFAULT_SESSION_PROJECT,
    validate_session_project,
)
from search.operations.deployment import redis_session_assets
from search.operations.deployment.redis_session_assets import (
    REDIS_IMAGE as REDIS_IMAGE,
)
from search.operations.deployment.redis_session_assets import (
    SECRET_TARGET as SECRET_TARGET,
)
from search.operations.deployment.redis_session_assets import (
    SERVICE as SERVICE,
)
from search.web.session_limits import REDIS_CONTAINER_MEMORY

DIRECTORY = "sessions"
PROJECT_COLLISION = "release_session_project_collision"
LOCK_ROOT = Path("/run/user")
NETWORK_SUFFIX = "_private"
# Stored release sources can import the current module when re-rendered.
PROJECT = DEFAULT_SESSION_PROJECT
NETWORK = PROJECT + NETWORK_SUFFIX
PASSWORD = "password"
MAX_RECORD_BYTES = 16384
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
AOF_ENTRY = re.compile(
    rb"file (appendonly\.aof\.([1-9][0-9]*)\.(base\.(?:rdb|aof)|incr\.aof)) "
    rb"seq \2 type ([bhi])(?: startoffset -?[0-9]+(?: endoffset -?[0-9]+)?)?"
)


class SessionStoreError(ValueError):
    def __init__(self, code="release_session_store_unverified"):
        super().__init__(code)


def _require(condition):
    if not condition:
        raise SessionStoreError()


def web_environment():
    return {
        "WEB_SESSION_REDIS_HOST": SERVICE,
        "WEB_SESSION_REDIS_PASSWORD_FILE": SECRET_TARGET,
    }


def web_mount(state_root):
    from search.operations.deployment.composition import _mount

    return _mount(Path(state_root) / DIRECTORY / PASSWORD, SECRET_TARGET)


def network_name(project):
    return project + NETWORK_SUFFIX


def release_project(compose):
    """Recover the project name from the sealed release network binding."""
    if not enabled(compose):
        return None
    return _required_project(compose)


def _required_project(compose) -> str:
    _require(enabled(compose))
    name = compose["networks"]["sessions"]["name"]
    _require(type(name) is str and name.endswith(NETWORK_SUFFIX))
    return validate_session_project(name.removesuffix(NETWORK_SUFFIX))


def render(root, uid, gid, *, project):
    """Render the singleton independently of the routed release revision."""
    from search.operations.deployment.composition import _mount, _runtime

    data = _mount(root / "data", "/data")
    data["read_only"] = False
    return {
        "name": project,
        "services": {
            SERVICE: {
                **_runtime(
                    uid, gid, cpus=0.5, memory=REDIS_CONTAINER_MEMORY, pids=32
                ),
                "image": REDIS_IMAGE,
                "entrypoint": redis_session_assets.ENTRYPOINT,
                "command": [],
                "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
                "networks": ["private"],
                "volumes": [
                    web_mount(root.parent),
                    _mount(
                        root / "start.sh", redis_session_assets.ENTRYPOINT[1]
                    ),
                    _mount(
                        root / "redis.conf", "/run/session-store/redis.conf"
                    ),
                    data,
                ],
                "healthcheck": {
                    "test": redis_session_assets.HEALTH,
                    "interval": "5s",
                    "timeout": "3s",
                    "retries": 6,
                },
            },
        },
        "networks": {
            "private": {
                "name": network_name(project),
                "internal": True,
                "attachable": False,
            }
        },
    }


def enabled(compose):
    return "sessions" in compose["networks"]


def _config(root, project=DEFAULT_SESSION_PROJECT):
    return render(root, os.geteuid(), os.getegid(), project=project)
