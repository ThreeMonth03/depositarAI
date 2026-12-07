"""Bound the on-disk Redis journal without weakening synchronous writes."""

from search.operations.shared.persistent_usage import MIB, QUOTA_BYTES


# Redis reopens the last incremental AOF from the manifest. Scheduled
# rewrites are disabled, and the gateway ACL cannot create another segment.
# Budget fixed data and startup metadata before capping the sole growing file.
START_GUARD = r"""
quota_disk_full() {
    echo 'quota_redis_disk_capacity' >&2
    exit 1
}

quota_disk_limit() {
    data=$1
    budget_kib=$2
    reserve_kib=$3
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
            END {print name}' "$manifest")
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
    limit_kib=$((budget_kib - reserve_kib - used_kib + tail_kib))
    if [ "$limit_kib" -le 0 ] ||
        [ "$tail_bytes" -ge "$((limit_kib * 1024))" ]; then
        quota_disk_full
    fi
    # Let Redis handle EFBIG so it can undo a short append before exiting.
    trap '' XFSZ
    ulimit -c 0
    ulimit -f "$((limit_kib * 2))"
}
"""

START_COMMAND = f"quota_disk_limit /data {QUOTA_BYTES // 1024} {MIB // 1024}\n"
