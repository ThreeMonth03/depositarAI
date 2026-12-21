#!/bin/sh
set -eu
nginx -t -c /fixture/bootstrap.conf
nginx -c /fixture/bootstrap.conf -g 'daemon off;' &
nginx_pid=$!
trap 'kill "$nginx_pid" 2>/dev/null || true; wait "$nginx_pid" 2>/dev/null || true' EXIT
ready=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
    if status=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/healthz) &&
        [ "$status" = 200 ]; then
        ready=1
        break
    fi
    sleep 1
done
test "$ready" = 1
status=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/)
test "$status" = 503
printf '{"nginx_t":true,"healthz":200,"other":503}\n'
