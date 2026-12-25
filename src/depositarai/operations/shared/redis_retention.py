"""Schedule AOF compaction even on an idle Redis instance."""

from depositarai.operations.shared.paths import repository_root

# Used by both startup scripts after writing the application ACL. The
# maintenance credential is generated per start and never mounted into a
# client container. Redis remains the container's foreground process.
_REWRITE = repository_root() / "deploy/config/redis/rewrite-aof.sh"
# Existing session stores verify the rendered script byte for byte.
START_REWRITE = _REWRITE.read_text(encoding="utf-8").partition("\n")[2]
START_REWRITE = START_REWRITE.replace("for _attempt in", "for attempt in", 1)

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
