#!/bin/sh
set -eu
umask 077
# Provisioning seeds the first manifest. A restart must have one already.
manifest=/data/appendonlydir/appendonly.aof.manifest
test -s "$manifest"
increment='^file appendonly[.]aof[.][0-9]+[.]incr[.]aof seq [0-9]+ type i( |$)'
grep -Eq "$increment" "$manifest"
password=$(cat /run/secrets/session_redis_password)
case "$password" in *[!0-9a-f]* | '') exit 1 ;; *) ;; esac
test "${#password}" -eq 64
digest=$(printf '%s' "$password" | sha256sum)
digest=${digest%% *}
# The Redis 8.4 AOF replay client uses the default ACL for writes queued
# inside MULTI. Keep that user unable to authenticate.
printf 'user default off resetpass ~depositar:session:* -@all +set +del +zadd +zrem +zremrangebyscore +pexpireat +lpush +rpop
user sessions on #%s ~depositar:session:* -@all +auth +ping +eval +get +set +del +time +zadd +zrem +zcard +zremrangebyscore +pexpireat +pttl +llen +lpush +rpop
' "$digest" > /tmp/users.acl
unset password digest
