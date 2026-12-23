#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
download_verified "$node_url" "$node_sha256" "$scratch/archive"
extract_archive --strip-components=1
reported=$("$scratch/bin/node" --version)
[[ "$reported" == "v$node_version" ]]
rm -- "$scratch/archive"
cp -a -- "$scratch"/. "$destination/"
printf 'PATH=%s/bin\n' "$destination"
