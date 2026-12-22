"""Product-owned Redis for private release BFFs on one Docker host."""

import re
from pathlib import Path

from search.operations.config import DEFAULT_SESSION_PROJECT
from search.operations.deployment.redis_session_assets import (
    SECRET_TARGET as SECRET_TARGET,
)
from search.operations.deployment.redis_session_assets import (
    SERVICE as SERVICE,
)

DIRECTORY = "sessions"
NETWORK_SUFFIX = "_private"
# Stored release sources can import the current module when re-rendered.
PROJECT = DEFAULT_SESSION_PROJECT
NETWORK = PROJECT + NETWORK_SUFFIX
PASSWORD = "password"
MAX_RECORD_BYTES = 16384
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")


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
