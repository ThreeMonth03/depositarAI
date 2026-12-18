"""Schedule AOF compaction even on an idle Redis instance."""

# Used by both startup scripts after writing the application ACL. The
# maintenance credential is generated per start and never mounted into a
# client container. Redis remains the container's foreground process.
START_REWRITE = r"""
rm -f /tmp/aof-rewritten
rewrite_password=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
test "${#rewrite_password}" -eq 64
digest=$(printf '%s' "$rewrite_password" | sha256sum)
snapshot_acl=
if [ -n "${snapshot_ttl_ms:-}" ]; then
    snapshot_acl=' (+pexpire ~depositar:session:snapshots)'
fi
printf 'user aof-maintenance on #%s -@all +bgrewriteaof +info%s\n' \
    "${digest%% *}" "$snapshot_acl" >> /tmp/users.acl
(
    export REDISCLI_AUTH="$rewrite_password"
    persistence() {
        redis-cli --user aof-maintenance -e "$@"
    }
    rewrite() {
        if [ -n "${snapshot_ttl_ms:-}" ]; then
            # Migrate an idle legacy list without extending an existing TTL.
            persistence pexpire depositar:session:snapshots \
                "$snapshot_ttl_ms" NX >/dev/null 2>&1 || return 1
        fi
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
    clean_orphans() {
        # Manifest-owned segments live in /data/appendonlydir. Redis manages
        # those files. Only its rewrite child owns the root-level temp names.
        find /data -maxdepth 1 -type f -name 'temp-rewriteaof-*.aof' \
            -mmin +120 -exec sh -c '
                redis_pid=$1
                shift
                for file do
                    pid=${file##*/temp-rewriteaof-}
                    pid=${pid#bg-}
                    pid=${pid%.aof}
                    case "$pid" in ""|*[!0-9]*) continue;; esac
                    status=$(cat "/proc/$pid/status" 2>/dev/null) || status=
                    if printf "%s\n" "$status" |
                       grep -qx "Name:[[:space:]]*redis-server" &&
                       printf "%s\n" "$status" |
                       grep -qx "PPid:[[:space:]]*$redis_pid"; then
                        continue
                    fi
                    rm -f -- "$file" || exit 1
                done
            ' sh "$$" {} +
    }
    sleep 5
    while :; do
        if rewrite && clean_orphans; then
            touch /tmp/aof-rewritten
            sleep 3600
        else
            echo 'redis_aof_rewrite_unconfirmed' >&2
            sleep 60
        fi
    done
) &
unset rewrite_password digest snapshot_acl
"""

# Allow one retry window before an unhealthy store is removed from rotation.
REWRITE_READY = (
    'test -n "$(find /tmp/aof-rewritten -maxdepth 0 -type f -mmin -120 '
    '-print 2>/dev/null)"'
)


def healthcheck(user, password_file):
    """Require an authenticated ping and a recent completed AOF rewrite."""
    return [
        "CMD-SHELL",
        f'REDISCLI_AUTH="$(cat {password_file})" '
        f"redis-cli --no-auth-warning --user {user} ping | grep -qx PONG && "
        + REWRITE_READY,
    ]
