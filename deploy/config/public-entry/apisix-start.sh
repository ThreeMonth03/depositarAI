#!/bin/sh
set -eu
umask 077
DEPOSITAR_EDGE_KEY=$(cat /run/secrets/edge-key)
DEPOSITAR_REDIS_PASSWORD=$(cat /run/secrets/redis-password)
for secret in "$DEPOSITAR_EDGE_KEY" "$DEPOSITAR_REDIS_PASSWORD"; do
  case "$secret" in *[!0-9a-f]* | '') exit 1 ;; *) ;; esac
  test "${#secret}" -eq 64
done
DEPOSITAR_GUEST_SESSION_SECRET=$(cat /run/secrets/guest-session-secret)
case "$DEPOSITAR_GUEST_SESSION_SECRET" in *[!0-9a-f]* | '') exit 1 ;; *) ;; esac
test "${#DEPOSITAR_GUEST_SESSION_SECRET}" -eq 64
export DEPOSITAR_EDGE_KEY DEPOSITAR_REDIS_PASSWORD
export DEPOSITAR_GUEST_SESSION_SECRET
# @NATIVE_GENERATION@
export APISIX_STAND_ALONE=true
cp /usr/local/openresty/nginx/conf/mime.types /usr/local/apisix/conf/mime.types
exec /docker-entrypoint.sh docker-start
