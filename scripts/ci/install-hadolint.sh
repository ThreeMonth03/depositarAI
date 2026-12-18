#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
download_verified "$hadolint_url" "$hadolint_sha256" "$scratch/hadolint"
install -m 0755 -- "$scratch/hadolint" "$destination/"
printf 'PATH=%s\n' "$destination"
