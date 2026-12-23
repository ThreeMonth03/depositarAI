#!/bin/sh
set -eu
script=$1 prefix=$2 network=$3
shift 3
redis-server --port 0 --unixsocket /tmp/redis.sock --unixsocketperm 700 \
  --save '' --appendonly no --dir /tmp --pidfile /tmp/redis.pid --logfile /tmp/redis.log --daemonize yes
for _attempt in $(seq 50); do
  redis-cli -s /tmp/redis.sock ping > /dev/null 2>&1 && break
  sleep 0.1
done
admin() { redis-cli -s /tmp/redis.sock "$@"; }
admin ACL SETUSER gateway on '>fixture' "~$prefix*" "$@" > /dev/null
admin SET "${prefix}live" 3 EX 100 > /dev/null
admin SET "$prefix$network" 2 EX 100 > /dev/null
admin SET "${prefix}empty" 0 EX 100 > /dev/null
admin SET "${prefix}forever" 5 > /dev/null
admin SET "${prefix}gone" 1 PX 1 > /dev/null
sleep 0.05
redis-cli -s /tmp/redis.sock --user gateway --pass fixture \
  --no-auth-warning EVAL "$script" 6 \
  "${prefix}live" "$prefix$network" "${prefix}empty" "${prefix}forever" "${prefix}gone" "${prefix}missing"
admin GET "${prefix}live"
admin GET "$prefix$network"
admin GET "${prefix}empty"
admin GET "${prefix}forever"
admin EXISTS "${prefix}gone" "${prefix}missing"
admin TTL "${prefix}live"
