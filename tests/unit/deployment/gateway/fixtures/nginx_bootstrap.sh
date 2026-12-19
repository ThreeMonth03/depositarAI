#!/bin/sh
set -eu
nginx -t -c /fixture/bootstrap.conf
nginx -c /fixture/bootstrap.conf -g 'daemon off;' &
nginx_pid=$!
trap 'kill "$nginx_pid" 2>/dev/null || true; wait "$nginx_pid" 2>/dev/null || true' EXIT
ready=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
    if wget -q -S -O /dev/null http://127.0.0.1:8080/healthz 2>/tmp/health.headers; then
        ready=1
        break
    fi
    sleep 1
done
test "$ready" = 1
grep -q 'HTTP/1.1 200' /tmp/health.headers
if wget -q -S -O /dev/null http://127.0.0.1:8080/ 2>/tmp/root.headers; then
    exit 1
fi
grep -q 'HTTP/1.1 503' /tmp/root.headers
printf '{"nginx_t":true,"healthz":200,"other":503}\n'
