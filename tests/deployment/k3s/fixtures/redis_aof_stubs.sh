#!/usr/bin/env bash
set -eu
export snapshot_ttl_ms=$1
rewrite_calls=$2
printf "Name:\tredis-server\nPPid:\t%s\n" "$$" > "$3"
redis-cli() {
    shift 3
    printf '%s\n' "$*" >> "$rewrite_calls"
    if [[ "$1" = info ]]; then
        printf '%s\n' 'aof_rewrite_in_progress:0' 'aof_rewrite_scheduled:0' \
            'aof_last_bgrewrite_status:ok'
    fi
}
sleep() {
    case "$1" in
        5) :;;
        3600)
            printf '%s\n' "$1"
            ticks=${ticks:-0}
            ticks=$((ticks + 1))
            if [[ "$ticks" -eq 2 ]]; then exit 0; fi;;
        *) exit 1;;
    esac
}
