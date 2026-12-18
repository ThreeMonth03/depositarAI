#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
install_archive_binary trivy "$trivy_url" "$trivy_sha256" trivy
printf 'PATH=%s\n' "$destination"
