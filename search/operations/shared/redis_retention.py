"""Schedule AOF compaction even on an idle Redis instance."""

# Used by both startup scripts after writing the application ACL. The
# maintenance credential is generated per start and never mounted into a
# client container. Redis remains the container's foreground process.
START_REWRITE = r"""
rm -f /tmp/aof-rewritten
rewrite_password=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
test "${#rewrite_password}" -eq 64
digest=$(printf '%s' "$rewrite_password" | sha256sum)
printf 'user aof-maintenance on #%s -@all +bgrewriteaof +info\n' \
    "${digest%% *}" >> /tmp/users.acl
(
    export REDISCLI_AUTH="$rewrite_password"
    persistence() {
        redis-cli --user aof-maintenance -e "$@"
    }
    rewrite() {
        persistence bgrewriteaof >/dev/null 2>&1 || return 1
        for attempt in $(seq 1 120); do
            info=$(persistence info persistence 2>/dev/null | tr -d '\r')
            if printf '%s\n' "$info" | grep -qx 'aof_rewrite_in_progress:0' &&
               printf '%s\n' "$info" | grep -qx 'aof_rewrite_scheduled:0'; then
                printf '%s\n' "$info" | grep -qx 'aof_last_bgrewrite_status:ok'
                return $?
            fi
            sleep 1
        done
        return 1
    }
    sleep 5
    while :; do
        if rewrite; then
            touch /tmp/aof-rewritten
            sleep 3600
        else
            echo 'redis_aof_rewrite_unconfirmed' >&2
            sleep 60
        fi
    done
) &
unset rewrite_password digest
"""

# Allow one retry window before an unhealthy store is removed from rotation.
REWRITE_READY = (
    'test -n "$(find /tmp/aof-rewritten -maxdepth 0 -type f -mmin -120 '
    '-print 2>/dev/null)"'
)
