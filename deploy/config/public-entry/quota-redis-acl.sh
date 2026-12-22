#!/bin/sh
set -eu
umask 077
password=$(cat /run/secrets/redis-password)
case "$password" in *[!0-9a-f]*|'') exit 1;; *) ;; esac
test "${#password}" -eq 64
digest=$(printf '%s' "$password" | sha256sum)
digest=${digest%% *}
printf 'user default off\nuser gateway on #%s ~plugin-limit-count:v1:/routes/turn:* ~plugin-limit-count:v1:/routes/session-create:* -@all +auth +ping +eval +evalsha +pttl +set +incrby\n' "$digest" > /tmp/users.acl
if [ -f /run/secrets/antibot-redis-password ]; then
    password=$(cat /run/secrets/antibot-redis-password)
    case "$password" in *[!0-9a-f]*|'') exit 1;; *) ;; esac
    test "${#password}" -eq 64
    digest=$(printf '%s' "$password" | sha256sum)
    digest=${digest%% *}
    printf 'user anubis on #%s ~challenge:* ~cookie-retry:* -@all +hello +ping +get +set +del +client|setinfo\n' "$digest" >> /tmp/users.acl
fi
unset password digest
