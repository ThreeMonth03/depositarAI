#!/usr/bin/env bash
# Install checksum-pinned release assets in the CI lint environment.
set -euo pipefail

bin_dir=$1
downloads=$(mktemp -d)
trap 'rm -rf -- "$downloads"' EXIT

download_verified() {
  local url=$1 sha256=$2 output=$3
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --tlsv1.2 --connect-timeout 10 --max-time 120 --retry 3 \
    --output "$output" "$url"
  printf '%s  %s\n' "$sha256" "$output" | sha256sum --check
}

install_archive() {
  local tool=$1 url=$2 sha256=$3
  local archive="$downloads/$tool.tar.gz"
  download_verified "$url" "$sha256" "$archive"
  tar -xzf "$archive" -C "$downloads" \
    --no-same-owner --no-same-permissions "$tool"
  install -m 700 "$downloads/$tool" "$bin_dir/$tool"
}

hadolint_version=2.14.0
download_verified \
  "https://github.com/hadolint/hadolint/releases/download/v${hadolint_version}/hadolint-linux-x86_64" \
  6bf226944684f56c84dd014e8b979d27425c0148f61b3bd99bcc6f39e9dc5a47 \
  "$downloads/hadolint"
install -m 700 "$downloads/hadolint" "$bin_dir/hadolint"

actionlint_version=1.7.11
install_archive actionlint \
  "https://github.com/rhysd/actionlint/releases/download/v${actionlint_version}/actionlint_${actionlint_version}_linux_amd64.tar.gz" \
  900919a84f2229bac68ca9cd4103ea297abc35e9689ebb842c6e34a3d1b01b0a

reviewdog_version=0.21.3
install_archive reviewdog \
  "https://github.com/reviewdog/reviewdog/releases/download/v${reviewdog_version}/reviewdog_${reviewdog_version}_Linux_x86_64.tar.gz" \
  7029c2faf54e1237454cae8f1adf876c965b3d13d054f1a392206459091af4a1
