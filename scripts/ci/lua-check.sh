#!/usr/bin/env bash
# Lint tracked Lua. Every function has a complexity limit of 10.
set -euo pipefail

lint=(xargs -0 -r luacheck --no-default-config --no-config --std ngx_lua
  --codes --no-color --max-cyclomatic-complexity)

git ls-files -z -- '*.lua' ':!tests/' | "${lint[@]}" 10 --
# A contract test asserts every case in one long main chunk, so that chunk has
# a limit of 30.
git ls-files -z -- 'tests/*.lua' | "${lint[@]}" 30 --
# The line above reports every other problem, so this one only reads W561.
git ls-files -z -- 'tests/*.lua' | { "${lint[@]}" 10 -- || true; } |
  awk '/\(W561\)/ && !/of main chunk/ { print; found = 1 } END { exit found }'
