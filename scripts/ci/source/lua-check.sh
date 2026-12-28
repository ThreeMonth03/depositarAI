#!/usr/bin/env bash
# Lint tracked Lua. A function has a complexity limit of 10.
set -euo pipefail

lint=(xargs -0 -r luacheck --no-default-config --no-config --std ngx_lua
  --codes --no-color --max-cyclomatic-complexity)

sessions=src/depositarai/website_backend/redis_lua
git ls-files -z -- '*.lua' ':!tests/' ":!$sessions/" | "${lint[@]}" 10 --

# redis_scripts.py puts forget.lua and expiry.lua before the scripts that call
# their functions. A script is one chunk, so its limit is 15.
git ls-files -z -- "$sessions/*.lua" |
  xargs -0 -r luacheck --no-default-config --no-config --std lua51 --codes \
    --no-color --ignore 211/forget 211/expires_at --read-globals redis cjson \
    KEYS ARGV forget expires_at --max-cyclomatic-complexity 15 --
# A contract test asserts every case in one long main chunk, so that chunk has
# a limit of 30.
git ls-files -z -- 'tests/*.lua' | "${lint[@]}" 30 --
# The line above reports every other problem, so this one only reads W561.
git ls-files -z -- 'tests/*.lua' | { "${lint[@]}" 10 -- || true; } |
  awk '/\(W561\)/ && !/of main chunk/ { print; found = 1 } END { exit found }'
