#!/usr/bin/env bash
# Install the verified Helm used by the offline chart checks.
set -euo pipefail

readonly version=3.21.4
readonly asset="helm-v${version}-linux-amd64.tar.gz"
readonly checksum=61f88ab166748cb19604d7884cb100ae9ccb13804ddeb98e08af167eacbb6a14

destination="$(cd -- "$1" && pwd -P)"
scratch="$(mktemp -d "$destination/helm-download.XXXXXX")"
trap 'rm -rf -- "$scratch"' EXIT
[[ "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]]
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  --connect-timeout 10 --max-time 120 --retry 3 --retry-max-time 240 \
  "https://get.helm.sh/$asset" --output "$scratch/$asset"
printf '%s  %s\n' "$checksum" "$scratch/$asset" | sha256sum --check --status
tar --extract --gzip --file "$scratch/$asset" --directory "$scratch" \
  --no-same-owner --no-same-permissions --strip-components=1 linux-amd64/helm
install -m 0700 -- "$scratch/helm" "$destination/helm"
