#!/bin/sh
set -eu
umask 077
# Redis fills a new volume itself. A volume with files must have a log.
manifest=/data/appendonlydir/appendonly.aof.manifest
increment='^file appendonly[.]aof[.][0-9]+[.]incr[.]aof seq [0-9]+ type i( |$)'
first=$(find /data -mindepth 1 -print -quit)
if [ -z "$first" ]; then
  echo 'session_redis_empty_volume' >&2
elif ! grep -Eq "$increment" "$manifest"; then
  echo 'session_redis_log_missing' >&2
  exit 1
fi
password=$(cat /run/secrets/session_redis_password)
case "$password" in *[!0-9a-f]* | '') exit 1 ;; *) ;; esac
test "${#password}" -eq 64
digest=$(printf '%s' "$password" | sha256sum)
digest=${digest%% *}
# The Redis 8.4 AOF replay client uses the default ACL for writes queued
# inside MULTI. Keep that user unable to authenticate.
# A name from ZRANGE is enough to read or end a session. The website lists the
# sessions of one visitor, and must never list those of all.
printf 'user default off resetpass ~depositar:session:* -@all +set +del +zadd +zrem +zremrangebyscore +pexpireat +lpush +rpop
user sessions on #%s ~depositar:session:* -@all +auth +ping +eval +get +set +del +time +zadd +zrem +zcard +zcount +zscore +zremrangebyscore +pexpireat +pttl +llen +lpush +rpop (%%R~depositar:session:owner:* +zrange)
' "$digest" > /tmp/users.acl
unset password digest
