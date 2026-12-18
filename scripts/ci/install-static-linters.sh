#!/usr/bin/env bash
set -euo pipefail
installer_dir="$(dirname -- "${BASH_SOURCE[0]}")"
for tool in hadolint actionlint reviewdog; do
  bash "$installer_dir/install-$tool.sh" "$1"
done
