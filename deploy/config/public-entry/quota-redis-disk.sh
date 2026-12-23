# shellcheck shell=dash disable=SC2312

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
