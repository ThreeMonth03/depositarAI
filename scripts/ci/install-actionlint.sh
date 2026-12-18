#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
install_archive_binary actionlint "$actionlint_url" "$actionlint_sha256" actionlint
printf 'PATH=%s\n' "$destination"
