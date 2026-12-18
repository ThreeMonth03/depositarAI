#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
download_verified "$k3s_schema_url/job-batch-v1.json" "$k3s_job_sha256" "$scratch/job-batch-v1.json"
download_verified "$k3s_schema_url/configmap-v1.json" "$k3s_configmap_sha256" "$scratch/configmap-v1.json"
install -m 0644 -- "$scratch"/*.json "$destination/"
printf 'K3S_STAGING_SCHEMAS=%s\n' "$destination"
