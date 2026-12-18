#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
download_verified "$buildx_url" "$buildx_sha256" "$scratch/docker-buildx"
install -m 0755 -- "$scratch/docker-buildx" "$destination/"
