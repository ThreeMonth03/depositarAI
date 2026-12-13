#!/usr/bin/env bash
# Install the reviewed scanner in caller-owned scratch space.
set -euo pipefail

readonly version=0.77.0
readonly asset="trivy_${version}_Linux-64bit.tar.gz"
# https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_checksums.txt
readonly checksum=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6

destination="$(cd -- "$1" && pwd -P)"
scratch="$(mktemp -d "$destination/trivy-download.XXXXXX")"
trap 'rm -rf -- "$scratch"' EXIT
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]]
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  --connect-timeout 10 --max-time 120 --retry 3 --retry-max-time 240 \
  "https://github.com/aquasecurity/trivy/releases/download/v$version/$asset" \
  --output "$scratch/$asset"
printf '%s  %s\n' "$checksum" "$scratch/$asset" | sha256sum --check --status
tar --extract --gzip --file "$scratch/$asset" --directory "$scratch" \
  --no-same-owner --no-same-permissions trivy
install -m 0700 -- "$scratch/trivy" "$destination/trivy"
