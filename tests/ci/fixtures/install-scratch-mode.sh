#!/usr/bin/env bash
# Run the shared installer setup and copy step, then print the tool root's mode.
set -euo pipefail
# shellcheck source=scripts/ci/install/install-common.sh
source "$1"
prepare_download "$2"
touch -- "$scratch/tool"
cp -a -- "$scratch"/. "$destination/"
stat -c %a -- "$destination"
