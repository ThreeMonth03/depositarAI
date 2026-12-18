"""Bound the on-disk Redis journal without weakening synchronous writes."""

import subprocess
from pathlib import Path

from search.operations.shared import persistent_usage, redis_retention

FILE_KIB = 112 * 1024
METADATA_KIB = 2 * 1024

# Redis reopens the last incremental AOF. During rewriting it retains the
# old files while writing a new base and a new incremental file.
ASSETS = Path(__file__).resolve().parents[4] / "deploy/config/public-entry"
# Skip the lint header when composing the byte-checked startup script.
GUARD_PATH = ASSETS / "quota-redis-disk.sh"
START_GUARD = GUARD_PATH.read_text(encoding="utf-8").partition("\n")[2]


def _budget_arguments():
    return (
        str(persistent_usage.QUOTA_BYTES // 1024),
        str(METADATA_KIB),
        str(FILE_KIB),
    )


START_COMMAND = (
    "quota_disk_limit /data " + " ".join(_budget_arguments()) + "\n"
)


START = (
    (ASSETS / "quota-redis-acl.sh").read_text(encoding="utf-8")
    + START_GUARD
    + START_COMMAND
    + redis_retention.START_REWRITE
    + "exec redis-server /etc/redis/redis.conf\n"
)
HEALTH = redis_retention.healthcheck("gateway", "/run/secrets/redis-password")

CONFIG = """bind 0.0.0.0
port 6379
protected-mode yes
aclfile /tmp/users.acl
dir /data
appendonly yes
appendfsync always
no-appendfsync-on-rewrite no
save ""
maxmemory 64mb
maxmemory-policy noeviction
maxclients 128
timeout 30
tcp-keepalive 30
loglevel warning
logfile ""
"""


def fits_startup_budget(data):
    """Check retained data with the same guard that starts quota Redis."""
    result = subprocess.run(
        [
            "/bin/sh",
            "-eu",
            "-c",
            START_GUARD + 'quota_disk_check "$@"',
            "quota-disk-check",
            str(data),
            *_budget_arguments(),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=False,
    )
    return result.returncode == 0
