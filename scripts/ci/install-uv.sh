#!/usr/bin/env bash
set -euo pipefail

destination=${1:?Usage: install-uv.sh DESTINATION}
readonly version=0.11.33
readonly asset=uv-x86_64-unknown-linux-gnu.tar.gz
readonly checksum=aa9fca823c03289fb6e3460b3dc864f3ea895cafaf9b99247701a67b17d1b018
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
curl --fail --silent --show-error --location --retry 3 \
  --proto '=https' --proto-redir '=https' \
  "https://github.com/astral-sh/uv/releases/download/$version/$asset" \
  --output "$scratch/$asset"
printf '%s  %s\n' "$checksum" "$scratch/$asset" | sha256sum --check
tar -xzf "$scratch/$asset" -C "$scratch" --strip-components=1 \
  uv-x86_64-unknown-linux-gnu/uv
mkdir -p -- "$destination"
install -m 0755 -- "$scratch/uv" "$destination/uv"
