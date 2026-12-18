#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
install_archive_binary uv "$uv_url" "$uv_sha256" uv-x86_64-unknown-linux-gnu/uv
printf 'PATH=%s\n' "$destination"
