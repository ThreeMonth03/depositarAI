"""Redis startup and AOF layout for the website session store."""

import os
from pathlib import Path

from search.operations.shared import private_io, redis_retention
from search.web.session_limits import REDIS_MAX_MEMORY, SNAPSHOT_TTL_SECONDS

REDIS_IMAGE = (
    "redis:8.4.2-alpine@sha256:"
    "e1b6db24cb4fdd89f4bc9be09f671ea3bec92fbd7042554f76c34aa2be9b59ad"
)
SERVICE = "session-redis"
SECRET_TARGET = "/run/secrets/session_redis_password"
ENTRYPOINT = ["/bin/sh", "/run/session-store/start.sh"]
HEALTH = redis_retention.healthcheck("sessions", SECRET_TARGET)
MAX_MANIFEST_BYTES = 16384

AOF_DIR = "appendonlydir"
AOF_MANIFEST = "appendonly.aof.manifest"
AOF_INITIAL_LOG = "appendonly.aof.1.incr.aof"

START = (
    (
        Path(__file__).resolve().parents[3]
        / "deploy/config/session-redis/start-acl.sh"
    ).read_text(encoding="utf-8")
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


def initialize_aof(data):
    # An empty initial increment is a valid Redis AOF. Only first
    # provisioning may create it, so all container starts require a manifest.
    aof = private_io.open_child_directory(data, AOF_DIR, create=True)
    try:
        log = os.open(
            AOF_INITIAL_LOG,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=aof,
        )
        try:
            os.fsync(log)
        finally:
            os.close(log)
        private_io.write_file(
            aof,
            AOF_MANIFEST,
            f"file {AOF_INITIAL_LOG} seq 1 type i\n".encode(),
            max_bytes=MAX_MANIFEST_BYTES,
        )
    finally:
        os.close(aof)
