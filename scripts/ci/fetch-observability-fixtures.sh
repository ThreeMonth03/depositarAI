#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
download_verified "$alloy_url" "$alloy_sha256" "$scratch/alloy.zip"
download_verified "$loki_url" "$loki_sha256" "$scratch/loki.zip"
download_verified "$prometheus_url" "$prometheus_sha256" "$scratch/archive"
download_verified "$country_db_url" "$country_db_sha256" "$scratch/country.mmdb"
unzip -qp "$scratch/alloy.zip" alloy-linux-amd64 > "$scratch/alloy"
unzip -qp "$scratch/loki.zip" loki-linux-amd64 > "$scratch/loki"
extract_archive --strip-components=1 "prometheus-${prometheus_version}.linux-amd64/promtool"
install -m 0755 -- "$scratch"/{alloy,loki,promtool} "$destination/"
install -m 0644 -- "$scratch/country.mmdb" "$destination/"
printf 'PATH=%s\nOBSERVABILITY_FIXTURE_MMDB=%s/country.mmdb\n' "$destination" "$destination"
