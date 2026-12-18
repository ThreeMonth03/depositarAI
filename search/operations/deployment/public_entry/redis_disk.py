"""Bound the on-disk Redis journal without weakening synchronous writes."""

import subprocess
from pathlib import Path

from search.operations.shared import persistent_usage, redis_retention

FILE_KIB = 112 * 1024
METADATA_KIB = 2 * 1024

# Redis reopens the last incremental AOF. During rewriting it retains the
# old files while writing a new base and a new incremental file.
START_GUARD = r"""
quota_disk_full() {
    echo 'quota_redis_disk_capacity' >&2
    exit 1
}

quota_disk_check() {
    data=$1
    budget_kib=$2
    reserve_kib=$3
    file_kib=$4
    aof="$data/appendonlydir"
    [ ! -L "$aof" ] || quota_disk_full
    manifest="$aof/appendonly.aof.manifest"
    [ ! -L "$manifest" ] || quota_disk_full
    tail_kib=0
    tail_bytes=0
    if [ -e "$manifest" ]; then
        [ -f "$manifest" ] || quota_disk_full
        manifest_bytes=$(stat -c %s "$manifest") || quota_disk_full
        [ "$manifest_bytes" -le 131072 ] || quota_disk_full
        tail=$(awk '$1 == "file" && $5 == "type" && $6 == "i" {name = $2}
            END {print name}' "$manifest") || quota_disk_full
        if [ -n "$tail" ]; then
            printf '%s\n' "$tail" |
                grep -Eq '^appendonly[.]aof[.][1-9][0-9]*[.]incr[.]aof$' ||
                quota_disk_full
            tail="$aof/$tail"
            if [ ! -f "$tail" ] || [ -L "$tail" ] ||
                [ "$(stat -c %h "$tail")" != 1 ]; then
                quota_disk_full
            fi
            tail_usage=$(du -k "$tail") || quota_disk_full
            tail_kib=${tail_usage%%[[:space:]]*}
            tail_bytes=$(stat -c %s "$tail") || quota_disk_full
        fi
    fi
    usage=$(du -sk "$data") || quota_disk_full
    used_kib=${usage%%[[:space:]]*}
    fixed_kib=$((used_kib - tail_kib))
    if [ "$((4 * file_kib + reserve_kib))" -gt "$budget_kib" ] ||
        [ "$((fixed_kib + 3 * file_kib + reserve_kib))" -gt "$budget_kib" ] ||
        [ "$tail_bytes" -ge "$((file_kib * 1024))" ]; then
        quota_disk_full
    fi
}

quota_disk_limit() {
    quota_disk_check "$@"
    # Let Redis handle EFBIG so it can undo a short append before exiting.
    trap '' XFSZ
    ulimit -c 0
    ulimit -f "$((file_kib * 2))"
}
"""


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
    (
        Path(__file__).resolve().parents[4]
        / "deploy/config/public-entry/quota-redis-acl.sh"
    ).read_text(encoding="utf-8")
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
