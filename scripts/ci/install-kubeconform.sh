#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
install_archive_binary kubeconform "$kubeconform_url" "$kubeconform_sha256" kubeconform
printf 'PATH=%s\n' "$destination"
