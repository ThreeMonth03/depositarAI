"""Redis startup and AOF layout for the website session store."""

from pathlib import Path

from search.operations.shared import redis_retention
from search.web.session_limits import REDIS_MAX_MEMORY, SNAPSHOT_TTL_SECONDS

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
