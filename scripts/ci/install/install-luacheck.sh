#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
download_verified "$luacheck_url" "$luacheck_sha256" "$scratch/luacheck.rock"
unzip -q "$scratch/luacheck.rock" 'luacheck/src/luacheck/*' \
  luacheck/bin/luacheck.lua luacheck/LICENSE -d "$scratch"

# Unpack only the pinned runtime alongside Luacheck. Lanes is optional.
mkdir -p "$scratch/runtime"
for tool in lua_runtime lua_argparse lua_filesystem; do
  url=${tool}_url
  digest=${tool}_sha256
  download_verified "${!url}" "${!digest}" "$scratch/runtime.deb"
  ar p "$scratch/runtime.deb" data.tar.zst |
    tar --zstd -xf - -C "$scratch/runtime" --no-same-owner --no-same-permissions
done

install -d -- "$destination/.luacheck"
cp -a -- "$scratch/luacheck/src/luacheck" "$scratch/runtime/usr" "$destination/.luacheck/"
install -m 0644 -- "$scratch/luacheck/bin/luacheck.lua" "$destination/.luacheck/cli.lua"
install -m 0644 -- "$scratch/luacheck/LICENSE" "$destination/.luacheck/"

cat > "$scratch/luacheck-bin" << 'LAUNCHER'
#!/usr/bin/env bash
program="$(dirname -- "${BASH_SOURCE[0]}")/.luacheck"
export LUA_PATH_5_4="$program/?.lua;$program/?/init.lua;$program/usr/share/lua/5.4/?.lua"
export LUA_CPATH_5_4="$program/usr/lib/x86_64-linux-gnu/lua/5.4/?.so"
exec "$program/usr/bin/lua5.4" "$program/cli.lua" "$@"
LAUNCHER
install -m 0755 -- "$scratch/luacheck-bin" "$destination/luacheck"
