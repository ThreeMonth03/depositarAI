"""Render the former standalone Redis service for test fixtures."""

from search.operations import image_recipes
from search.operations.deployment import redis_session_assets, session_store
from search.operations.deployment.composition import _mount, _runtime
from search.web.session_limits import REDIS_CONTAINER_MEMORY


def render_sessions(root, uid, gid, *, project):
    """Render the Redis service for Compose-to-chart parity tests."""
    data = _mount(root / "data", "/data")
    data["read_only"] = False
    return {
        "name": project,
        "services": {
            redis_session_assets.SERVICE: {
                **_runtime(
                    uid, gid, cpus=0.5, memory=REDIS_CONTAINER_MEMORY, pids=32
                ),
                "image": image_recipes.REDIS_BASE,
                "entrypoint": redis_session_assets.ENTRYPOINT,
                "command": [],
                "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
                "networks": ["private"],
                "volumes": [
                    session_store.web_mount(root.parent),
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
                "name": session_store.network_name(project),
                "internal": True,
                "attachable": False,
            }
        },
    }
