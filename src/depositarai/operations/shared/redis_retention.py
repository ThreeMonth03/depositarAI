"""Schedule AOF compaction even on an idle Redis instance."""

from depositarai.operations.shared.paths import repository_root

# The entry needs counters and the website needs conversations.
# Each caller needs its own access and memory limits.
# Under pressure quota Redis can forget a rarely used counter.
# Session Redis refuses writes to keep existing searches.

JOURNAL = """bind 0.0.0.0
port 6379
protected-mode yes
aclfile /tmp/users.acl
dir /data
appendonly yes
appendfsync always
"""
KEEPALIVE = """tcp-keepalive 30
loglevel warning
"""

# Used by both startup scripts after writing the application ACL. The
# maintenance credential is generated per start and never mounted into a
# client container. Redis remains the container's foreground process.
_REWRITE = repository_root() / "deploy/config/redis/rewrite-aof.sh"
# Existing session stores verify the rendered script byte for byte.
START_REWRITE = _REWRITE.read_text(encoding="utf-8").partition("\n")[2]
START_REWRITE = START_REWRITE.replace("for _attempt in", "for attempt in", 1)

# The Redis 8.2 pin protects rollback on both volumes.
# Redis 8.2.13 cannot read the format 17 snapshot that 8.12.2 writes.

# Allow one retry window before an unhealthy store is removed from rotation.
REWRITE_READY = (
    'test -n "$(find /tmp/aof-rewritten -maxdepth 0 -type f -mmin -120 '
    '-print 2>/dev/null)"'
)


def healthcheck(user: str, password_file: str):
    """Require an authenticated ping and a recent completed AOF rewrite."""
    return [
        "CMD-SHELL",
        f'REDISCLI_AUTH="$(cat {password_file})" '
        f"redis-cli --no-auth-warning --user {user} ping | grep -qx PONG && "
        + REWRITE_READY,
    ]
