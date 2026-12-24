"""Redis startup and settings of the website session store."""

from depositarai.operations.shared import redis_retention
from depositarai.operations.shared.paths import repository_root
from depositarai.website_backend.session_limits import (
    REDIS_MAX_MEMORY,
    SNAPSHOT_TTL_SECONDS,
)

SERVICE = "session-redis"
SECRET_TARGET = "/run/secrets/session_redis_password"
ENTRYPOINT = ["/bin/sh", "/run/session-store/start.sh"]
HEALTH = redis_retention.healthcheck("sessions", SECRET_TARGET)

START = (
    (repository_root() / "deploy/config/session-redis/start-acl.sh").read_text(
        encoding="utf-8"
    )
    + f"snapshot_ttl_ms={SNAPSHOT_TTL_SECONDS * 1000}\n"
    + redis_retention.START_REWRITE
    + "exec redis-server /run/session-store/redis.conf\n"
)

CONFIG = f"""bind 0.0.0.0
port 6379
protected-mode yes
aclfile /tmp/users.acl
dir /data
appendonly yes
appendfsync always
aof-load-truncated no
save ""
maxmemory {REDIS_MAX_MEMORY}
maxmemory-policy noeviction
maxclients 128
tcp-keepalive 30
loglevel warning
"""
